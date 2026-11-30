"""Offline checks for the completion pass (no network, no pytest): a taught word the extraction missed is added before the
push, in teaching order, fail-open, only ever adding."""
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("GEMINI_API_KEY", "test-key")   # the gateway refuses to run without a key; no call leaves the process
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from flashcards import audit, completion, gateway, recall
from flashcards.extractor import ExtractionOutcome, VocabItem
from flashcards.single_extract import Ex, Word

LINES = [
    "Ali hurried to the frozen food section.",                       # 0 the story text he reads (English only)
    "James scanned his items quickly.",                              # 1
    "\u0643\u0644\u0645\u0629 aisle \u064a\u0639\u0646\u064a \u0645\u0645\u0631",        # 2 vocabulary
    "\u0643\u0644\u0645\u0629 basket \u064a\u0639\u0646\u064a \u0633\u0644\u0629",       # 3 vocabulary
    "\u0643\u0644\u0645\u0629 distract \u064a\u0639\u0646\u064a \u064a\u0634\u062a\u062a",  # 4 story word
    "\u0643\u0644\u0645\u0629 hurry \u064a\u0639\u0646\u064a \u064a\u0633\u0631\u0639",   # 5 story word that was missed
    "\u0643\u0644\u0645\u0629 grab \u064a\u0639\u0646\u064a \u064a\u0646\u062a\u0632\u0639",  # 6 story word
    "scanned \u064a\u0639\u0646\u064a \u0645\u0633\u062d \u0645\u0631\u0631\u0647 \u0639\u0644\u0649 \u0627\u0644\u0628\u0627\u0631\u0643\u0648\u062f",  # 7 missed
    "\u0643\u0644\u0645\u0629 swipe \u064a\u0639\u0646\u064a \u064a\u0645\u0631\u0631",   # 8 story word
]
TRANSCRIPT = "\n".join(LINES)
AR = "\u0645\u0639\u0646\u0649"

passed = 0
def ok(cond, msg):
    global passed
    assert cond, "FAIL: " + msg
    passed += 1

def item(term, cat="vocabulary", meaning=AR):
    return VocabItem(term=term, meaning=meaning, category=cat)

def base_items():
    return [item("aisle"), item("basket"), item("distract"), item("grab"), item("swipe"), item("lane vs. aisle", "differences", "")]

def word(term, meaning=AR):
    return Word(term=term, meaning=meaning, note="", examples=[Ex(sentence=f"A {term} sentence.")])

class Fake:
    """recall answers by system prompt; the completion call answers with `words`; either can fail."""
    def __init__(self, missed, words, recall_error=None, completion_error=None):
        self.missed, self.words, self.recall_error, self.completion_error = missed, words, recall_error, completion_error
        self.recall_calls = self.completion_calls = 0
        self.models = self
    def generate_content(self, model, contents, config):
        if "THIS IS A COMPLETION CALL" not in config.system_instruction:   # both prompts open alike; the addendum tells them apart
            self.recall_calls += 1
            if self.recall_error: raise self.recall_error
            return SimpleNamespace(parsed=recall.Recall(missed=self.missed))
        self.completion_calls += 1
        ok("TERMS TO ADD" in contents, "completion call carries the listed terms")
        ok("THIS IS A COMPLETION CALL" in config.system_instruction, "completion addendum is in the system prompt")
        if self.completion_error: raise self.completion_error
        return SimpleNamespace(parsed=completion.Completion(words=self.words))

def run(fake, items=None):
    logs, outcome = [], ExtractionOutcome(items=items if items is not None else base_items(), model_used="m")
    with patch.object(recall, "make_client", lambda: fake), patch.object(completion, "make_client", lambda: fake), \
         patch.object(audit, "save", lambda *a, **k: None), patch.object(audit, "event", lambda *a, **k: None), \
         patch.object(gateway.time, "sleep", lambda s: None):
        rep = completion.complete_outcome(None, outcome, TRANSCRIPT, log=lambda *a, **k: logs.append(" ".join(map(str, a))), models=["m1", "m2"])
    return rep, outcome, logs

M = [recall.Missed(term="hurry", line=LINES[5], reason="he gives its past form"),
     recall.Missed(term="scan", line=LINES[7], reason="he explains it")]

# 1. both missed words are added, in the order the lesson teaches them; a duplicate the model returns is dropped
fake = Fake(M, [word("hurry"), word("scan"), word("aisle")])
rep, out, logs = run(fake)
ok([i.term for i in out.items] == ["aisle", "basket", "distract", "hurry", "grab", "scan", "swipe", "lane vs. aisle"], "teaching order: " + str([i.term for i in out.items]))
ok(rep.added == ["hurry", "scan"] and rep.left_out == [] and out.recall_done, "report + recall_done")
ok(any("added 2 card(s)" in l for l in logs), "log says what was added")

# 2. the model may leave a listed term out (a second opinion on the reviewer); it is reported
rep, out, logs = run(Fake(M, [word("hurry")]))
ok(rep.added == ["hurry"] and rep.left_out == ["scan"] and len(out.items) == 7, "a term the model leaves out gets no card")
ok(any("got no card" in l for l in logs), "left-out term is reported")

# 3. nothing missing: no completion call, nothing changes
fake = Fake([], [])
rep, out, logs = run(fake)
ok(fake.completion_calls == 0 and len(out.items) == 6 and out.recall_done and not rep.error, "no missing -> no completion call")

# 4. the recall review cannot run: nothing is added, the post-push check is left to retry
rep, out, logs = run(Fake([], [], recall_error=RuntimeError("400 bad request")))
ok(rep.error and not out.recall_done and len(out.items) == 6, "recall failure -> untouched, recall_done stays False")

# 5. the completion call keeps failing: fail-open, bounded by the deadline, the missing words stay reported
with patch.object(completion, "DEADLINE_SECONDS", 0.05):
    fake = Fake(M, [], completion_error=RuntimeError("503 UNAVAILABLE"))
    rep, out, logs = run(fake)
ok(rep.error and len(out.items) == 6 and out.recall_done and fake.completion_calls >= 2, f"bounded retries then skip ({fake.completion_calls} calls)")
ok(rep.missing == ["hurry", "scan"], "the report keeps the missing words (the pipeline marks the lesson incomplete with them)")
ok(any("skipped" in l for l in logs), "skip is logged")

# 5b. the completion pass asks the WHOLE chain, not just the first two models (it used to stop after two)
class ThirdOnly(Fake):
    def generate_content(self, model, contents, config):
        if "THIS IS A COMPLETION CALL" in config.system_instruction:
            self.asked = getattr(self, "asked", []) + [model]
            if model != "m3":
                raise RuntimeError("503 UNAVAILABLE")
        return super().generate_content(model, contents, config)
fake = ThirdOnly(M, [word("hurry"), word("scan")])
logs, outcome = [], ExtractionOutcome(items=base_items(), model_used="m")
with patch.object(recall, "make_client", lambda: fake), patch.object(completion, "make_client", lambda: fake), \
     patch.object(audit, "save", lambda *a, **k: None), patch.object(audit, "event", lambda *a, **k: None), \
     patch.object(gateway.time, "sleep", lambda s: None):
    rep = completion.complete_outcome(None, outcome, TRANSCRIPT, log=lambda *a, **k: logs.append(" ".join(map(str, a))), models=["m1", "m2", "m3"])
ok(fake.asked[:3] == ["m1", "m2", "m3"] and rep.added == ["hurry", "scan"] and not rep.error, f"third model answers: asked {fake.asked}")

# 6. an entry with no meaning is not turned into a card
rep, out, logs = run(Fake(M[:1], [word("hurry", meaning="")]))
ok(rep.added == [] and len(out.items) == 6, "entry without a meaning is dropped")

# 7. a word whose teaching line cannot be found goes after the last word card, never into the comparisons
items = base_items()
completion._insert(items, item("zzz"), LINES)
ok([i.term for i in items][-2:] == ["zzz", "lane vs. aisle"], "unplaceable word after the last word card")

# 8. existing items are never edited or reordered
before = [(i.term, i.meaning) for i in base_items()]
rep, out, logs = run(Fake(M, [word("hurry"), word("scan")]))
after = [(i.term, i.meaning) for i in out.items if i.term not in ("hurry", "scan")]
ok(after == before, "existing items untouched, in their order")

print(f"test_completion: {passed} checks passed")
