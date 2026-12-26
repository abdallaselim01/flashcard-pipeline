from flashcards.tts import _speakable_text


def test_a_single_letter_is_spoken_by_its_name_in_the_voice_language():
    assert _speakable_text("c", "de-DE-ConradNeural") == "Tseh"
    assert _speakable_text("c", "en-US-BrianNeural") == "See"
    assert _speakable_text("c", "fr-FR-HenriNeural") == "c"
