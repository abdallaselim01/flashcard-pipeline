"""Formatting checks (F1-F6) on the cards in Anki, against tests/reference/formatting_best_practices.md.

Read-only: AnkiConnect queries only, no AI calls. Used by `python tests/check_formatting.py` (the "check" protocol) and by the
pipeline after every lesson, so a formatting regression shows up in that run's log and toast instead of when the learner
meets the card.
"""
from __future__ import annotations

import re

from .languages import EXPLANATION_LANGUAGE, RTL, SCRIPT_RE, localize
from .anki import _invoke

DEFAULT_MODEL = localize("{target} Vocabulary (TTS)")


def lum(h):
    h = h.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    r, g, b = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def ratio(a, b):
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def unmarked_latin(back: str) -> list[str]:
    """The Latin words of a card's Back that sit in NO English-only region -- the words an Arabic line would lay out in reverse.

    The English-only regions are exactly the ones anki.py renders: example boxes, UI labels, `.en` blocks, the rule-section title
    (ONE left-to-right block, deliberately without per-word spans: see tests/test_rule_title_direction.py) and the dir="ltr" spans
    around an English run inside Arabic text. tests/test_formatting_check.py feeds this function the renderer's own output, so a
    change to the markup that this function does not know about fails a test instead of showing "Formatting FAILED" after a run."""
    h = back
    h = re.sub(r"<audio[^>]*>.*?</audio>", " ", h, flags=re.S)
    h = re.sub(r'<div class="rule-ex"[^>]*>.*?</div>', " ", h, flags=re.S)          # example boxes are pure English blocks
    h = re.sub(r'<(p|div|span)[^>]*class="[^"]*\ben\b[^"]*"[^>]*>.*?</\1>', " ", h, flags=re.S)
    h = re.sub(r'<div class="vocab-example"[^>]*>.*?</div>', " ", h, flags=re.S)
    h = re.sub(r'<div class="(?:vocab-label|rule-examples-label)"[^>]*>.*?</div>', " ", h, flags=re.S)  # UI labels are standalone blocks, not text mixed into an Arabic paragraph
    h = re.sub(r'<div class="rule-section-title"[^>]*\bdir="ltr"[^>]*>.*?</div>', " ", h, flags=re.S)  # an English-only title: one LTR block
    h = re.sub(r'<span dir="ltr">.*?</span>', " ", h, flags=re.S)                    # marked-up English runs
    text = re.sub(r"<[^>]+>", " ", h)
    return re.findall(r"[A-Za-z][A-Za-z'\u2019-]*", text)


def check_formatting(deck: str, model: str = DEFAULT_MODEL) -> tuple[list[tuple[str, str, str]], int]:
    """([(id, status, detail), ...] sorted by id, the number of notes checked). A status is PASS, FAIL, UNKNOWN, DECIDED
    or NOT SCORED; only FAIL is a problem."""
    results = []  # (id, status, detail)
    css = _invoke("modelStyling", modelName=model)["css"]

    # F1 - contrast of every text colour in the stored CSS (large text = font-size >= 24px or bold >= 19px; sizes in em are not
    # resolved here, so every pair is held to the stricter 4.5:1)
    bgm = re.search(r"\.card\s*\{[^}]*?background(?:-color)?:\s*(#[0-9a-fA-F]{3,6})", css, re.S)
    card_bg = bgm.group(1) if bgm else None
    bad, worst = [], None
    if card_bg:
        for m in re.finditer(r"([^{}]+)\{([^}]*)\}", css):
            sel, body = m.group(1).strip().split("\n")[-1].strip(), m.group(2)
            c = re.search(r"(?<![-\w])color:\s*(#[0-9a-fA-F]{3,6})", body)
            if not c:
                continue
            lb = re.search(r"background(?:-color)?:\s*(#[0-9a-fA-F]{3,6})", body)
            r = ratio(c.group(1), lb.group(1) if lb else card_bg)
            worst = r if worst is None else min(worst, r)
            if r < 4.5:
                bad.append(f"{sel[:40]} {c.group(1)} {r:.2f}:1")
        results.append(("F1", "PASS" if not bad else "FAIL", f"lowest ratio {worst:.2f}:1" + (f"; below 4.5: {bad}" if bad else "")))
    else:
        results.append(("F1", "UNKNOWN", "card background not found in CSS"))

    # F4 - theme handling
    themed = "nightMode" in css or "prefers-color-scheme" in css
    results.append(("F4", "PASS" if themed else "DECIDED", "nightMode/prefers-color-scheme present" if themed else "fixed dark theme: user decision (2026-11-09), not a failure"))

    # F2 / F3 - on the real cards
    ids = _invoke("findNotes", query=f'deck:"{deck}"')
    notes = _invoke("notesInfo", notes=ids) if ids else []
    leaks, rtl_missing, arabic_cards = [], [], 0
    for n in notes:
        front = n["fields"]["Front"]["value"]
        back = n["fields"]["Back"]["value"]
        if not RTL or not SCRIPT_RE.search(back):
            continue
        arabic_cards += 1
        if 'dir="rtl"' not in back and "direction: rtl" not in back and "direction:rtl" not in back:
            rtl_missing.append(re.sub(r"<[^>]+>|\[sound:[^\]]*\]", "", front).strip()[:30])
        left = unmarked_latin(back)
        if left:
            leaks.append((re.sub(r"<[^>]+>|\[sound:[^\]]*\]", "", front).strip()[:30], left[:4]))
    if RTL:
        results.append(("F2", "PASS" if not leaks else "FAIL", f"{arabic_cards} {EXPLANATION_LANGUAGE}-bearing cards; " + ("no unmarked Latin words" if not leaks else f"{len(leaks)} cards with unmarked Latin words, e.g. {leaks[:3]}")))
        results.append(("F3", "PASS" if not rtl_missing else "FAIL", f"{arabic_cards} {EXPLANATION_LANGUAGE}-bearing cards; " + ("all carry an rtl base direction" if not rtl_missing else f"missing on {rtl_missing[:5]}")))
    else:
        results += [(k, "NOT SCORED", "applies to right-to-left explanation languages only") for k in ("F2", "F3")]
    # F6 - what the learner actually reads must carry no raw escape or markup residue. F2 cannot see this: a stray "n" after a
    # literal backslash is wrapped in a dir=ltr span like any marked English run, so F2 passes while the card shows "\\n".
    import html as _html
    dirty = []
    for n in notes:
        for fld in ("Front", "Back"):
            v = n["fields"][fld]["value"]
            v = re.sub(r"<audio[^>]*>.*?</audio>|\[sound:[^\]]*\]", " ", v, flags=re.S)
            vis = _html.unescape(re.sub(r"<[^>]+>", "", v))
            found = [name for name, rx in (("backslash", r"\\"), ("literal **", r"\*\*")) if re.search(rx, vis)]
            if found:
                dirty.append((re.sub(r"<[^>]+>|\[sound:[^\]]*\]", "", n["fields"]["Front"]["value"]).strip()[:30], fld, found))
    results.append(("F6", "PASS" if not dirty else "FAIL", f"{len(notes)} notes; " + ("no raw escape/markup residue in visible text" if not dirty else f"{len(dirty)} fields with residue, e.g. {dirty[:3]}")))
    results.append(("F5", "NOT SCORED", "known divergence, user decision: one card per rule/comparison"))
    return sorted(results), len(notes)
