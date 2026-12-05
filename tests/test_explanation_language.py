"""EXPLANATION_LANGUAGE changes the prompts, the card layout and the script-based steps, without editing code.
The settings are read at import, so each language runs in its own interpreter."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "src"

PROBE = r"""
import json
from flashcards import anki, arabic_check, audio_transcript, candidates, languages, meaning_repair, note_merge
from flashcards import production, proofread, recall, single_extract
from flashcards.courses import example_audio, example_captions

prompts = [single_extract.SYSTEM, recall.RECALL_SYSTEM, arabic_check.SYSTEM, audio_transcript.TRANSCRIBE_PROMPT,
           meaning_repair.GLOSS_TASK, production._CORRECTION_SYSTEM_PROMPT, production._VOICE_SYSTEM_PROMPT,
           production._PATTERN_SYSTEM_PROMPT, proofread.SYSTEM_PROMPT, example_audio.SYSTEM_PROMPT, example_captions.SYSTEM_PROMPT]
fix = arabic_check.Fix(card="c1", kind="misheard", wrong="shovel", right="shower", why="x")
card = type("Card", (), {"term": "shovel", "category": "vocabulary"})()
found = candidates.enumerate_candidates("Shovel\nshovel\nA tool for digging.\nthe word rake means a garden tool")
print(json.dumps({
    "prompts": "\n".join(prompts),
    "wrap": anki._rtl_wrap("x"),
    "isolated": anki._isolate_ltr_runs("had + been"),
    "note": note_merge._LABEL,
    "css": anki._NOTE_TYPE_CSS,
    "candidates": [c.term for c in found],
    "target_edit": arabic_check._problem(card, fix),
}))
"""


def probe(**settings) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("EXPLANATION_")}
    env.update(settings, PYTHONPATH=str(SRC), PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    run = subprocess.run([sys.executable, "-c", PROBE], env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


@pytest.mark.parametrize("language", ["English", "French"])
def test_a_left_to_right_latin_explanation_language(language):
    got = probe(EXPLANATION_LANGUAGE=language, EXPLANATION_MEANS_CUES="means", EXPLANATION_WORD_LABEL="word")
    assert language in got["prompts"] and "Arabic" not in got["prompts"]
    assert not any("؀" <= ch <= "ۿ" for ch in got["prompts"])
    assert "[[" not in got["prompts"] and "{explain}" not in got["prompts"]
    assert got["wrap"].startswith('<div dir="ltr"') and got["isolated"] == "had + been"
    assert ">Note</div>" in got["note"] and "direction: ltr; }" in got["css"]
    assert got["candidates"] == ["Shovel", "rake"]
    assert got["target_edit"]  # a correction that would rewrite the card's own term is refused


def test_another_right_to_left_language_keeps_the_right_to_left_layout():
    got = probe(EXPLANATION_LANGUAGE="Hebrew")
    assert "Hebrew" in got["prompts"] and "Arabic" not in got["prompts"]
    assert got["wrap"].startswith('<div dir="rtl"') and 'dir="ltr"' in got["isolated"]


def test_the_default_is_arabic():
    got = probe()
    assert "Arabic" in got["prompts"] and got["wrap"].startswith('<div dir="rtl"')
