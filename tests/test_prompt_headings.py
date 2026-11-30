"""The English course prompt asks for category headings as ordinary vocabulary items.

A heading is the short English topic name the teacher states and glosses in Arabic before a run of words
("Road travel" / "السفر بالسيارة"). It gets a card like any word, keeps his exact wording (no base form, no
singular), and the same prompt feeds extraction, the completeness pass and the test course."""
import pytest

from flashcards.courses import get_course


@pytest.mark.parametrize("course_id", ["example_course"])
def test_the_prompt_makes_category_headings_items_and_exempts_them_from_normalisation(course_id):
    prompt = get_course(course_id).system_prompt
    assert "CATEGORY HEADINGS ARE ITEMS TOO" in prompt
    assert "Road travel" in prompt
    # exempt from the canonical-form and the singular rules
    assert "A category heading (see the vocabulary rules) keeps the instructor's exact" in prompt
    assert "A category heading is never" in prompt
    # the lesson's opening announcement is not a heading
    assert "opening topic announcement" in prompt
