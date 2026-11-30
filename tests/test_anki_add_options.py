"""Anki's default duplicate scope is the whole note type, so a card could be refused because a card of ANOTHER deck
(production vs. test, or any deck sharing the note type) has the same first field. Every add is scoped to its deck."""
from pathlib import Path

from flashcards import anki


def test_add_options_scope_the_duplicate_check_to_the_target_deck():
    o = anki._add_options("English::Other-Deck::Rules")
    assert o["allowDuplicate"] is False and o["duplicateScope"] == "deck"
    assert o["duplicateScopeOptions"] == {"deckName": "English::Other-Deck::Rules",
                                          "checkChildren": False, "checkAllModels": False}


def test_every_add_site_uses_the_scoped_options():
    src = Path(anki.__file__).read_text(encoding="utf-8-sig")
    assert src.count('"options": _add_options(deck_name)') == 3          # story, rule, vocabulary
    assert src.count('"allowDuplicate": False') == 1                     # only inside the helper
