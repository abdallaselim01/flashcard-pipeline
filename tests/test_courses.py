"""
Sanity tests for the course registry (src/flashcards/courses/__init__.py).
These exist to catch a course profile silently regressing (e.g. a missing
system_prompt, a course dropped from the registry, a course_id typo) --
the kind of mistake that wouldn't show up until you happen to run a
pipeline against that specific course.
"""
from __future__ import annotations

import pytest

from flashcards.courses import COURSES, get_course, CourseProfile


def test_all_courses_are_registered():
    # the three real courses, plus example_audio: the real English course in a deck of its own (courses/example_audio.py)
    assert set(COURSES.keys()) == {"example_course", "example_audio", "example_audio", "example_captions"}


@pytest.mark.parametrize("course_id", ["example_course", "example_audio", "example_audio", "example_captions"])
def test_course_profile_is_well_formed(course_id):
    course = get_course(course_id)
    assert isinstance(course, CourseProfile)
    assert course.id == course_id
    assert course.deck_name, "deck_name must not be empty"
    assert course.input_mode in ("captions", "audio", "audio_transcript")
    assert course.system_prompt and len(course.system_prompt) > 50, (
        "system_prompt looks suspiciously short/empty"
    )


def test_get_course_raises_clear_error_for_unknown_course():
    with pytest.raises(ValueError, match="Unknown course"):
        get_course("does_not_exist")


def test_prompt_keeps_fixed_phrases_as_the_teacher_said_them():
    from flashcards.courses.example_course import CANONICAL_FORM_RULES
    assert "We're late" in CANONICAL_FORM_RULES and "be late" in CANONICAL_FORM_RULES
