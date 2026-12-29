"""
Grammar-pattern practice + the "I finished" button for the cycle-review page.

The teacher's method asks for two kinds of production between lessons: sentences of your own
built from the cycle's WORDS (review.py's writing task) and sentences "walking the same
pattern" as the grammar notes you wrote down. This is the second one: three patterns picked
from the rule-card sections taught in THIS cycle, each with its own box and a "Check" button
that sends the sentence plus the pattern to the listener (POST /correct with a `pattern`),
which answers with the corrected text, an Arabic comment and whether the pattern was really
used (production.correct_pattern_writing).

Picking: only sections taught in the cycle (review._cycle_rule_cards already filtered
them), preferring ones that have example sentences, one section per rule card first (so the
three are different rules where possible), spread across the cycle's lessons rather than
all from the same day.

The page-level script/CSS live here (appended to review.py's) so the existing "Check"
handler for the word task stays untouched.
"""
from __future__ import annotations
from . import settings

import html as html_mod
import json
import re

from .config import LISTENER_PORT

PATTERNS_PER_CYCLE = settings.get("review.patterns_per_cycle")

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")
_TITLE = re.compile(r'<div class="rule-section-title"[^>]*>(.*?)</div>', re.S)
_PARA = re.compile(r"<p\b[^>]*>(.*?)</p>", re.S)
_ITEM = re.compile(r"<li\b[^>]*>(.*?)</li>", re.S)


def _text(fragment: str) -> str:
    # Inline tags only (spans) inside titles/paragraphs/list items, so dropping them leaves no gaps.
    return _WS.sub(" ", html_mod.unescape(_TAG.sub("", fragment))).strip()


def section_info(section_html: str) -> dict:
    """Plain-text title / Arabic explanation / example sentences of one rendered rule section."""
    m = _TITLE.search(section_html)
    paragraphs = [t for t in (_text(p) for p in _PARA.findall(section_html)) if t]
    examples = [t for t in (_text(i) for i in _ITEM.findall(section_html)) if t]
    return {"title": _text(m.group(1)) if m else "", "explanation": "\n".join(paragraphs), "examples": examples}


def _spread(items: list, k: int) -> list:
    """k items spread evenly over the list (first, middle, last ...), in order."""
    if k <= 0:
        return []
    if len(items) <= k:
        return list(items)
    if k == 1:
        return [items[0]]
    return [items[int(i * (len(items) - 1) / (k - 1) + 0.5)] for i in range(k)]


def pick_pattern_sections(cards: list[dict], n: int = PATTERNS_PER_CYCLE) -> list[dict]:
    """`cards` = review._cycle_rule_cards(): [{"front": ..., "sections": [(lesson_no|None, html)]}]."""
    cands = []
    for ci, card in enumerate(cards):
        rule = _text(card["front"])
        for lesson_no, html in card["sections"]:
            info = section_info(html)
            if not info["title"] and not info["explanation"]:
                continue
            cands.append({**info, "rule": rule, "html": html,
                          "order": (lesson_no if lesson_no is not None else 10 ** 6, ci)})
    cands.sort(key=lambda c: c["order"])
    with_examples = [c for c in cands if c["examples"]]
    pool = with_examples if len(with_examples) >= n else cands

    firsts, seen_rules = [], set()
    for c in pool:
        if c["rule"] not in seen_rules:
            seen_rules.add(c["rule"])
            firsts.append(c)
    chosen = _spread(firsts, n)
    if len(chosen) < n:  # fewer distinct rules than patterns wanted: top up from the other sections
        taken = {id(c) for c in chosen}
        chosen += _spread([c for c in pool if id(c) not in taken], n - len(chosen))
        chosen.sort(key=lambda c: c["order"])
    return chosen


def pattern_practice_section(course, cycle_no: int, cards: list[dict]) -> str:
    picks = pick_pattern_sections(cards)
    if not picks:
        return '<p class="review-empty">No rules in this cycle to practise.</p>'
    esc = lambda s: html_mod.escape(s, quote=False)  # noqa: E731
    blocks = [
        '<p class="review-instructions">Write a sentence (or two) of your own for each pattern below — '
        'without copying the examples — then press “Check”.</p>'
    ]
    for i, p in enumerate(picks, 1):
        box_id = f"pattern-box-{cycle_no:02d}-{i}"
        payload = {k: p[k] for k in ("rule", "title", "explanation", "examples")}
        data = html_mod.escape(json.dumps(payload, ensure_ascii=False), quote=True)
        head = f"{p['rule']} · {p['title']}" if p["title"] else p["rule"]
        blocks.append(
            '<div class="review-pattern">'
            f'<div class="rp-head">{esc(head)}</div>'
            f'<details class="rp-hint"><summary>Remind me of the pattern</summary>{p["html"]}</details>'
            f'<textarea class="review-writing-box" id="{box_id}" '
            'placeholder="Write your sentence here..." '
            f'data-storage-key="cycle_{cycle_no:02d}_pattern_{i}"></textarea>'
            '<div class="review-correct-row">'
            f'<button type="button" class="review-pattern-btn" data-box="{box_id}" '
            f'data-course="{html_mod.escape(course.id)}" data-pattern="{data}">Check ✓</button>'
            '<span class="review-correct-status"></span>'
            '</div>'
            '<div class="review-correct-result" style="display:none"></div>'
            '</div>'
        )
    return "".join(blocks)


def done_button_html(course_id: str, cycle_no: int) -> str:
    return (
        '<div class="review-done">'
        '<p>When you finish the review, press this button so the reminders stop.</p>'
        f'<button type="button" class="review-done-btn" data-course="{html_mod.escape(course_id)}" '
        f'data-cycle="{cycle_no}">I finished the cycle {cycle_no} review ✓</button>'
        '<span class="review-done-status"></span>'
        '</div>'
    )


PRACTICE_CSS = """
.review-pattern { background:#2f2f31; border-radius:10px; padding:14px 16px; margin-bottom:16px; }
.rp-head { unicode-bidi:plaintext; text-align:start; font-weight:700; color:#7fc8f8; margin-bottom:8px; }
details.rp-hint { margin-bottom:6px; }
details.rp-hint > summary { cursor:pointer; color:#9aa0a6; font-size:0.9em; text-align:left; direction:ltr; }
.review-pattern-btn { background:#5aa9e6; color:#0d1b26; border:none; border-radius:8px; padding:10px 18px;
  font-weight:700; font-size:0.95em; cursor:pointer; }
.review-pattern-btn:disabled { opacity:0.6; cursor:default; }
.review-done { text-align:center; margin: 8px 0 24px; padding-top:18px; border-top:1px solid #3a3a3c; }
.review-done p { color:#9aa0a6; margin:0 0 10px; }
.review-done-btn { background:#8fd6a8; color:#10261a; border:none; border-radius:8px; padding:12px 22px;
  font-weight:700; font-size:1em; cursor:pointer; }
.review-done-btn:disabled { opacity:0.6; cursor:default; }
.review-done-status { display:block; margin-top:10px; color:#8fd6a8; min-height:1.2em; }
"""

_SCRIPT = """
(function () {
  var BASE = 'http://127.0.0.1:__PORT__';
  function esc(s) { return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }
  function post(path, body) {
    return fetch(BASE + path, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Review-Token': window.REVIEW_TOKEN }, body: JSON.stringify(body) })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, data: d }; }); });
  }

  document.querySelectorAll('.review-pattern-btn').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var box = document.getElementById(btn.dataset.box);
      var resultEl = btn.parentElement.nextElementSibling;
      var statusEl = btn.parentElement.querySelector('.review-correct-status');
      var text = (box.value || '').trim();
      if (!text) { statusEl.textContent = 'Write something first.'; return; }
      btn.disabled = true;
      statusEl.textContent = 'Checking ...';
      resultEl.style.display = 'none';
      post('/correct', { text: text, course_id: btn.dataset.course, pattern: JSON.parse(btn.dataset.pattern) })
        .then(function (res) {
          statusEl.textContent = '';
          btn.disabled = false;
          resultEl.style.display = 'block';
          if (!res.ok) {
            resultEl.className = 'review-correct-result rc-error';
            resultEl.innerHTML = '<div class="rc-text">Could not check: ' + esc(res.data.error || 'unknown error') +
              '<br>(make sure the listener is running in the background)</div>';
            return;
          }
          var d = res.data;
          resultEl.className = 'review-correct-result';
          resultEl.innerHTML =
            '<h4>Corrected</h4><div class="rc-text">' + esc(d.corrected_text) + '</div>' +
            (d.feedback ? '<div class="rc-feedback">' + esc(d.feedback) + '</div>' : '') +
            '<div class="rc-words">' + (d.followed_pattern ? '✅ You applied the pattern correctly' : '⚠️ The pattern is not applied correctly yet — try again') + '</div>';
          saveResult(box, resultEl);
        })
        .catch(function () {
          statusEl.textContent = '';
          btn.disabled = false;
          resultEl.style.display = 'block';
          resultEl.className = 'review-correct-result rc-error';
          resultEl.innerHTML = '<div class="rc-text">Could not reach the local listener. It usually comes back by itself within a few minutes (a guard restarts it); wait a moment and try again.</div>';
        });
    });
  });

  document.querySelectorAll('.review-done-btn').forEach(function (btn) {
    var key = 'flashcard_review_done_cycle_' + btn.dataset.cycle;
    var statusEl = btn.parentElement.querySelector('.review-done-status');
    try { if (localStorage.getItem(key)) statusEl.textContent = '✓ This cycle is recorded as reviewed'; } catch (e) {}
    btn.addEventListener('click', function () {
      btn.disabled = true;
      statusEl.textContent = '...';
      post('/reviewed', { course_id: btn.dataset.course, cycle_no: parseInt(btn.dataset.cycle, 10) })
        .then(function (res) {
          btn.disabled = false;
          if (!res.ok) { statusEl.textContent = 'Could not record: ' + (res.data.error || 'unknown error'); return; }
          statusEl.textContent = '✓ Done — reminders stopped for this cycle';
          try { localStorage.setItem(key, '1'); } catch (e) {}
        })
        .catch(function () {
          btn.disabled = false;
          statusEl.textContent = 'Could not reach the local listener (it usually comes back by itself within a few minutes).';
        });
    });
  });
})();
"""

PRACTICE_SCRIPT = _SCRIPT.replace("__PORT__", str(LISTENER_PORT))
