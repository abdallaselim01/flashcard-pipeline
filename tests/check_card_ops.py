"""card_ops: the guarded Anki write primitives -- change only the meaning, never destroy review history."""
import importlib.util
from pathlib import Path
from unittest.mock import patch

import pytest

from flashcards.anki import _format_back
from flashcards.cardedit import parse_back
from flashcards.extractor import VocabItem


@pytest.fixture(scope="module")
def fix():
    path = Path(__file__).resolve().parent.parent / "scripts" / "card_ops.py"
    spec = importlib.util.spec_from_file_location("card_ops_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _note(nid, term, meaning, tags=("vocabulary",), example="", definition=""):
    item = VocabItem(term=term, meaning=meaning, category="vocabulary", example=example, notes=definition)
    return {"noteId": nid, "tags": list(tags), "fields": {"Front": {"value": term}, "Back": {"value": _format_back(item, "", [])}}}


NOTES = [
    _note(1, "grass", "\u0627\u0644\u0646\u0628\u0627\u062a \u0627\u0644\u0623\u062e\u0636\u0631 \u0627\u0644\u0630\u064a \u064a\u063a\u0637\u064a \u0627\u0644\u0623\u0631\u0636", tags=("vocabulary", "meaning-needs-review")),
]
