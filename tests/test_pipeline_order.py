"""Stage order of the pipeline: verification runs ONCE, on the final text (after completeness + proofreading)."""
import dataclasses
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

from flashcards import pipeline
from flashcards.courses import get_course


class _Log:
    def __call__(self, msg="", *a, **k):
        pass

    def stage_done(self, *a, **k):
        pass

    def exception(self, *a, **k):
        pass

    def close(self, msg):
        pass


def _legacy_course():
    """These tests are about the multi-call path (extract_items -> completeness -> proofread -> verify), which the courses that are not
    `sectioned` still take. example_course itself is sectioned now (one whole-lesson call, single_extract.py), so it is switched off here."""
    return dataclasses.replace(get_course("example_course"), sectioned=False)


def _stub_late_stages(st):
    """The stages the order tests are not about, stubbed so none reaches a model or the real deck (a stage added to the pipeline
    that reaches out and is missing here is caught by tests/conftest.py's network guard, which is how this list was found)."""
    st.enter_context(patch.object(pipeline, "check_arabic", lambda *a, **k: None))
    st.enter_context(patch.object(pipeline, "apply_coverage", lambda course, title, transcript, items, log: items))
    st.enter_context(patch.object(pipeline, "plan_note_additions", lambda *a, **k: []))
    st.enter_context(patch.object(pipeline, "commit_note_additions", lambda *a, **k: None))
    st.enter_context(patch.object(pipeline, "sync_lesson_tags", lambda *a, **k: None))
    st.enter_context(patch.object(pipeline, "check_formatting", lambda *a, **k: ([], None)))


def test_completeness_then_proofread_then_verify_then_recall():
    course = _legacy_course()
    order = []
    item = SimpleNamespace(term="x", category="vocabulary", meaning="m", compare=[])
    outcome = SimpleNamespace(items=[item], story_text="", rules=[], model_used="fake", skipped_unverified=[])
    recall = SimpleNamespace(check_recall=lambda *a, **k: order.append("recall") or SimpleNamespace(summary=lambda: "ok"))
    with ExitStack() as st:
        _stub_late_stages(st)
        st.enter_context(patch.object(pipeline, "extract_items", lambda *a, **k: outcome))
        st.enter_context(patch.object(pipeline, "verify_vocab_completeness", lambda *a, **k: order.append("completeness") or []))
        st.enter_context(patch.object(pipeline, "proofread_items", lambda *a, **k: order.append("proofread")))
        st.enter_context(patch.object(pipeline, "verify_items", lambda *a, **k: order.append("verify") or ["dropped"]))
        st.enter_context(patch.object(pipeline, "recall", recall))
        st.enter_context(patch.object(pipeline, "ensure_anki_running", lambda **k: None))
        st.enter_context(patch.object(pipeline, "push_new_items", lambda *a, **k: (1, 0)))
        st.enter_context(patch.object(pipeline, "sync", lambda: True))
        result = pipeline._extract_and_push(course, "Lesson", "some transcript", None, _Log(), video_id=None)
    assert result.ok
    assert order == ["completeness", "proofread", "verify", "recall"]
    assert outcome.skipped_unverified == ["dropped"]

def test_a_stage_that_cannot_finish_stops_the_run_before_anything_reaches_anki():
    from flashcards.gateway import QuotaExhausted
    course = _legacy_course()
    item = SimpleNamespace(term="x", category="vocabulary", meaning="m", compare=[])
    outcome = SimpleNamespace(items=[item], story_text="a story", rules=[], model_used="fake", skipped_unverified=[])
    lines, touched = [], []

    class Log(_Log):
        def __call__(self, msg="", *a, **k):
            lines.append(str(msg))

    def closed(*a, **k):
        raise QuotaExhausted(0.0, "QUOTA_EXHAUSTED: every model is closed on every key until 10:00")

    def anki(name):
        return lambda *a, **k: touched.append(name) or (1, 0)

    with ExitStack() as st:
        _stub_late_stages(st)
        st.enter_context(patch.object(pipeline, "extract_items", lambda *a, **k: outcome))
        st.enter_context(patch.object(pipeline, "verify_vocab_completeness", lambda *a, **k: []))
        st.enter_context(patch.object(pipeline, "proofread_items", closed))
        st.enter_context(patch.object(pipeline, "verify_items", lambda *a, **k: []))
        st.enter_context(patch.object(pipeline, "ensure_anki_running", lambda **k: touched.append("anki-up")))
        st.enter_context(patch.object(pipeline, "push_story_card", anki("story")))
        st.enter_context(patch.object(pipeline, "push_new_items", anki("vocab")))
        st.enter_context(patch.object(pipeline, "sync", lambda *a, **k: touched.append("sync")))
        result = pipeline._extract_and_push(course, "Lesson", "some transcript", None, Log(), video_id=None)
    assert not result.ok and "QUOTA_EXHAUSTED" in result.message
    assert touched == []                       # not a card, not even a connection to Anki
    assert any("Nothing was sent to Anki" in l for l in lines)


def test_the_rule_merge_is_planned_before_the_push_and_a_failure_there_writes_nothing():
    course = _legacy_course()
    item = SimpleNamespace(term="x", category="vocabulary", meaning="m", compare=[])
    rule = SimpleNamespace(parent_rule="Future Perfect Simple")
    outcome = SimpleNamespace(items=[item], story_text="a story", rules=[rule], model_used="fake", skipped_unverified=[])
    written = []

    def planning_fails(*a, **k):
        raise RuntimeError("All models in fallback chain failed. Last error: bad output")

    with ExitStack() as st:
        _stub_late_stages(st)
        st.enter_context(patch.object(pipeline, "extract_items", lambda *a, **k: outcome))
        st.enter_context(patch.object(pipeline, "verify_vocab_completeness", lambda *a, **k: []))
        st.enter_context(patch.object(pipeline, "proofread_items", lambda *a, **k: None))
        st.enter_context(patch.object(pipeline, "verify_items", lambda *a, **k: []))
        st.enter_context(patch.object(pipeline, "recall", SimpleNamespace(check_recall=lambda *a, **k: SimpleNamespace(summary=lambda: "ok"))))
        st.enter_context(patch.object(pipeline, "ensure_anki_running", lambda **k: None))
        st.enter_context(patch.object(pipeline, "plan_rule_updates", planning_fails))
        st.enter_context(patch.object(pipeline, "push_story_card", lambda *a, **k: written.append("story")))
        st.enter_context(patch.object(pipeline, "push_new_items", lambda *a, **k: written.append("vocab") or (1, 0)))
        st.enter_context(patch.object(pipeline, "commit_rule_updates", lambda *a, **k: written.append("rules") or (1, 0)))
        result = pipeline._extract_and_push(course, "Lesson", "some transcript", None, _Log(), video_id=None)
    assert not result.ok and "Rule merge" in result.message
    assert written == []


def test_the_completeness_pass_repeats_up_to_its_cap_while_it_finds_words_then_the_cards_follow_the_lesson_order():
    course = _legacy_course()
    mk = lambda term, src: SimpleNamespace(term=term, category="vocabulary", meaning="m", meaning_source=src, compare=[])
    transcript = "اول cashier كاشير بعدين basket سلة وبعدين shelf رف وآخر حاجة checkout مكان الدفع"
    outcome = SimpleNamespace(items=[mk("basket", "سلة"), mk("cashier", "كاشير")], story_text="", rules=[],
                              model_used="fake", skipped_unverified=[])
    rounds = iter([[mk("checkout", "\u0645\u0643\u0627\u0646 \u0627\u0644\u062f\u0641\u0639")],   # round 1 finds a word
                   [mk("shelf", "\u0631\u0641"), mk("basket", "\u0633\u0644\u0629")]])  # round 2: one more (+ one it already had: ignored)
    calls = []
    recall = SimpleNamespace(check_recall=lambda *a, **k: SimpleNamespace(summary=lambda: "ok"))
    with ExitStack() as st:
        _stub_late_stages(st)
        st.enter_context(patch.object(pipeline, "extract_items", lambda *a, **k: outcome))
        st.enter_context(patch.object(pipeline, "verify_vocab_completeness",
                                      lambda *a, **k: calls.append(list(a[3])) or next(rounds)))
        st.enter_context(patch.object(pipeline, "proofread_items", lambda *a, **k: None))
        st.enter_context(patch.object(pipeline, "verify_items", lambda *a, **k: []))
        st.enter_context(patch.object(pipeline, "recall", recall))
        st.enter_context(patch.object(pipeline, "ensure_anki_running", lambda **k: None))
        st.enter_context(patch.object(pipeline, "push_new_items", lambda *a, **k: (1, 0)))
        st.enter_context(patch.object(pipeline, "sync", lambda: True))
        result = pipeline._extract_and_push(course, "Lesson", transcript, None, _Log(), video_id=None)
    assert result.ok
    assert len(calls) == 2 and calls[1] == ["basket", "cashier", "checkout"]    # each round sees what the earlier ones found
    assert [i.term for i in outcome.items] == ["cashier", "basket", "shelf", "checkout"]   # the teacher's order

