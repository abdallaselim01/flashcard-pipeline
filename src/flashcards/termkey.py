"""
Inflection-tolerant comparison of English card terms.

Why this exists: card de-duplication used to compare the Front text EXACTLY. When a card's
term was later normalised to its dictionary form ("cried with joy" -> "cry with joy",
"convinced" -> "convince", "spices" -> "spice") and the same lesson was extracted again, the
extractor's output no longer matched the edited card byte-for-byte, so a second card was
created next to the corrected one -- the "fixed cards come back" symptom. Matching terms that
differ only by inflection / spacing closes that hole.

This is a deliberately conservative, dependency-free matcher (no NLP library): two terms
match when, token by token, one can be reached from the other by stripping a regular
inflectional suffix or via a small irregular-verb table. It never decides what a word MEANS.
`suit` vs `suite`, `bed` vs `bee` do not match.
"""
from __future__ import annotations

import html
import re
import unicodedata

IRREGULAR = {
    "went": "go", "gone": "go", "held": "hold", "lost": "lose", "made": "make", "took": "take",
    "taken": "take", "got": "get", "gotten": "get", "gave": "give", "given": "give", "ran": "run",
    "came": "come", "saw": "see", "seen": "see", "bought": "buy", "brought": "bring",
    "caught": "catch", "found": "find", "felt": "feel", "kept": "keep", "left": "leave",
    "sold": "sell", "told": "tell", "thought": "think", "won": "win", "wore": "wear",
    "worn": "wear", "fell": "fall", "fallen": "fall", "grew": "grow", "grown": "grow",
    "drew": "draw", "drawn": "draw", "dug": "dig", "hung": "hang", "led": "lead", "met": "meet",
    "paid": "pay", "said": "say", "sat": "sit", "slept": "sleep", "spent": "spend",
    "stood": "stand", "stuck": "stick", "swept": "sweep", "woke": "wake", "woken": "wake",
    "wrote": "write", "written": "write", "ate": "eat", "eaten": "eat", "broke": "break",
    "broken": "break", "chose": "choose", "chosen": "choose", "did": "do", "done": "do",
    "began": "begin", "begun": "begin", "knew": "know", "known": "know", "shone": "shine",
    "spoke": "speak", "spoken": "speak", "stole": "steal", "threw": "throw", "thrown": "throw",
    "understood": "understand", "wept": "weep", "laid": "lay", "burnt": "burn", "bit": "bite",
    "bitten": "bite", "blew": "blow", "blown": "blow", "built": "build", "dealt": "deal",
    "drank": "drink", "drunk": "drink", "drove": "drive", "driven": "drive", "flew": "fly",
    "forgot": "forget", "forgotten": "forget", "hid": "hide", "hidden": "hide", "lit": "light",
    "rang": "ring", "rose": "rise", "risen": "rise", "sang": "sing", "sunk": "sink", "sent": "send",
    "shook": "shake", "shaken": "shake", "swam": "swim", "taught": "teach", "tore": "tear",
    "torn": "tear", "wound": "wind", "sought": "seek", "lent": "lend", "bent": "bend",
    "fed": "feed", "fought": "fight", "froze": "freeze", "frozen": "freeze", "hurt": "hurt",
    "was": "be", "were": "be", "been": "be", "is": "be", "are": "be", "am": "be",
    "has": "have", "had": "have", "does": "do", "goes": "go",
}

# Placeholders / function words that never decide whether two expressions are "the same".
IGNORED = {
    "a", "an", "the", "one", "ones", "someone", "something", "somebody", "your", "my", "his", "her",
    "their", "its", "our", "ones'", "one's", "oneself", "yourself", "himself", "herself",
    "themselves", "itself", "ourselves", "myself", "to", "be",
}

_TOKEN_RE = re.compile(r"[a-z0-9\u00c0-\u024f]+(?:'[a-z]+)?")
_SOUND_RE = re.compile(r"\[sound:[^\]]+\]")
_TAG_RE = re.compile(r"<[^>]+>")


def _plain(text: str) -> str:
    t = _SOUND_RE.sub(" ", html.unescape(text or ""))
    t = _TAG_RE.sub(" ", t)
    t = "".join(c for c in unicodedata.normalize("NFKD", t) if not unicodedata.combining(c))  # caf\u00e9 == cafe
    return t.lower().replace("\u2019", "'")


def tokens(text: str) -> list[str]:
    out = []
    for m in _TOKEN_RE.findall(_plain(text)):
        out.append(m[:-2] if m.endswith("'s") else m)
    return out


def _collapse_double(s: str) -> str:
    return s[:-1] if len(s) > 3 and s[-1] == s[-2] and s[-1] not in "lsz" else s


def variants(word: str) -> set[str]:
    """Every plausible dictionary-form stem of `word` (including the word itself)."""
    w = word.lower()
    out = {w}
    base = IRREGULAR.get(w)
    if base:
        out.add(base)
    if len(w) > 4 and w.endswith("ies"):
        out.add(w[:-3] + "y")
    if len(w) > 4 and w.endswith("ied"):
        out.add(w[:-3] + "y")
    if len(w) > 3 and w.endswith("es") and not w.endswith("ees"):
        out.add(w[:-2])
        out.add(w[:-1])
    if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        out.add(w[:-1])
    if len(w) > 4 and w.endswith("ed"):
        out.update({w[:-2], w[:-1], _collapse_double(w[:-2])})
    if len(w) > 5 and w.endswith("ing"):
        stem = w[:-3]
        out.update({stem, stem + "e", _collapse_double(stem)})
    return {v for v in out if len(v) >= 2}


def _content_tokens(text: str) -> list[str]:
    return [t for t in tokens(text) if t not in IGNORED]


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9\u00c0-\u024f]+", "", _plain(text))


def terms_match(a: str, b: str) -> bool:
    """True when two terms are the same expression up to inflection, possessive/placeholder
    words and spacing ("wishlist" == "wish list", "cried with joy" == "cry with joy",
    "lose one's temper" == "lost his temper")."""
    if not a or not b:
        return False
    if _squash(a) == _squash(b):
        return True
    ta, tb = _content_tokens(a), _content_tokens(b)
    if not ta or len(ta) != len(tb):
        return False
    return all(variants(x) & variants(y) for x, y in zip(ta, tb))


_JOINER = re.compile(r"\s+/\s+")


def covered_by(term: str, card_term: str) -> bool:
    """True when `card_term` accounts for `term`. A card that teaches two expressions together carries them in ONE term
    joined with " / " ("hurry / rush"), and it covers each of them; terms_match alone compares whole terms and misses that."""
    if not term or not card_term:
        return False
    a = [term] + [x for x in _JOINER.split(term) if x.strip()]
    b = [card_term] + [x for x in _JOINER.split(card_term) if x.strip()]
    return any(terms_match(x, y) for x in a for y in b)


def sentence_contains_term(sentence: str, term: str) -> bool:
    """True when every content word of `term` occurs in `sentence` in some inflected form.
    Used to make sure a teacher example really is an example OF the term."""
    stoks = tokens(sentence)
    svars: set[str] = set()
    for t in stoks:
        svars |= variants(t)
    needed = _content_tokens(term)
    if not needed:
        return False
    return all(variants(t) & svars for t in needed)


_PLAIN_FIELD_RE = re.compile(r"\[sound:[^\]]+\]")


def plain_front(front_html: str) -> str:
    """Front field -> bare term text (sound tag removed)."""
    return _PLAIN_FIELD_RE.sub("", front_html or "").strip()
