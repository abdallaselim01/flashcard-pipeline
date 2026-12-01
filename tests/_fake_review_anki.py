"""A tiny in-memory AnkiConnect for review-page tests: notes live in decks "<prefix>::Stories" /
"::Vocabulary" / "::Rules", and findNotes / findCards / notesInfo / cardsInfo answer the queries
review.py issues ('"deck:X" tag:Y', tag optional)."""
import re
from types import SimpleNamespace

from flashcards import anki
from flashcards.rule_merge import RuleSection


class FakeReviewAnki:
    def __init__(self, deck_prefix: str):
        self.prefix = deck_prefix
        self.notes: list[dict] = []
        self._next = 1

    def add(self, sub_deck: str, front: str, back: str, tags, lapses: int = 0, interval: int = 0) -> int:
        nid = self._next
        self._next += 1
        self.notes.append({
            "noteId": nid, "deck": f"{self.prefix}::{sub_deck}", "tags": list(tags),
            "fields": {"Front": {"value": front}, "Back": {"value": back}},
            "lapses": lapses, "interval": interval,
        })
        return nid

    def invoke(self, action, **p):
        if action in ("findNotes", "findCards"):
            m = re.fullmatch(r'"deck:(.+?)"(?: tag:(\S+))?', p["query"])
            assert m, f"unexpected query: {p['query']}"
            deck, tag = m.group(1), m.group(2)
            return [n["noteId"] for n in self.notes if n["deck"] == deck and (tag is None or tag in n["tags"])]
        by_id = {n["noteId"]: n for n in self.notes}
        if action == "notesInfo":
            return [{"noteId": i, "tags": by_id[i]["tags"], "fields": by_id[i]["fields"]} for i in p["notes"]]
        if action == "cardsInfo":
            return [{"note": i, "lapses": by_id[i]["lapses"], "interval": by_id[i]["interval"]} for i in p["cards"]]
        raise AssertionError(f"unexpected AnkiConnect action: {action}")


def section(title: str) -> RuleSection:
    return RuleSection(title=title, explanation=f"شرح {title}", examples=[f"{title} example sentence."])


def build_cycle(fake: FakeReviewAnki, vids: list[str], cycle: int = 1) -> None:
    """One story + one vocab word per lesson (the word occurs in its story), and two rule cards whose
    sections come from lessons 1, 4 and 6 of the cycle."""
    for i, vid in enumerate(vids, 1):
        tags = ["example_course", f"vid_{vid}", f"lesson_{i:02d}", f"cycle_{cycle:02d}"]
        fake.add("Stories", f"📖 Lesson {i}",
                 f'<div class="story-content" dir="ltr"><p>In lesson {i} we meet word{i} again.</p></div>', tags)
        fake.add("Vocabulary", f"word{i}", f'<div class="vocab-back"><div class="vocab-meaning">معنى{i}</div></div>',
                 tags, lapses=i)
    fake.add("Rules", "Past Perfect Tense",
             anki._rtl_wrap(anki._render_rule_sections([section("Intro"), section("Later")], [vids[0], vids[3]])),
             ["rule"])
    fake.add("Rules", "Reported Speech",
             anki._rtl_wrap(anki._render_rule_sections([section("Questions")], [vids[5]])), ["rule"])


def lessons(vids: list[str]) -> list:
    return [SimpleNamespace(video_id=v, title=f"Lesson {i}", transcript_text=None, upload_ts=i, fetched_at="2026-01-01T00:00:00")
            for i, v in enumerate(vids, 1)]
