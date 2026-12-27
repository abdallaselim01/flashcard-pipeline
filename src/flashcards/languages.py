"""The language settings of the pipeline, so it can be adapted without editing code (see docs/CUSTOMIZE.md).

TARGET_LANGUAGE       the language the lessons teach: any Latin-script language (default English).
EXPLANATION_LANGUAGE  the language the teacher explains in (default Arabic).
EXPLANATION_DIALECT   optional dialect of the explanation language (for example "Levantine"); empty = plain.
All are read from .env, with the optional cue words below.

What follows from the explanation language: the prompts name it, the card layout takes its writing direction, and the
code that tells the two languages apart by script uses its letters. A language written in Latin letters (French,
Spanish ...) cannot be told from the target by script, so the script-based steps fall back to neutral behaviour.
"""
from __future__ import annotations

import os
import re

from dotenv import dotenv_values

from .config import ENV_PATH

# read straight from .env (it wins, as in config.load_env) without touching os.environ: this module is often imported
# before an entry point has called load_env()
_DOTENV = dotenv_values(ENV_PATH)


def _env(name: str, default: str = "") -> str:
    value = _DOTENV.get(name)
    return (os.environ.get(name, "") if value is None else value).strip() or default


TARGET_LANGUAGE = _env("TARGET_LANGUAGE", "English")
EXPLANATION_LANGUAGE = _env("EXPLANATION_LANGUAGE", "Arabic")
EXPLANATION_DIALECT = _env("EXPLANATION_DIALECT")
SPOKEN = f"{EXPLANATION_DIALECT} {EXPLANATION_LANGUAGE}".strip()

_KEY = EXPLANATION_LANGUAGE.lower()
IS_ARABIC = _KEY == "arabic"
RTL = _KEY in {"arabic", "hebrew", "persian", "farsi", "urdu", "pashto", "yiddish"}
DIR = "rtl" if RTL else "ltr"
START, END = ("right", "left") if RTL else ("left", "right")

# letters of the explanation language, as the inside of a regex character class; None = Latin or unlisted script
_ARABIC_LETTERS = r"؀-ۿ"
_SCRIPTS = {
    "arabic": _ARABIC_LETTERS, "persian": _ARABIC_LETTERS, "farsi": _ARABIC_LETTERS, "urdu": _ARABIC_LETTERS,
    "pashto": _ARABIC_LETTERS, "hebrew": r"֐-׿", "yiddish": r"֐-׿",
    "russian": r"Ѐ-ӿ", "ukrainian": r"Ѐ-ӿ", "bulgarian": r"Ѐ-ӿ",
    "greek": r"Ͱ-Ͽ", "hindi": r"ऀ-ॿ", "marathi": r"ऀ-ॿ", "bengali": r"ঀ-৿",
    "tamil": r"஀-௿", "thai": r"฀-๿", "korean": r"가-힯",
    "chinese": r"一-鿿", "mandarin": r"一-鿿", "japanese": r"぀-ヿ一-鿿",
}
SCRIPT = _SCRIPTS.get(_KEY)
SCRIPT_RE = re.compile(f"[{SCRIPT}]") if SCRIPT else None


def _words(name: str, arabic: str, other: str = "") -> tuple[str, ...]:
    """A comma-separated list of cue words; the Arabic defaults apply only when the explanation language is Arabic."""
    return tuple(w.strip() for w in _env(name, arabic if IS_ARABIC else other).split(",") if w.strip())


# how the teacher announces a meaning ("X means ..."), a name ("it is called X") and a word ("the word X")
GLOSS_CUES = _words("EXPLANATION_MEANS_CUES", "يعني,معناها,معناه")
CALLED_CUES = _words("EXPLANATION_CALLED_CUES", "اسمه,اسمها")
WORD_LABELS = _words("EXPLANATION_WORD_LABEL", "كلمة")
OR_WORD = _env("EXPLANATION_OR_WORD", "أو" if IS_ARABIC else "or")
NOTE_LABEL = _env("EXPLANATION_NOTE_LABEL", "ملاحظة" if IS_ARABIC else "Note")

_DIALECT = re.compile(r"<<(.*?)\|\|(.*?)>>", re.S)
REGISTER = _env("EXPLANATION_REGISTER", "عامية راقية" if IS_ARABIC else "natural, polished")

_CHOICE = re.compile(r"\[\[(.*?)\|\|(.*?)\]\]", re.S)


def localize(text: str) -> str:
    """Fills a prompt or a label. `[[for Arabic||for any other language]]` picks one side, `<<with a dialect||without one>>` likewise; then {target},
    {spoken}, {dialect}, {register} and {explain} are replaced (plain replacement: other braces stay as they are)."""
    text = _DIALECT.sub(lambda m: m.group(1) if EXPLANATION_DIALECT else m.group(2), text)
    text = _CHOICE.sub(lambda m: m.group(1) if IS_ARABIC else m.group(2), text)
    if EXPLANATION_LANGUAGE[:1].lower() not in "aeiou":
        text = text.replace("an {explain}", "a {explain}")
    return (text.replace("{target}", TARGET_LANGUAGE).replace("{spoken}", SPOKEN).replace("an {dialect}", ("an " if EXPLANATION_DIALECT[:1].upper() in "AEIOU" else "a ") + "{dialect}").replace("{dialect}", EXPLANATION_DIALECT).replace("{register}", REGISTER)
            .replace("{explain}", EXPLANATION_LANGUAGE))
