"""push_new_items never adds a card the deck already has: by Front (case and a [sound:] tag ignored), twice in one batch, or as an
inflected twin of a card of the same lesson. Across lessons a similar-looking word is a different card (fry / fries)."""
from unittest.mock import patch

from flashcards.anki import push_new_items
from flashcards.extractor import VocabItem


def _vocab(term):
    return VocabItem(term=term, meaning="m", category="vocabulary")


def _fake(existing):
    """existing: (note_id, front, tags) already in Anki. Returns the fake AnkiConnect and the list of Fronts it was asked to add."""
    added = []

    def invoke(action, **params):
        if action == "findNotes":
            query = params.get("query", "")
            if query.startswith("tag:"):
                return [nid for nid, _, tags in existing if query[4:] in tags]
            return [nid for nid, _, _ in existing]
        if action == "notesInfo":
            ids = set(params["notes"])
            return [{"noteId": nid, "tags": tags, "fields": {"Front": {"value": front}, "Back": {"value": ""}}}
                    for nid, front, tags in existing if nid in ids]
        if action == "modelNames":
            return ["English Vocabulary (TTS)"]
        if action == "storeMediaFile":
            return params["filename"]
        if action == "addNotes":
            added.extend(n["fields"]["Front"] for n in params["notes"])
            return [1000 + i for i in range(len(params["notes"]))]
        return None

    return invoke, added


def _push(existing, items, extra_tags=None):
    invoke, added = _fake(existing)
    with patch("flashcards.anki._invoke", side_effect=invoke), patch("flashcards.anki._store_audio", return_value=""):
        counts = push_new_items("Deck", items, extra_tags=extra_tags, log=lambda *_: None)
    return counts, added


def test_a_new_word_is_added():
    assert _push([(1, "tea", [])], [_vocab("coffee")]) == ((1, 0), ["coffee"])


def test_a_front_the_deck_already_has_is_skipped_whatever_its_case_or_sound_tag():
    assert _push([(1, "Tea [sound:t.mp3]", [])], [_vocab("tea")]) == ((0, 1), [])


def test_the_same_term_twice_in_one_batch_is_added_once():
    assert _push([], [_vocab("tea"), _vocab("Tea")]) == ((1, 1), ["tea"])


def test_an_inflected_twin_of_a_card_of_the_same_lesson_is_skipped():
    assert _push([(1, "cry with joy", ["vid_abc"])], [_vocab("cried with joy")], extra_tags=["vid_abc"]) == ((0, 1), [])


def test_a_similar_looking_word_of_another_lesson_is_a_different_card():
    assert _push([(1, "fry", ["vid_abc"])], [_vocab("fries")], extra_tags=["vid_other"]) == ((1, 0), ["fries"])