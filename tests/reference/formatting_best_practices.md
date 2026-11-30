# Formatting yardstick for the formatting check - researched best practices
# Scope: visual/format only. What the teacher said (completeness, wording, order) is judged against the transcript, not against this file.
# Run the measurable checks:  python tests\check_formatting.py   (reads Anki through AnkiConnect, changes nothing)

| # | Criterion | Source | How it is measured | Notes |
|---|-----------|--------|--------------------|-------|
| F1 | Body text contrast >= 4.5:1; large text (>= 24px, or >= 19px bold) >= 3:1 | WCAG 2.2 SC 1.4.3 (read through a secondary summary: https://www.disabilityworld.org/toolkit/standards/wcag/1-4-3-contrast-minimum/ ; the W3C normative text was not retrieved) | check_formatting.py: every text colour in the stored note-type CSS against its background | dark mode needs its own ratios, so every theme variant is checked |
| F2 | Text of the opposite direction inside a paragraph is marked up (dir attribute / isolate), not left to the bidi algorithm | W3C i18n, inline bidi markup: https://www.w3.org/International/articles/inline-bidi-markup/bidi_examples.en | check_formatting.py: Latin words left outside a dir="ltr" span in Arabic paragraphs | the inline-block rule for long English phrases is our own addition, not from this source |
| F3 | Right-to-left cards carry an rtl base direction | Anki manual, Text Direction: https://docs.ankiweb.net/manual/templates/styling.md | check_formatting.py: Arabic-bearing backs carry dir="rtl" | |
| F4 | Dark/light handled through Anki's nightMode class (or an equivalent theme switch) | Anki manual, Night Mode: https://docs.ankiweb.net/ankimobile/night-mode.md | check_formatting.py: nightMode / prefers-color-scheme present in the CSS | Design decision: fixed dark theme, no light variant. Not scored as a failure. |
| F5 | One idea per card, shortest possible answer (minimum information principle) | Wozniak, Twenty rules: https://www.supermemo.com/en/archives1990-2015/articles/20rules | not scored | KNOWN DIVERGENCE, design decision: each rule or comparison stays ONE card, a focused summary in the teacher's words, complete, without filler. Never proposed again. |

Not covered by any source found (do not claim): line length, font size on phones, appearance inside AnkiDroid / AnkiMobile (checks run on Edge renders, not on the apps).
