"""Grammar-pattern practice on the review page: which patterns get picked, how the section is
rendered, and what is sent to the model for correction."""
import html
import json
import re
from types import SimpleNamespace
from unittest.mock import patch

from flashcards import anki, production, review, review_practice as rp
from flashcards.rule_merge import RuleSection

from _fake_review_anki import FakeReviewAnki, build_cycle, lessons


def _card(front, *titles, lessons_=None, with_examples=True):
    secs = [RuleSection(title=t, explanation=f"شرح {t}", examples=[f"{t} example."] if with_examples else []) for t in titles]
    sections = [(lessons_[i] if lessons_ else i + 1, review._split_rule_sections(anki._render_rule_sections(secs))[i][1])
                for i in range(len(secs))]
    return {"front": front, "sections": sections, "body": ""}


def test_section_info_extracts_title_explanation_and_examples():
    h = anki._render_rule_sections([RuleSection(title="ordering past events", explanation="نستخدم الماضي التام (had + p.p.)",
                                                examples=["Emma had left.", "Ali had slept."])])
    info = rp.section_info(h)
    assert info["title"] == "ordering past events"
    assert "الماضي التام" in info["explanation"]
    assert info["examples"] == ["Emma had left.", "Ali had slept."]


def test_three_patterns_are_picked_from_three_different_rules_when_possible():
    cards = [_card("Rule A", "a1", "a2"), _card("Rule B", "b1"), _card("Rule C", "c1"), _card("Rule D", "d1")]
    picks = rp.pick_pattern_sections(cards)
    assert len(picks) == 3
    assert len({p["rule"] for p in picks}) == 3


def test_the_picks_are_spread_across_the_cycle_not_all_from_the_first_lessons():
    cards = [_card(f"Rule {i}", f"t{i}", lessons_=[i]) for i in range(1, 8)]
    assert [p["title"] for p in rp.pick_pattern_sections(cards)] == ["t1", "t4", "t7"]


def test_when_there_are_fewer_rules_than_patterns_it_tops_up_with_other_sections_of_the_same_rule():
    picks = rp.pick_pattern_sections([_card("Only Rule", "s1", "s2", "s3", "s4")])
    assert len(picks) == 3 and {p["rule"] for p in picks} == {"Only Rule"}
    assert [p["order"] for p in picks] == sorted(p["order"] for p in picks)


def test_sections_with_example_sentences_are_preferred():
    cards = [_card("R1", "no-ex", with_examples=False), _card("R2", "ex2"), _card("R3", "ex3"), _card("R4", "ex4")]
    assert "no-ex" not in {p["title"] for p in rp.pick_pattern_sections(cards)}


def test_fewer_than_three_sections_are_all_used_and_none_means_no_patterns():
    assert len(rp.pick_pattern_sections([_card("R", "only")])) == 1
    assert rp.pick_pattern_sections([]) == []
    assert "review-empty" in rp.pattern_practice_section(SimpleNamespace(id="c"), 1, [])


def test_the_section_has_a_box_and_a_button_per_pattern_carrying_the_pattern_to_send():
    cards = [_card("Past Perfect Tense", "ordering past events"), _card("Reported Speech", "questions"), _card("Ellipsis", "short answers")]
    out = rp.pattern_practice_section(SimpleNamespace(id="example_course"), 3, cards)
    assert out.count("review-pattern-btn") == 3 and out.count("<textarea") == 3
    assert 'data-storage-key="cycle_03_pattern_1"' in out
    payloads = [json.loads(html.unescape(m)) for m in re.findall(r'data-pattern="([^"]*)"', out)]
    assert {p["rule"] for p in payloads} == {"Past Perfect Tense", "Reported Speech", "Ellipsis"}
    assert all(p["title"] and p["explanation"] and p["examples"] for p in payloads)


def test_the_page_contains_the_pattern_practice_and_the_done_button(tmp_path):
    vids = [f"vid{i:08d}" for i in range(1, review.archive.CYCLE_SIZE + 1)]
    fake = FakeReviewAnki("D")
    build_cycle(fake, vids)
    course = SimpleNamespace(id="c", deck_name="D")
    with patch.object(review, "_invoke", fake.invoke), patch.object(review.archive, "ordered_lessons", return_value=lessons(vids)), \
         patch.object(review, "REVIEWS_DIR", tmp_path):
        page = review.generate_cycle_review(course, 1, log=lambda *_: None).read_text(encoding="utf-8")
    assert "3. Write sentences using the rule patterns" in page and "4. Writing task" in page
    assert page.count("review-pattern-btn") >= 3          # 3 buttons + the script's selector mentions
    assert 'class="review-done-btn"' in page and 'data-cycle="1"' in page
    assert page.count('class="gw"') >= 1                  # the in-story hover words are still there


def test_correct_pattern_writing_sends_the_pattern_and_the_learners_text_to_the_model():
    captured = {}

    def fake_call(course, system_prompt, contents, schema, log=print):
        captured.update(system=system_prompt, contents=contents, schema=schema)
        return production.PatternCheckResult(corrected_text="x", followed_pattern=True, feedback="y")

    pattern = {"rule": "Past Perfect Tense", "title": "ordering past events", "explanation": "نستخدم الماضي التام",
               "examples": ["Emma had left."]}
    with patch.object(production, "_run_schema_call", fake_call):
        res = production.correct_pattern_writing(SimpleNamespace(), pattern, "By the time I came, he had left.")
    assert res.followed_pattern is True and captured["schema"] is production.PatternCheckResult
    for needle in ("Past Perfect Tense", "ordering past events", "نستخدم الماضي التام", "Emma had left.", "By the time I came, he had left."):
        assert needle in captured["contents"]
    assert "followed_pattern" in captured["system"]
