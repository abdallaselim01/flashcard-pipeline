"""A cycle's review state follows the cards in Anki, not leftovers on disk or lessons in the archive.

After the deck is wiped and the lessons are replayed, an old sheet / state file / archive count must not
stop a cycle from being completed again, nor point the weekly voice prompt at a cycle with no cards."""
import os
from datetime import datetime
from unittest.mock import patch

from flashcards import archive, review, review_state
from flashcards.courses import get_course

from _fake_review_anki import FakeReviewAnki, build_cycle, lessons

N = archive.CYCLE_SIZE
VIDS = [f"vid{i:08d}" for i in range(1, N + 1)]


def test_a_sheet_older_than_the_cycles_cards_is_rebuilt_and_its_round_starts_over(tmp_path):
    course = get_course("example_course")
    fake = FakeReviewAnki(course.deck_name)
    build_cycle(fake, VIDS)
    sheet = tmp_path / course.id / "cycle_01.html"
    sheet.parent.mkdir(parents=True)
    sheet.write_text("stale", encoding="utf-8")
    os.utime(sheet, (0, 0))                                                    # written before these cards existed
    review_state.mark_generated(tmp_path, course.id, 1, datetime(2026, 10, 5, 9, 0))
    review_state.mark_reviewed(tmp_path, course.id, 1, datetime(2026, 10, 6, 9, 0))
    with patch.object(archive, "ordered_lessons", return_value=lessons(VIDS)), \
            patch.object(review, "_invoke", fake.invoke), patch.object(review, "REVIEWS_DIR", tmp_path):
        review.maybe_generate_cycle_review(course, VIDS[-1], log=lambda *_: None, now=datetime(2026, 11, 20, 21, 0))
    assert "stale" not in sheet.read_text(encoding="utf-8")
    entry = review_state.load(tmp_path, course.id)["cycles"]["1"]
    assert entry["completed_at"] == "2026-11-20T21:00:00" and entry["reviewed_at"] is None


def test_the_current_cycle_counts_cycles_with_cards_in_anki_not_archived_lessons():
    course = get_course("example_course")
    fake = FakeReviewAnki(course.deck_name)
    build_cycle(fake, VIDS)                                                    # only cycle 1 has cards
    archived = lessons([f"vid{i:08d}" for i in range(1, 3 * N + 1)])           # the archive holds three cycles
    with patch.object(archive, "ordered_lessons", return_value=archived):
        with patch.object(review, "_invoke", fake.invoke):
            assert review.current_cycle_no(course) == 1
        with patch.object(review, "_invoke", FakeReviewAnki(course.deck_name).invoke):
            assert review.current_cycle_no(course) is None


def test_the_lesson_to_cycle_arithmetic_has_one_home():
    assert [archive.cycle_of(n) for n in (1, N, N + 1, 2 * N)] == [1, 1, 2, 2]
    assert list(archive.cycle_lessons(2)) == list(range(N + 1, 2 * N + 1))
    assert [n for n in range(1, 3 * N + 1) if archive.ends_cycle(n)] == [N, 2 * N, 3 * N]
    assert [archive.completed_cycles(c) for c in (0, N - 1, N, 2 * N + 1)] == [0, 0, 1, 2]


def test_a_cycle_exists_only_while_its_last_lessons_cards_are_in_anki():
    course = get_course("example_course")
    fake = FakeReviewAnki(course.deck_name)
    build_cycle(fake, VIDS)                                                    # cycle 1 only
    with patch.object(review, "_invoke", fake.invoke):
        assert review.cycle_in_anki(course, 1) and not review.cycle_in_anki(course, 2)
    with patch.object(review, "_invoke", FakeReviewAnki(course.deck_name).invoke):   # the deck was wiped
        assert not review.cycle_in_anki(course, 1)
