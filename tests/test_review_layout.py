"""Layout guard for the review page's English word chips (explicit LTR, so the chips never inherit an RTL context)."""
import re

from flashcards import review


def _rule(selector: str) -> str:
    # anchored to the start of a line: the same class also appears inside other, combined selectors
    m = re.search(r"(?m)^" + re.escape(selector) + r"\s*\{([^}]*)\}", review._PAGE_CSS)
    assert m, f"no CSS rule for {selector}"
    return m.group(1).replace(" ", "")


def test_word_chip_lists_flow_left_to_right_from_the_left_edge():
    rule = _rule(".review-word-list")
    assert "direction:ltr" in rule and "justify-content:flex-start" in rule
    assert "display:flex" in rule and "flex-wrap:wrap" in rule


def test_each_chip_and_the_story_text_are_ltr_too():
    assert "direction:ltr" in _rule(".gw-chip")
    assert "direction:ltr" in _rule("details.review-chip > summary")
