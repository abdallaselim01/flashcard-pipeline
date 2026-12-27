"""
Grounding for AI-proposed card text: prove new content is real, and let code scope-guard AI
edits without arbitrating word-level linguistic judgment calls it cannot safely make.

1. Grounding (ground_items): for course.ground_meanings courses the model returns
   `meaning_source`, a contiguous excerpt copied from the caption transcript; code checks
   that the excerpt really occurs in the transcript (contains_phrase / normalize). This is
   real evidence, not a guess -- normalize() only collapses variants that are true, low-risk
   orthographic looseness in Arabic (hamza-dropping, \u0629/\u0647, \u0649/\u064a), never letters that
   distinguish different real words.

2. Scope guards (orthography_only / inflection_ok / term_respelling_only) used by proofread.py.
   Deciding WHETHER a same-length, similar-looking word is "the same word respelled" versus a
   genuinely different word is a meaning judgment, not a spelling-pattern one: Arabic's
   triliteral-root system means many minimal pairs (\u062f\u0631\u0628 "path/trained" vs \u0636\u0631\u0628 "hit",
   \u0633\u0627\u0631 "walked" vs \u0635\u0627\u0631 "became", \u062a\u0627\u0628 "repented" vs \u0637\u0627\u0628 "became pleasant") differ by
   exactly one letter and are the same length as any genuine misspelling of either -- no
   string-similarity rule (edit distance, letter-confusion tables, length gates) can tell
   these apart, because the two cases look identical as strings. Earlier versions of this
   module tried exactly that and either let real-word swaps slip through or blocked correct
   fixes; both failure modes trace to the same root cause. That decision is left to the model
   (proofread.py's system prompt scopes it narrowly to spelling/verb-form/term-spelling only).
   Code here only checks the SHAPE of the edit stayed in scope -- same word count, no
   disproportionate growth -- which needs no understanding of what the words mean, so it can't
   make that mistake in either direction. The human review step (preview.md) is the real
   safety net for the residual case of a genuinely wrong same-shape word swap.

meaning_status: "verified" | "reworded" | "unverified". Raw caption spelling is NEVER put on a
card (spelling must always be correct).
"""
from __future__ import annotations
from . import settings

import html
import re

_DIACRITICS = re.compile(r"[\u064B-\u065F\u0670\u0640]")
_ALEF_VARIANTS = re.compile(r"[\u0623\u0625\u0622\u0671]")
_NON_WORD = re.compile(r"[^\w\s]|_")


def normalize(text: str) -> str:
    """Spelling-insensitive form used ONLY for comparison, never for display. Collapses only
    true orthographic looseness (hamza forms, \u0629/\u0647, \u0649/\u064a, diacritics, punctuation) --
    never letters that distinguish different real words."""
    t = html.unescape(text or "")
    t = t.replace("\u200f", " ").replace("\u200e", " ")
    t = _DIACRITICS.sub("", t)
    t = _ALEF_VARIANTS.sub("\u0627", t)
    t = t.replace("\u0649", "\u064A").replace("\u0626", "\u064A")
    t = t.replace("\u0629", "\u0647").replace("\u0624", "\u0648")
    t = _NON_WORD.sub(" ", t.lower())
    return re.sub(r"\s+", " ", t).strip()


# Arabic clitics that attach to the front of a word ("\u0627\u0644" the, "\u0648" and, "\u0628" by/with, ...). An
# excerpt that differs from the transcript ONLY by such a prefix on its first word is still the
# instructor's own word ("\u0637\u064a\u0627\u0631" extracted from his "\u0627\u0644\u0637\u064a\u0627\u0631"), not a paraphrase.
_CLITICS = ("\u0648\u0627\u0644", "\u0628\u0627\u0644", "\u0643\u0627\u0644", "\u0641\u0627\u0644", "\u0644\u0644", "\u0627\u0644", "\u0648", "\u0628", "\u0644", "\u0643", "\u0641")


def find_phrase(normalized_haystack: str, normalized_needle: str) -> int:
    """Position (in the space-padded transcript) of a whole-word excerpt, or -1. Tolerates ONE difference:
    a clitic prefix present on only one side of the excerpt's first word. The position is what lets code
    order the instructor's statements by where he said them."""
    if not normalized_needle:
        return -1
    hay = f" {normalized_haystack} "
    i = hay.find(f" {normalized_needle} ")
    if i >= 0:
        return i
    first, _, rest = normalized_needle.partition(" ")
    tail = f" {rest}" if rest else ""
    if len(first) >= 3:
        for c in _CLITICS:
            i = hay.find(f" {c}{first}{tail} ")
            if i >= 0:
                return i
    for c in _CLITICS:
        if first.startswith(c) and len(first) - len(c) >= 3:
            i = hay.find(f" {first[len(c):]}{tail} ")
            if i >= 0:
                return i
    return -1


def contains_phrase(normalized_haystack: str, normalized_needle: str) -> bool:
    """Whole-word containment of an excerpt in the transcript (see find_phrase for the one tolerance)."""
    return find_phrase(normalized_haystack, normalized_needle) >= 0


def orthography_only(old: str, new: str) -> bool:
    """True if `new` is a same-shape edit of `old`: identical after normalize(), or the same
    word count with no word growing disproportionately. Does NOT judge whether a changed word
    is "the same word, correctly spelled" versus a different word -- see module docstring for
    why that call is left to the model, not to a string-shape rule."""
    a, b = normalize(old), normalize(new)
    if a == b:
        return True
    ow, nw = a.split(), b.split()
    if len(ow) != len(nw):
        return False
    return all(len(x) <= len(y) * 2 + 3 and len(y) <= len(x) * 2 + 3 for x, y in zip(ow, nw))


def inflection_ok(old: str, new: str) -> bool:
    """Alias of orthography_only: the shape check is the same regardless of whether the edit
    is a spelling fix or a verb-form change -- neither is arbitrated by code (see above)."""
    return orthography_only(old, new)


def term_respelling_only(old: str, new: str) -> bool:
    """True if two English terms differ only by spacing/hyphens/case ("mark down" -> "markdown").
    Purely mechanical (no linguistic judgment needed), so this one stays a hard rule."""
    squash = lambda s: re.sub(r"[\s\-]+", "", (s or "").lower())
    return squash(old) == squash(new)


MAX_TEACHER_EXAMPLES = settings.get("cards.max_teacher_examples")

_DEF_SEPARATOR = re.compile(r"\s[-\u2013\u2014]\s")
_FILLER = {"\u0627\u0648", "\u0648"}  # "او" / "و": "or" / "and" between synonyms


def strip_gloss_echo(gloss: str, definition: str) -> str:
    """The instructor's explanation often OPENS with the word's Arabic equivalent
    ("\u064a\u064f\u0642\u0644\u0645 - \u0642\u0637\u0639 \u0627\u0644\u0623\u063a\u0635\u0627\u0646 ..."). Once the card shows that equivalent as the bold gloss, repeating it
    at the start of the definition is noise ("\u064a\u0642\u0644\u0645 \u2014 \u064a\u064f\u0642\u0644\u0645 - \u0642\u0637\u0639 ..."). Removes that leading echo, and only
    when the text before the first dash is made of the gloss's own words (one side's words are
    a subset of the other's); anything else is left untouched."""
    gloss_words = set(normalize(gloss).split()) - _FILLER
    parts = _DEF_SEPARATOR.split(definition or "", maxsplit=1)
    if not gloss_words or len(parts) != 2 or not parts[1].strip():
        return definition
    head_words = set(normalize(parts[0]).split()) - _FILLER
    if head_words and len(head_words) <= 6 and (head_words <= gloss_words or gloss_words <= head_words):
        return parts[1].strip()
    return definition


def align_terms_with_story(items, story_text: str) -> list[tuple[str, str]]:
    """A term that is only a respelling of how the story writes it ("flowerbed" vs the story's
    "flower bed", "check in" vs "check-in") takes the STORY's spelling, so the card matches the
    sentence shown on it and a re-run cannot flip it back and forth. Same letters only -- never
    a different word. Returns [(old, new)] for the terms changed."""
    if not story_text:
        return []
    squash = lambda s: re.sub(r"[^a-z0-9]+", "", (s or "").lower())
    words = re.findall(r"[A-Za-z0-9']+(?:-[A-Za-z0-9']+)*", story_text)
    seen = {}
    for n in (1, 2, 3, 4):
        for i in range(len(words) - n + 1):
            cand = " ".join(words[i:i + n])
            seen.setdefault(squash(cand), cand)
    changed = []
    for it in items:
        if getattr(it, "category", "") != "vocabulary":
            continue
        cand = seen.get(squash(it.term))
        if cand and cand.lower() != it.term.lower():
            new = cand if it.term != it.term.lower() else cand.lower()
            changed.append((it.term, new))
            it.term = new
    return changed


def strip_gloss_echo_items(items) -> int:
    """Applies strip_gloss_echo to every compare row of every item, in place. Returns the count."""
    changed = 0
    for it in items:
        for p in getattr(it, "compare", None) or []:
            new = strip_gloss_echo(p.gloss, p.definition) if (p.gloss or "").strip() else p.definition
            if new != p.definition:
                p.definition = new
                changed += 1
    return changed


def ground_teacher_examples(items, transcript_text: str) -> dict:
    """Keeps only the instructor-given examples that are real and relevant, in place:
      * `source` must be a genuine excerpt of the transcript (same proof as meaning_source),
      * the sentence must contain the term (any inflected form; for a differences item, at
        least one contrasted word) -- otherwise it is not an example OF this card,
      * it must not just repeat the story `example`, nor an earlier example,
      * at most MAX_TEACHER_EXAMPLES per card.
    Also reports differences items that came back without a per-word Arabic `gloss`."""
    from .termkey import sentence_contains_term

    haystack = normalize(transcript_text)
    stats = {"kept": 0, "dropped": 0, "dropped_terms": [], "missing_gloss": []}
    for it in items:
        compare = getattr(it, "compare", None) or []
        if getattr(it, "category", "") == "differences" and any(not (p.gloss or "").strip() for p in compare):
            stats["missing_gloss"].append(it.term)
        terms = [p.term for p in compare] or [it.term]
        seen = {normalize(getattr(it, "example", "") or "")}
        kept = []
        for ex in getattr(it, "teacher_examples", None) or []:
            key = normalize(ex.sentence)
            ok = (
                bool(key)
                and key not in seen
                and contains_phrase(haystack, normalize(ex.source))
                and any(sentence_contains_term(ex.sentence, t) for t in terms)
            )
            if ok and len(kept) < MAX_TEACHER_EXAMPLES:
                kept.append(ex)
                seen.add(key)
                stats["kept"] += 1
            else:
                stats["dropped"] += 1
                if it.term not in stats["dropped_terms"]:
                    stats["dropped_terms"].append(it.term)
        it.teacher_examples = kept
    return stats


def _strip_clitic(w: str) -> str:
    for c in _CLITICS:
        if w.startswith(c) and len(w) - len(c) >= 3:
            return w[len(c):]
    return w


def _word_forms(w: str) -> set[str]:
    """Spellings under which the instructor may have said `w` in the captions: with/without a
    clitic prefix, and (for a verb) with another person prefix (\u064a\u0635\u0639\u062f / \u062a\u0635\u0639\u062f) -- the cards
    keep verbs in the 3rd-person base form while he often says them to "you"."""
    base = _strip_clitic(w)
    forms = {w, base}
    if len(base) >= 4 and base[0] in "\u064a\u062a\u0646\u0627":
        forms |= {c + base[1:] for c in "\u064a\u062a\u0646\u0627"}
    return forms


def meaning_supported(transcript_words: list[str], meaning: str, min_ratio: float = 0.85, slack: int = 4) -> bool:
    """True when (almost) every word of `meaning` occurs, IN ORDER, inside one short stretch of the
    transcript. This is the check that survives real auto-captions: it tolerates ASR noise words
    inserted inside the phrase ("\u064a\u0635\u0641\u0642 \u0642 \u0628\u062d\u0631\u0627\u0631\u0629"), the definite article on some words and not others, and
    verb person -- while a meaning the instructor never said still fails."""
    mw = normalize(meaning).split()
    if not mw:
        return False
    first_forms = _word_forms(mw[0])
    best = 0
    for i, w in enumerate(transcript_words):
        if not (_word_forms(w) & first_forms):
            continue
        matched, pos = 1, i + 1
        limit = i + len(mw) + slack
        for target in mw[1:]:
            tf = _word_forms(target)
            j = pos
            while j < min(limit, len(transcript_words)) and not (_word_forms(transcript_words[j]) & tf):
                j += 1
            if j < min(limit, len(transcript_words)):
                matched += 1
                pos = j + 1
        best = max(best, matched)
        if best == len(mw):
            break
    return best / len(mw) >= min_ratio


def words_covered(meaning: str, source: str) -> bool:
    """True when EVERY word of `meaning` is literally one of the instructor's words in `source`
    (orthography and the article/conjunction clitic aside). That is pure string identity, which code
    does best. Anything else -- a respelling, a tense/number normalization, or a genuinely different word
    (a formal word for his colloquial one) -- is a LINGUISTIC judgment, so it is NOT decided here by a
    similarity threshold: the item is reported 'reworded' and meaning_repair asks the model to judge it
    (same words, or not) and to fix it, with code checking the evidence. Words the model DROPPED are fine."""
    src: set[str] = set()
    for w in normalize(source).split():
        src |= {w, _strip_clitic(w)}
    return all({w, _strip_clitic(w)} & src for w in normalize(meaning).split())


_EDGE_PUNCT = " \t\r\n.,;:!?\"'()[]{}\u00ab\u00bb\u201c\u201d\u2018\u2019\u060c\u061b\u061f-\u2013\u2014\u2026"


def _same_first_word(a: str, b: str) -> bool:
    """Same word, or the same word with a clitic prefix on one side only (find_phrase's one tolerance)."""
    return a == b or (min(len(a), len(b)) >= 3 and any(a == c + b or b == c + a for c in _CLITICS))


def locate(transcript_text: str, source: str) -> str | None:
    """The instructor's LITERAL words behind an excerpt: the matching tokens of the transcript itself, whitespace
    collapsed and the punctuation around them trimmed (None when the excerpt is not in the transcript). Copying
    is code's job: whatever a model wrote for a card's meaning, a word it "corrected" (his colloquial \u0627\u0644\u0642\u0637\u0631
    to the formal \u0627\u0644\u0642\u0637\u0627\u0631) never reaches the card, because the card gets his own text."""
    raw = (transcript_text or "").split()
    words, owner = [], []
    for k, tok in enumerate(raw):
        for w in normalize(tok).split():
            words.append(w)
            owner.append(k)
    needle = normalize(source).split()
    n = len(needle)
    if not n:
        return None
    # an exact match anywhere wins over the first clitic-tolerant one: a word that only differs by a prefix
    # (فعل inside an earlier explanation) must never stand in for the word he actually said (بالفعل)
    for exact in (True, False):
        for start in range(len(words) - n + 1):
            first_ok = words[start] == needle[0] if exact else _same_first_word(words[start], needle[0])
            if first_ok and words[start + 1:start + n] == needle[1:]:
                return " ".join(raw[owner[start]:owner[start + n - 1] + 1]).strip(_EDGE_PUNCT)
    return None


def ground_items(items, transcript_text: str) -> dict:
    """Sets meaning_status on every vocabulary item; never replaces the model's
    (correctly spelled) meaning with raw caption text."""
    haystack = normalize(transcript_text)
    stats = {"verified": 0, "reworded": 0, "unverified": 0, "unverified_terms": [], "reworded_terms": []}
    for it in items:
        if getattr(it, "category", "vocabulary") != "vocabulary":
            continue
        src = normalize(it.meaning_source)
        if not contains_phrase(haystack, src):
            # The model's quote is not a literal excerpt of the transcript: nothing to check the meaning
            # against. Whether the MEANING is nevertheless his own words is a linguistic judgment, so it is
            # not guessed here (a similarity search of the whole transcript used to do that): the item goes to
            # meaning_repair, where the model finds the real excerpt and code verifies it.
            it.meaning_status = "unverified"
            stats["unverified"] += 1
            stats["unverified_terms"].append(it.term)
        elif words_covered(it.meaning, src):
            it.meaning_status = "verified"
            stats["verified"] += 1
        else:
            it.meaning_status = "reworded"
            stats["reworded"] += 1
            stats["reworded_terms"].append(it.term)
    return stats