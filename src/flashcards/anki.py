"""
Thin client for AnkiConnect (https://github.com/FooSoft/anki-connect), the
free local HTTP API for Anki desktop. If Anki isn't already running,
ensure_anki_running() launches it and waits for AnkiConnect to come up, so
you don't have to remember to open Anki before triggering the pipeline.
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import time
from pathlib import Path
import requests

from . import rule_sections
from .languages import DIR, NOTE_LABEL, RTL, SCRIPT, SCRIPT_RE
from .disposal import discard
from .extractor import VocabItem
from .termkey import plain_front, terms_match
from .tts import generate_audio

BACKUPS_ROOT = Path(__file__).resolve().parent.parent.parent / "backups"


class AnkiConnectError(RuntimeError):
    pass


def _add_options(deck_name: str) -> dict:
    """addNotes options: a note is a duplicate only when the SAME deck already holds one with the same first
    field. Anki's default scope is the whole note type, so a lesson replayed into the test deck collided with
    the production card of the same title (a rule named "Future Perfect Simple" failed the push in 3 of 4
    replays) and a production deck could collide with any other deck sharing the note type."""
    return {
        "allowDuplicate": False,
        "duplicateScope": "deck",
        "duplicateScopeOptions": {"deckName": deck_name, "checkChildren": False, "checkAllModels": False},
    }


def _invoke(action: str, **params):
    url = os.environ.get("ANKI_CONNECT_URL", "http://127.0.0.1:8765")
    payload = {"action": action, "version": 6, "params": params}
    try:
        resp = requests.post(url, json=payload, timeout=10)
        resp.raise_for_status()
    except requests.exceptions.ConnectionError as e:
        raise AnkiConnectError(
            "Could not reach AnkiConnect. Is Anki open with the AnkiConnect "
            "add-on installed and enabled?"
        ) from e
    data = resp.json()
    if data.get("error"):
        raise AnkiConnectError(data["error"])
    return data["result"]


def _is_anki_reachable() -> bool:
    try:
        _invoke("version")
        return True
    except AnkiConnectError:
        return False


def _minimize_window_for_pid(pid: int, log=print, attempts: int = 10) -> None:
    """Finds the top-level window belonging to `pid` and minimizes it via
    the Win32 API directly. Needed because Anki (a Qt app) restores its own
    saved window geometry/state on startup and ignores the STARTUPINFO
    show-window hint passed at process creation -- so we mimimize it after
    the fact instead, once its window actually exists. Retries briefly since
    the window may not exist yet the instant AnkiConnect responds. Silently
    gives up after `attempts` if the window is never found -- not worth
    failing the whole run over a cosmetic detail."""
    if os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    SW_MINIMIZE = 6

    found_hwnd = None

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _enum_proc(hwnd, _lparam):
        nonlocal found_hwnd
        window_pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(window_pid))
        if window_pid.value == pid and user32.IsWindowVisible(hwnd):
            found_hwnd = hwnd
            return False  # stop enumeration
        return True

    for _ in range(attempts):
        found_hwnd = None
        user32.EnumWindows(_enum_proc, 0)
        if found_hwnd:
            user32.ShowWindow(found_hwnd, SW_MINIMIZE)
            return
        time.sleep(0.5)

    log("    (couldn't find Anki's window to minimize -- not fatal)")


def close_anki(log=print, timeout: int = 40) -> bool:
    """Gracefully close Anki (same as clicking X, so it saves and auto-syncs) and wait
    until AnkiConnect stops responding. Only call this for an Anki instance the
    calling script launched itself. Never raises; returns True if Anki is gone."""
    try:
        subprocess.run(["taskkill", "/IM", "anki.exe"], capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not _is_anki_reachable():
                log("  Anki closed.")
                return True
            time.sleep(1)
        log("  ! Anki did not close within {}s -- left running.".format(timeout))
    except Exception as e:  # noqa: BLE001
        log("  ! Could not close Anki: {}".format(e))
    return False


_COLLECTION_BUSY = ("collection is not available", "lifecycle operation is active")


def _collection_busy(error: AnkiConnectError) -> bool:
    """Anki is up but its collection is closed (profile screen, launch) or taken by a sync/close in progress: the same call works later."""
    return any(message in str(error).lower() for message in _COLLECTION_BUSY)


def _wait_for_collection(timeout: int) -> bool:
    """True once a call that needs the collection works; False if it is still busy after `timeout` seconds. Any other error is raised."""
    deadline = time.time() + timeout
    while True:
        try:
            _invoke("deckNames")
            return True
        except AnkiConnectError as e:
            if not _collection_busy(e):
                raise
        if time.time() >= deadline:
            return False
        time.sleep(1)


def _ensure_profile_loaded(log=print, timeout: int = 30) -> None:
    """AnkiConnect answers `version` as soon as Anki is up, even while Anki sits on its profile screen with no collection open, and
    then every real call fails with "collection is not available". Opens the profile when none is open (if there is exactly one) and
    waits until a call that needs the collection works."""
    deadline = time.time() + timeout
    asked = False
    while True:
        try:
            _invoke("deckNames")
            return
        except AnkiConnectError as e:
            if not _collection_busy(e):
                raise
            if time.time() >= deadline:
                raise AnkiConnectError(
                    f"Anki is running but its collection is not open after {timeout}s. Open your profile in Anki and try again."
                ) from e
        if not asked:
            asked = True
            profiles = _invoke("getProfiles")
            if _invoke("getActiveProfile") is None:
                if len(profiles) != 1:
                    raise AnkiConnectError(
                        "Anki has no profile open and has {} ({}): open the one to use and try again.".format(
                            len(profiles), ", ".join(profiles) or "none"))
                log(f"  Anki has no profile open -- opening '{profiles[0]}'...")
                _invoke("loadProfile", name=profiles[0])
        time.sleep(1)


def ensure_anki_running(log=print, startup_timeout: int = 45) -> None:
    """Launches Anki if AnkiConnect isn't already reachable, then blocks
    until it is (or the timeout elapses), and makes sure a profile is open
    (_ensure_profile_loaded). Cheap if Anki is already open -- this is meant to be called at the start of every run,
    not just when you remember Anki might be closed."""
    if _is_anki_reachable():
        _ensure_profile_loaded(log)
        return

    exe_path = os.environ.get("ANKI_EXE_PATH") or os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Anki", "Anki.exe")
    if not os.path.exists(exe_path):
        raise AnkiConnectError(
            f"Anki isn't running and the configured ANKI_EXE_PATH ({exe_path}) "
            "doesn't exist. Open Anki manually, or set ANKI_EXE_PATH in .env "
            "to your actual Anki.exe location."
        )

    log("  Anki isn't open -- launching it now...")
    startupinfo = None
    if os.name == "nt":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 6  # SW_MINIMIZE -- Qt apps like Anki restore
        # their own saved window state on startup and ignore this hint, but it
        # doesn't hurt to still send it; the real fix is minimizing it after
        # the fact, below.
    proc = subprocess.Popen([exe_path], close_fds=True, startupinfo=startupinfo)

    deadline = time.time() + startup_timeout
    while time.time() < deadline:
        if _is_anki_reachable():
            log("  Anki is up.")
            _minimize_window_for_pid(proc.pid, log=log)
            # A fresh launch may still be finishing its own AnkiWeb
            # auto-sync (if enabled in Anki's preferences) even though
            # AnkiConnect is already responding to `version` -- querying
            # decks/notes during that window has been observed to return
            # note IDs that go stale moments later once the sync settles
            # (see plan_rule_updates's defensive handling for when this
            # still slips through anyway). A short pause here is far
            # cheaper than a crashed run.
            time.sleep(3)
            _ensure_profile_loaded(log)
            return
        time.sleep(1)

    raise AnkiConnectError(
        f"Launched Anki but AnkiConnect still wasn't reachable after "
        f"{startup_timeout}s. It may still be starting -- try again shortly, "
        "or check that the AnkiConnect add-on is installed."
    )


def ensure_deck(deck_name: str) -> None:
    _invoke("createDeck", deck=deck_name)


_NOTE_TYPE_CSS = """\
.card {
  font-family: -apple-system, "Segoe UI", Tahoma, Arial, sans-serif;
  font-size: 20px;
  line-height: 1.55;
  text-align: center;
  color: #eee;
  background-color: #2f2f31;
  padding: 20px 24px;
  max-width: 640px;
  margin: 0 auto;
}

/* Story cards: a comfortable reading layout, not the default centered
   short-answer look -- left-aligned, generous line-height and paragraph
   spacing so a whole story doesn't read as one dense wall of text. */
.story-content {
  text-align: left;
  line-height: 1.9;
  letter-spacing: 0.15px;
}
.story-content p {
  margin: 0 0 1.1em 0;
}
.story-content p:last-child {
  margin-bottom: 0;
}
.story-audio {
  text-align: center;
  margin-bottom: 16px;
}

/* Rule cards: each sub-topic is a self-contained block (background tint +
   accent border) with its own prominent heading, since these cards are
   cumulative -- a rule can grow to 5-6 sub-topic sections over months of
   lessons, so each one needs to be easy to spot while scrolling, not just
   separated by a thin divider line. */
.rule-section {
  text-align: right;
  margin: 0 0 1em 0;
  padding: 14px 16px;
  background: rgba(255, 255, 255, 0.045);
  border-radius: 10px;
  border-right: 3px solid #5aa9e6;
}
.rule-section-title {
  font-weight: 700;
  color: #7fc8f8;
  font-size: 1.15em;
  margin-bottom: 0.55em;
}
.rule-section p {
  margin: 0 0 0.8em 0;
  line-height: 1.8;
}
.rule-section p:last-child {
  margin-bottom: 0;
}
/* An English phrase inside an Arabic paragraph stays one unbroken block: a long sentence otherwise breaks mid-way and,
   on a narrow screen, its words land out of reading order. If it is longer than the line it wraps inside itself, left to right. */
.rule-section p span[dir=ltr],
.vocab-body p span[dir=ltr],
.vocab-compare-def p span[dir=ltr] {
  display: inline-block;
  max-width: 100%;
  text-align: left;
}
/* Example sentences are always pure English, unlike the Arabic explanation
   above them -- render them as a real left-to-right bulleted list (not
   right-aligned dash-prefixed lines) so they read naturally, with a small
   muted caption instead of an inline "Examples:" line indistinguishable
   from body text. */
.rule-examples-label {
  text-align: left;
  font-size: 0.75em;
  text-transform: uppercase;
  letter-spacing: 0.07em;
  color: #9aa0a6;
  margin: 0.9em 0 0.35em 0;
}
.rule-examples {
  text-align: left;
  direction: ltr;
  margin: 0;
  padding-left: 1.3em;
  line-height: 1.7;
}
.rule-examples li {
  margin-bottom: 0.35em;
}
.rule-examples li:last-child {
  margin-bottom: 0;
}

/* Example sentences that sit INSIDE a rule section or a differences card, exactly where the teacher
   gave them (between his points), as left-to-right boxes; a leading check/cross colours the edge. */
/* One example = one block (common region): its own box, its sentence and its audio player inside it,
   and a clear gap before the next block (proximity: space between groups > space inside a group). */
.rule-ex {
  text-align: left;
  margin: 0 0 14px 0;
  padding: 12px 14px;
  border: 1px solid rgba(255, 255, 255, 0.10);
  border-left: 3px solid #9aa0a6;
  background: rgba(255, 255, 255, 0.05);
  border-radius: 8px;
  line-height: 1.7;
}
.rule-ex.ok { border-left-color: #6fcf97; }
.rule-ex.bad { border-left-color: #eb5757; }
.vocab-body p {
  margin: 0 0 0.9em 0;
  padding: 9px 12px;
  line-height: 1.9;
  text-align: right;
  border-right: 3px solid rgba(111, 168, 255, 0.6);
  background: rgba(255, 255, 255, 0.04);
  border-radius: 6px;
}
.vocab-body .rule-ex {
  margin: 0 0 14px 0;
}
/* An English paragraph (his definition or explanation in English): its own left-to-right block, left aligned,
   with the accent on the left, so it never shares a line or an alignment with the Arabic. */
.vocab-body p.en {
  text-align: left;
  border-right: none;
  border-left: 3px solid rgba(111, 168, 255, 0.6);
}
.rule-section p.en {
  text-align: left;
}

/* Vocabulary cards: the meaning/example/note used to be told apart only
   by italics vs. small text, all centered -- no labels, and the English
   example ended up centered rather than reading naturally left-to-right.
   Reuses the same example/label visual language as rule cards above for
   consistency across the whole deck. */
.vocab-back {
  text-align: right;
}
.vocab-meaning {
  font-size: 1.15em;
  font-weight: 600;
  margin-bottom: 0.7em;
  text-align: center;
}
.vocab-label {
  text-align: left;
  direction: ltr;
  font-size: 0.72em;
  text-transform: uppercase;
  letter-spacing: 0.07em;
  color: #9aa0a6;
  margin: 0.8em 0 0.3em 0;
}
.vocab-label.rtl-label {
  text-align: right;
  direction: rtl;
  text-transform: none;
  letter-spacing: normal;
}
.vocab-example {
  text-align: left;
  direction: ltr;
  font-style: italic;
  color: #d8dee3;
  background: rgba(255, 255, 255, 0.05);
  border: 1px solid rgba(255, 255, 255, 0.10);
  border-left: 3px solid #5aa9e6;
  border-radius: 8px;
  padding: 12px 14px;
  margin: 0 0 14px 0;
}
.vocab-note {
  font-size: 0.85em;
  color: #b8bcc0;
  margin-top: 0.6em;
}
/* "term vs. term" comparison cards: each term gets its own row (English
   term on one side, its Arabic explanation on the other) instead of one
   long "term = definition | term = definition" line that wraps unevenly
   on a phone screen and buries the "|" separator mid-sentence. */
.vocab-compare-row {
  display: block;
  margin-bottom: 0.8em;
  padding-bottom: 0.8em;
  border-bottom: 1px solid #4a4a4d;
}
.vocab-compare-row:last-of-type {
  border-bottom: none;
  margin-bottom: 0.8em;
  padding-bottom: 0;
}
.vocab-compare-term {
  display: block;
  font-weight: 700;
  color: #7fc8f8;
  direction: ltr;
  text-align: right;
  white-space: normal;
  margin-bottom: 0.3em;
}
.vocab-compare-def {
  display: block;
  text-align: right;
}
"""

if not RTL:  # the stylesheet above is written for a right-to-left explanation language: mirror it
    _NOTE_TYPE_CSS += """
.rule-section { text-align: left; border-right: none; border-left: 3px solid #5aa9e6; }
.vocab-body p { text-align: left; border-right: none; border-left: 3px solid rgba(111, 168, 255, 0.6); }
.vocab-back, .vocab-compare-term, .vocab-compare-def, .vocab-label.rtl-label { text-align: left; direction: ltr; }
"""


def ensure_note_type(note_type: str) -> None:
    """Creates `note_type` (Front/Back fields, same shape as Basic) if it
    doesn't already exist. Deliberately does NOT use Anki's {{tts}} template
    tag: audio is already baked into the Front field as a real [sound:...]
    reference (see _store_audio), and adding {{tts locale:Front}} on top of
    that made devices with a working voice read the ENTIRE raw field text
    aloud -- including the literal "[sound:...]" markup as spoken words,
    on top of playing the embedded clip. One audio source, not two.

    Also unconditionally re-pushes _NOTE_TYPE_CSS to Anki every call, even
    when the note type already exists. Without this, _NOTE_TYPE_CSS is
    only the source of truth the FIRST time a note type is ever created --
    any later CSS change in this file needs a human to remember to run
    updateModelStyling by hand (which is exactly what this project's own
    migration scripts have had to do, repeatedly, this session). Since
    this is called at the start of every push_*, styling now self-syncs on
    every run instead of silently drifting from what's actually in code."""
    existing = _invoke("modelNames")
    if note_type not in existing:
        _invoke(
            "createModel",
            modelName=note_type,
            inOrderFields=["Front", "Back"],
            css=_NOTE_TYPE_CSS,
            cardTemplates=[
                {
                    "Name": "Card 1",
                    "Front": "{{Front}}",
                    "Back": "{{FrontSide}}\n\n<hr id=answer>\n\n{{Back}}",
                }
            ],
        )
    else:
        _invoke("updateModelStyling", model={"name": note_type, "css": _NOTE_TYPE_CSS})


def sync(timeout: int = 90) -> bool:
    """Triggers an AnkiWeb sync (same as clicking the sync button in Anki).
    Requires AnkiWeb credentials already configured in Anki desktop
    (Tools > Preferences > sign in) — this call does not authenticate,
    it just kicks off the sync Anki is already set up to do.
    Returns True/False rather than raising, since a sync failure (offline,
    not signed in, or a conflict dialog waiting on-screen) shouldn't be
    treated as a pipeline failure — the cards are already saved locally
    either way; the caller decides how to report it.
    Anki syncs in the background and keeps the collection busy while it does ("Collection lifecycle operation is active"), so this
    waits, up to `timeout` seconds, until Anki answers again: whatever the caller reads next would otherwise fail on the busy
    collection. True means the sync was started and Anki is responding again (or still busy after `timeout`)."""
    try:
        _invoke("sync")
    except AnkiConnectError:
        return False
    time.sleep(2)   # the sync takes the collection a moment after Anki accepts the call
    try:
        _wait_for_collection(timeout)
    except AnkiConnectError:
        return False
    return True


def _copy_collection_verified(col_path: str, profile_dest: str, attempts: int = 3) -> str | None:
    """Copies the live collection (collection.anki2 and, when it holds pending writes, its -wal file) into `profile_dest`, then makes the
    COPY self-contained and checks it: the copy is opened, its WAL is folded into the main file (wal_checkpoint TRUNCATE) and SQLite's
    quick_check runs on the result. Anki keeps its collection under an exclusive lock while it is open, so no second connection can read the
    live file (SQLite's own online backup API just waits for ever): a file copy is the only way, and the check is what turns "a copy" into
    "a backup you can trust". A copy that caught Anki mid-write fails the check and is simply taken again.
    Returns None when the final copy is healthy, else the problem."""
    import shutil
    import sqlite3
    import time

    target = os.path.join(profile_dest, "collection.anki2")
    err: str | None = "not attempted"
    for attempt in range(attempts):
        shutil.copy2(col_path, target)
        wal_path = col_path + "-wal"
        if os.path.exists(wal_path) and os.path.getsize(wal_path) > 0:
            shutil.copy2(wal_path, target + "-wal")
        con = None
        try:
            con = sqlite3.connect(target, timeout=10)
            con.create_collation("unicase", lambda a, b: (a.lower() > b.lower()) - (a.lower() < b.lower()))
            con.execute("pragma wal_checkpoint(TRUNCATE)").fetchall()
            res = con.execute("pragma quick_check").fetchone()
            err = None if res and res[0] == "ok" else f"quick_check said {res[0] if res else 'nothing'}"
        except Exception as e:  # noqa: BLE001 -- a bad copy is reported, never raised
            err = f"{type(e).__name__}: {e}"
        finally:
            try:
                if con is not None:
                    con.close()
            except Exception:  # noqa: BLE001
                pass
        if err is None:
            return None
        if attempt + 1 < attempts:
            time.sleep(1)
    return err


def verify_sqlite_file(path: str) -> str | None:
    """Opens a (copy of a) collection read-only and runs SQLite's quick_check. None = healthy, else the problem.
    Anki's own `unicase` collation is registered because the schema refers to it."""
    import sqlite3
    con = None
    try:
        con = sqlite3.connect("file:" + Path(path).resolve().as_posix() + "?mode=ro&immutable=1", uri=True)
        con.create_collation("unicase", lambda a, b: (a.lower() > b.lower()) - (a.lower() < b.lower()))
        res = con.execute("pragma quick_check").fetchone()
        return None if res and res[0] == "ok" else f"quick_check said {res[0] if res else 'nothing'}"
    except Exception as e:  # noqa: BLE001
        return f"{type(e).__name__}: {e}"
    finally:
        try:
            if con is not None:
                con.close()
        except Exception:  # noqa: BLE001
            pass


def backup_collection(reason: str = "manual", log=print) -> str | None:
    """Copies the live Anki collection (collection.anki2 + its -wal, folded into one file and checked with quick_check: see
    _copy_collection_verified) to a timestamped folder under
    backups/, before a script is about to bulk-edit existing notes directly
    via AnkiConnect (as opposed to just adding new ones, which is always
    safely undoable by just deleting the new notes). Migration/fix scripts
    like scripts/audit_cards.py should call this before making any
    writes, so a logic bug in the script has a one-command way back instead
    of requiring manual note-by-note repair.

    This is a file copy, not an AnkiConnect `exportPackage` call --
    exportPackage requires naming a single deck and produces a .apkg
    (scheduling-stripped) rather than the full collection, which is a worse
    fit for "undo my script's mistake" than just restoring the exact file
    Anki had on disk a moment ago. Returns the backup folder path, or None
    if no collection file could be found (never raises -- a failed backup
    attempt should be logged and should NOT block the caller's actual task,
    since refusing to run the caller's script over a missing backup could
    itself become the more disruptive failure mode)."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        log("    ⚠ Could not back up collection: %APPDATA% not set.")
        return None

    anki2_root = os.path.join(appdata, "Anki2")
    if not os.path.isdir(anki2_root):
        log(f"    ⚠ Could not back up collection: {anki2_root} not found.")
        return None

    import glob
    import shutil
    from datetime import datetime

    collection_paths = glob.glob(os.path.join(anki2_root, "*", "collection.anki2"))
    if not collection_paths:
        log("    ⚠ Could not back up collection: no collection.anki2 found under any profile.")
        return None

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest_dir = os.path.join(BACKUPS_ROOT, f"{stamp}_{reason}")
    os.makedirs(dest_dir, exist_ok=True)

    copied = []
    for col_path in collection_paths:
        profile_name = os.path.basename(os.path.dirname(col_path))
        profile_dest = os.path.join(dest_dir, profile_name)
        os.makedirs(profile_dest, exist_ok=True)
        try:
            target = os.path.join(profile_dest, "collection.anki2")
            err = _copy_collection_verified(col_path, profile_dest)
            if err is not None:
                log(f"    \u26a0 The backup of {profile_name} was copied but FAILED its integrity check: {err}")
            copied.append(target)
        except OSError as e:
            log(f"    \u26a0 Could not copy {col_path}: {e}")

    if not copied:
        return None

    try:
        log(f"    \u2713 Backed up Anki collection to {dest_dir}")
    except Exception:
        # The backup itself already succeeded at this point -- a print/log
        # failure (e.g. a non-UTF-8 console choking on the checkmark) must
        # not turn a successful backup into a reported failure, and must
        # not violate this function's never-raises contract either.
        pass
    return dest_dir


def get_existing_fronts(deck_name: str) -> set[str]:
    """Returns the set of Front-field values already in the deck (lowercased,
    stripped) for dedup."""
    note_ids = _invoke("findNotes", query=f'deck:"{deck_name}"')
    if not note_ids:
        return set()
    notes_info = _invoke("notesInfo", notes=note_ids)
    fronts = set()
    for note in notes_info:
        front = note.get("fields", {}).get("Front", {}).get("value", "")
        if front:
            # Front may have a trailing [sound:...] tag from a previous run --
            # strip it before comparing so dedup still matches on the term.
            plain = re.sub(r"\[sound:[^\]]+\]", "", front).strip()
            fronts.add(plain.strip().lower())
    return fronts


def _store_audio(
    term: str,
    voice: str,
    tag_prefix: str,
    seen_hashes: dict[str, str],
    log=print,
    max_retries: int = 2,
    speak_text: str | None = None,
) -> str:
    """Generates pronunciation audio and uploads it into Anki's media
    collection. Returns an Anki [sound:...] tag to embed, or empty string
    if TTS isn't configured for this course or generation/upload failed
    (non-fatal -- the card still gets added without audio).

    `speak_text`, if given, is what actually gets synthesized instead of
    `term` -- used for single-letter phonetics cards, where the isolated
    letter mispronounces while the lesson's own example word synthesizes
    correctly. See tts.py.

    `seen_hashes` (maps audio-content md5 -> the text that was actually
    spoken to produce it, shared across one push_new_items() call) guards
    against a separate, real bug found in production: calling edge-tts's
    synthesis back-to-back in a tight loop occasionally returns a
    byte-identical clip for a DIFFERENT spoken text than the one just
    requested. Root cause not fully pinned down (suspected edge-tts/
    websocket state reuse under Windows when calls happen too quickly
    back-to-back), but the collision is reliably detectable (identical hash
    for different spoken text) and reliably fixed by a short pause + retry.

    Tracked by the actual SPOKEN text (speak_text if given, else term), not
    by `term` -- a single-letter phonetics card and an unrelated vocabulary
    card can legitimately both speak the exact same word (e.g. letter "S"
    speaking its example word "Sun", while a separate "Sun" vocabulary
    card also exists) and SHOULD produce identical audio in that case; only
    two DIFFERENT intended spoken texts producing identical audio is a real
    collision worth retrying."""
    spoken = speak_text if speak_text else term
    for attempt in range(max_retries + 1):
        audio_path = generate_audio(term, voice, tag_prefix or "course", log=log, speak_text=speak_text)
        if audio_path is None:
            return ""

        content = audio_path.read_bytes()
        content_hash = hashlib.md5(content).hexdigest()
        collided_with = seen_hashes.get(content_hash)

        if collided_with is not None and collided_with != spoken:
            discard(audio_path)
            if attempt < max_retries:
                log(f"    ⚠ TTS collision: '{spoken}' produced the same audio as '{collided_with}', retrying ({attempt + 1}/{max_retries}) ...")
                time.sleep(0.75)
                continue
            log(f"    ⚠ TTS collision for '{spoken}' persisted after {max_retries} retries -- adding card without audio rather than risking wrong pronunciation.")
            return ""

        seen_hashes[content_hash] = spoken
        try:
            stored_name = _invoke(
                "storeMediaFile", filename=audio_path.name, path=str(audio_path)
            )
            return f"[sound:{stored_name}]"
        except AnkiConnectError as e:
            log(f"    ⚠ Could not store audio for '{term}': {e}")
            return ""
        finally:
            discard(audio_path)

    return ""  # unreachable, satisfies type checkers


# Mixed Arabic/Latin-script text renders badly in Anki (both desktop and
# mobile) because the browser's bidi algorithm doesn't cleanly isolate
# embedded LTR words inside an RTL sentence -- words and their surrounding
# parentheses end up mirrored/reordered. Fix: explicitly isolate every
# Latin-script word/number run in its own dir="ltr" span, and wrap the whole
# field in an RTL container. Includes accented Latin letters (äöüÄÖÜß) so
# such words don't get split mid-word the way a plain [A-Za-z] class would.
# A Latin-script PHRASE is ONE left-to-right unit. The old rule isolated each Latin WORD in its own
# span, so in a formula such as "(had + been + v-ing)" the "+" signs and the parentheses sat BETWEEN
# separate isolates, in the Arabic (right-to-left) context -- the browser laid the words out in reverse
# ("v-ing + been + had"). The run below therefore swallows everything that belongs to an English phrase:
# words, spaces, operators (+ = / & -> < >), "word, word", "e.g. word", and "verb(s)"; and a bracket pair
# that tightly encloses the phrase goes inside the isolate too, so the whole "(had + been + v-ing)" is
# laid out left-to-right and only its position in the Arabic sentence is decided by the Arabic.
_W = r"(?:[A-Za-z](?:\.[A-Za-z])+\.?|[A-Za-z0-9äöüÄÖÜß][A-Za-z0-9äöüÄÖÜß'\u2019\-]*)(?:\([A-Za-z]{1,6}\))?"
_SEP = r"(?:[ \t]*[+=/&\u2192\u2190<>|~*][ \t]*|[ \t]+|[.,;:][ \t]+)"
_LATIN_RUN = re.compile(_W + r"(?:" + _SEP + _W + r")*")
_BRACKETS = {"(": ")", "[": "]", "\u201c": "\u201d", '"': '"'}
_ENTITY = re.compile(r"(&#?\w+;)")
_HTML_TAG = re.compile(r"(</?[a-zA-Z][^<>]*>)")


def _isolate_plain(text: str) -> str:
    """Wraps every Latin phrase of a plain text (no tags) in <span dir="ltr">."""
    if not RTL:
        return text  # a left-to-right card needs no isolation
    out: list[str] = []
    for piece in _ENTITY.split(text):
        if _ENTITY.fullmatch(piece):
            out.append(piece)
            continue
        pos = 0
        for m in _LATIN_RUN.finditer(piece):
            s, e = m.start(), m.end()
            if s - 1 >= pos and e < len(piece) and piece[s - 1] in _BRACKETS and piece[e] == _BRACKETS[piece[s - 1]]:
                s, e = s - 1, e + 1  # a tight "( ... )" around the phrase belongs to the phrase
            out.append(piece[pos:s])
            out.append(f'<span dir="ltr">{piece[s:e]}</span>')
            pos = e
        out.append(piece[pos:])
    return "".join(out)


def _isolate_ltr_runs(text: str) -> str:
    """Latin phrases -> <span dir="ltr">. Accepts plain text or HTML: tags are left alone, text that is
    already inside an LTR span or an element with dir="ltr" is not wrapped a second time, so the function
    is idempotent."""
    if "<" not in text:
        return _isolate_plain(text)
    out: list[str] = []
    stack: list[bool] = []  # one entry per open element: True when it is an LTR zone
    for part in _HTML_TAG.split(text):
        if _HTML_TAG.fullmatch(part):
            out.append(part)
            name = re.match(r"</?([a-zA-Z0-9]+)", part).group(1).lower()
            if name in ("br", "img", "hr", "input", "source"):
                continue
            if part.startswith("</"):
                if stack:
                    stack.pop()
            elif not part.endswith("/>"):
                stack.append(bool(re.search(r'dir=["\']ltr["\']', part)))
        else:
            out.append(part if any(stack) else _isolate_plain(part))
    return "".join(out)


# Complement to _isolate_ltr_runs: the .rule-examples list is set
# direction:ltr container-wide since example lines are normally pure
# English, but a handful of legitimate examples pair an English sentence
# with a short Arabic contrast note in parentheses (e.g. "I have broken my
# leg. (\u062e\u0628\u0631 \u0639\u0627\u062c\u0644)"). Without isolating that Arabic run explicitly, it's at
# the mercy of the surrounding LTR direction for bidi ordering, risking
# mirrored punctuation around it. Only applied within rule-example items,
# not the RTL-wrapped explanation paragraphs, which don't need it.
_RUN_LETTERS = SCRIPT or r"\u0600-\u06FF"
_ARABIC_RUN = re.compile(rf"[{_RUN_LETTERS}][{_RUN_LETTERS}0-9\s.,\u060C\u061B\u061F!\-]*[{_RUN_LETTERS}]|[{_RUN_LETTERS}]")


def _isolate_rtl_runs(text: str) -> str:
    if not RTL:
        return text
    return _ARABIC_RUN.sub(lambda m: f'<span dir="rtl">{m.group(0)}</span>', text)


def _rtl_wrap(html: str) -> str:
    # No text-align here: the default Basic template already centers .card
    # content, and this shouldn't override that -- only dir="rtl" (word/line
    # order) and unicode-bidi:isolate (stop English words from leaking
    # direction into the Arabic around them) are needed.
    return f'<div dir="{DIR}" style="unicode-bidi:isolate;">{html}</div>'


# Splits a lesson's reconstructed story (extractor.py returns it as one
# continuous piece of prose with no paragraph breaks) into readable
# paragraphs -- rendering it as a single unbroken block is what made story
# cards read as a dense wall of text. If the text already has blank-line
# paragraph breaks, those are respected as-is instead of re-splitting.
_SENTENCE_SPLIT_RE = re.compile(r'(?<=[.!?])\s+(?=[A-Z0-9"\'])')
_SENTENCES_PER_PARAGRAPH = 3


def _paragraphize_story(text: str) -> list[str]:
    text = text.strip()
    if not text:
        return []
    if "\n\n" in text:
        return [p.strip() for p in text.split("\n\n") if p.strip()]

    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(text) if s.strip()]
    paragraphs = []
    chunk: list[str] = []
    for sentence in sentences:
        chunk.append(sentence)
        if len(chunk) >= _SENTENCES_PER_PARAGRAPH:
            paragraphs.append(" ".join(chunk))
            chunk = []
    if chunk:
        paragraphs.append(" ".join(chunk))
    return paragraphs


# Rule-card sections used to be produced as one free-text blob with a
# "-- label --" convention that Gemini had to remember to follow -- and
# sometimes didn't, especially for a card's very first section (see git
# history / rule_merge.py). Sections now come back from Gemini as a
# structured list (rule_merge.RuleSection) instead, so every section is
# GUARANTEED to have a title by schema validation, not by prompt wording --
# there's no text convention left to accidentally skip. Rendering is just
# iterating that list; no marker-detection regex needed at all.
_INLINE_EX = "\u00bb"  # a paragraph that starts with this is one of the teacher's example sentences


def _has_inline_examples(text: str) -> bool:
    from .rule_sections import is_example_paragraph
    return any(is_example_paragraph(p) for p in text.split("\n\n") if p.strip())


_SENT_SPLIT = re.compile(r"(?<=[.!?\u061f])\s+")
_LATIN_LETTER = re.compile(r"[A-Za-z]")


def _script_blocks(p: str) -> list[tuple[str, str]]:
    """One paragraph -> runs of whole sentences by script, for layout only. A sentence with no Arabic letter is
    English ("en": its own left-to-right block); a sentence with Arabic stays Arabic ("ar"), its English terms
    inline. The model often writes his English sentence and his Arabic comment in ONE paragraph; laid out as one
    right-to-left block the English sits on the right and the two scripts interleave unreadably."""
    if not SCRIPT:
        return [("ar", p.strip())] if p.strip() else []  # one script: nothing to separate
    blocks: list[tuple[str, str]] = []
    for s in _SENT_SPLIT.split(p.strip()):
        s = s.strip()
        if not s:
            continue
        if _ARABIC_RE.search(s):
            kind = "ar"
        elif _LATIN_LETTER.search(s):
            kind = "en"
        else:
            kind = blocks[-1][0] if blocks else "ar"
        if blocks and blocks[-1][0] == kind:
            blocks[-1] = (kind, blocks[-1][1] + " " + s)
        else:
            blocks.append((kind, s))
    return blocks


_BOLD_RE = re.compile(r"\*\*(.+?)\*\*", re.S)


def _bold(html_text: str) -> str:
    """`**label**` (the teacher's own name for a part of his explanation) -> <strong>label</strong>. Nothing else is touched."""
    return _BOLD_RE.sub(r"<strong>\1</strong>", html_text)


def _story_front_title(title: str) -> str:
    """A story card's front title: the lesson title minus the course name that every lesson repeats
    (the first ' : ' segment, when the title has three or more)."""
    parts = [p.strip() for p in re.split(r"\s+:\s+", (title or "").strip()) if p.strip()]
    return " : ".join(parts[1:]) if len(parts) >= 3 else (title or "").strip()


def _render_body(text: str, audio_tags: list[str] | None = None) -> str:
    """A rule section's or a differences card's body, in the order it was written (= the order the
    teacher presented it): his points as paragraphs, and each example sentence as its own left-to-right
    box exactly where he gave it. A leading check/cross mark colours the box. `audio_tags` are consumed
    one per example, in order (differences cards have audio on their examples)."""
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()] or ([text.strip()] if text.strip() else [])
    from .rule_sections import is_example_paragraph
    tags = list(audio_tags or [])
    out = []
    for p in paragraphs:
        if is_example_paragraph(p):
            body = p[len(_INLINE_EX):].strip() if p.startswith(_INLINE_EX) else p
            cls = " ok" if body.startswith("\u2713") else (" bad" if body.startswith("\u2717") else "")
            tag = tags.pop(0) if tags else ""
            audio = (" " + _to_manual_play_html(tag)) if tag else ""
            out.append(f'<div class="rule-ex{cls}" dir="ltr">{_isolate_rtl_runs(_isolate_ltr_runs(body))}{audio}</div>')
        else:
            for kind, part in _script_blocks(p):
                if kind == "en":
                    out.append(f'<p class="en" dir="ltr">{_bold(part)}</p>')
                else:
                    out.append(f"<p>{_bold(_isolate_ltr_runs(part))}</p>")
    return "".join(out)


def _render_explanation_paragraphs(explanation: str) -> str:
    return _render_body(explanation)


# Each rendered rule section carries data-vid="<video id>" (the lesson that contributed it)
# so the cycle-review page can show only the sections taught in a given cycle of a card
# that accumulates across many cycles. Sections rendered before this existed have no
# attribute; _parse_section_vids reports those as None. The parser itself lives in
# rule_sections.py (shared with the review page, the dedupe script and the health check).
def _parse_section_vids(back_html: str) -> list[str | None]:
    """Video id of each `.rule-section` in a rule card's Back HTML, in order
    (None for a section with no data-vid attribute)."""
    return [vid for vid, _ in rule_sections.split_sections(back_html)]


def _vid_from_tags(tags: list[str] | None) -> str | None:
    for t in tags or []:
        if t.startswith("vid_") and len(t) > 4:
            return t[4:]
    return None


_ARABIC_RE = SCRIPT_RE or re.compile(r"(?!)")  # letters of the explanation language


def _render_rule_title(title: str) -> str:
    """One rule-section title. Pure-English titles are a single LTR block aligned left --
    inheriting the card's RTL direction put them on the right edge and, once each Latin
    run was isolated separately, laid the phrases of a title with punctuation in the
    middle out in reverse order. Titles containing Arabic keep the RTL rendering. The
    alignment is an inline style so already-installed note types need no CSS update."""
    if _ARABIC_RE.search(title):
        return f'<div class="rule-section-title">{_isolate_ltr_runs(title)}</div>'
    import html as _html
    return f'<div class="rule-section-title" dir="ltr" style="text-align:left;">{_html.escape(title, quote=False)}</div>'


def _render_rule_sections(sections, vids: list[str | None] | None = None) -> str:  # sections: list[rule_merge.RuleSection]
    html_parts = []
    for idx, section in enumerate(sections):
        vid = vids[idx] if vids and idx < len(vids) else None
        vid_attr = f' data-vid="{vid}"' if vid else ""
        examples_html = ""
        if section.examples and not _has_inline_examples(section.explanation):
            examples_html = (
                '<div class="rule-examples-label">Examples</div>'
                '<ul class="rule-examples">'
                + "".join(
                    f"<li>{_isolate_rtl_runs(_isolate_ltr_runs(ex))}</li>" for ex in section.examples
                )
                + "</ul>"
            )
        html_parts.append(
            f'<div class="rule-section"{vid_attr}>'
            f"{_render_rule_title(section.title)}"
            f"{_render_explanation_paragraphs(section.explanation)}{examples_html}"
            "</div>"
        )
    return "".join(html_parts)


# "term vs. term" items are rendered from VocabItem.compare directly (a
# structured list -- see extractor.ComparePart), the same schema-driven
# philosophy rule_merge.py uses for rule-card sections: the model fills in
# a typed field, so there's no text convention ("term = def | term = def")
# for a rendering-side regex to re-parse and potentially fail to match.
# A previous version of this parsed `meaning` with a regex looking for
# " | "-separated "term = definition" parts; that convention was fragile
# in exactly the way rule cards used to be before rule_merge.py moved to a
# structured schema, so compare cards were moved to match.


def _to_manual_play_html(sound_tag: str) -> str:
    """Converts an Anki [sound:...] tag into a plain HTML5 <audio controls>
    element instead. Anki auto-plays every [sound:...] tag present on a
    card side per the deck's "automatically play audio" setting, with no
    way to exempt just one tag while still auto-playing another (e.g. the
    term's own pronunciation, which SHOULD autoplay) on the same side. A
    plain <audio controls> element isn't part of that mechanism at all --
    it only ever plays when tapped, regardless of the autoplay setting or
    what other [sound:...] audio is on the card. Used for example/story
    audio; the term's own pronunciation on Front stays a real [sound:...]
    tag so it keeps autoplaying as before."""
    m = re.match(r"\[sound:(.*?)\]", sound_tag)
    if not m:
        return sound_tag
    filename = m.group(1)
    return f'<audio controls src="{filename}" style="display:block;width:100%;max-width:100%;height:40px;margin:10px 0 0 0;"></audio>'


def _compare_def_html(part) -> str:
    """Right-hand cell of a differences row: the word's own Arabic equivalent (gloss) first,
    in bold, then the instructor's explanation of how it differs from the other word(s)."""
    gloss = (getattr(part, "gloss", "") or "").strip()
    definition = _isolate_ltr_runs(part.definition)
    if gloss:
        return f"<b>{_isolate_ltr_runs(gloss)}</b> \u2014 {definition}" if definition else f"<b>{_isolate_ltr_runs(gloss)}</b>"
    return definition


def _compare_blocks_html(item: VocabItem, audio_tags: list[str] | None = None) -> str:
    """A differences card's Back: one block per compared word (the word in bold blue, then the teacher's explanation of it,
    his example sentences in place with their audio), a block without a word for what he says about the comparison as a
    whole, and a rule between blocks. `audio_tags` are one per example sentence, in the order the examples appear."""
    from .rule_sections import is_example_paragraph
    tags = list(audio_tags or [])
    rows = []
    for part in item.compare:
        n = sum(1 for p in part.definition.split("\n\n") if p.strip() and is_example_paragraph(p))
        mine, tags = tags[:n], tags[n:]
        inner = _render_body(part.definition, mine)
        term = (part.term or "").strip()
        if term:
            rows.append('<div class="vocab-compare-row">'
                        f'<span class="vocab-compare-term">{_isolate_ltr_runs(term)}</span>'
                        f'<span class="vocab-compare-def">{inner}</span></div>')
        else:
            rows.append(f'<div class="vocab-compare-row"><span class="vocab-compare-def">{inner}</span></div>')
    return "".join(rows)


def _format_back(item: VocabItem, example_sound_tag: str = "", teacher_example_tags: list[str] | None = None) -> str:
    if getattr(item, "body", ""):
        # A differences card written by the single-call extraction: one block per compared word (see _compare_blocks_html).
        if item.compare:
            return _rtl_wrap(f'<div class="vocab-back">{_compare_blocks_html(item, teacher_example_tags)}</div>')
        return _rtl_wrap(f'<div class="vocab-back"><div class="vocab-body">{_render_body(item.body, teacher_example_tags)}</div></div>')
    if item.compare:
        meaning_html = "".join(
            '<div class="vocab-compare-row">'
            f'<span class="vocab-compare-term">{_isolate_ltr_runs(part.term)}</span>'
            f'<span class="vocab-compare-def">{_compare_def_html(part)}</span>'
            "</div>"
            for part in item.compare
        )
    else:
        meaning_html = f'<div class="vocab-meaning">{_isolate_ltr_runs(item.meaning)}</div>'

    parts = [meaning_html]
    # Examples: the story's own sentence first (when the term occurs in the story), then every
    # example the instructor gave for the term (idioms usually only have the latter).
    examples: list[tuple[str, str]] = []
    if item.example:
        examples.append((item.example, example_sound_tag))
    teacher_tags = teacher_example_tags or []
    for i, ex in enumerate(getattr(item, "teacher_examples", None) or []):
        examples.append((ex.sentence, teacher_tags[i] if i < len(teacher_tags) else ""))
    if examples:
        rows = "".join(
            f'<div class="vocab-example">{text}{(" " + _to_manual_play_html(tag)) if tag else ""}</div>'
            for text, tag in examples
        )
        parts.append(f'<div class="vocab-label">{"Examples" if len(examples) > 1 else "Example"}</div>{rows}')
    if item.notes:
        parts.append(
            f'<div class="vocab-label rtl-label">{NOTE_LABEL}</div>'
            f'<div class="vocab-note">{_isolate_ltr_runs(item.notes)}</div>'
        )
    return _rtl_wrap(f'<div class="vocab-back">{"".join(parts)}</div>')


def push_story_card(
    deck_name: str,
    note_type: str,
    lesson_title: str,
    story_text: str,
    tts_voice: str = "",
    tag_prefix: str = "",
    extra_tags: list[str] | None = None,
    log=print,
    story_title: str = "",
) -> bool:
    """Adds a single standalone card containing the lesson's full story
    text, so the learner can read it for context before studying the
    individual vocabulary cards from the same lesson. Must be called
    BEFORE push_new_items() for the same lesson: Anki assigns new-card
    review position by creation order (under the default "order added" new
    card sort), so adding this note first means it's reviewed first,
    ahead of that lesson's vocabulary cards -- this only holds if the
    deck's new-card order hasn't been changed from Anki's default.

    A single audio clip is generated for the WHOLE story (edge-tts handles
    long text fine -- see tts.py) and embedded as a play button above the
    text, so the learner can listen along while reading instead of only
    reading silently.
    Deduplicated by lesson title, same spirit as push_new_items's term
    dedup, so re-processing the same lesson doesn't create a second copy.
    Returns True if a card was added, False if it already existed or
    story_text was empty."""
    if not story_text.strip():
        return False

    ensure_deck(deck_name)
    ensure_note_type(note_type)

    # The front is a short title taken from the story's own content (story_title, written by the extraction);
    # the lesson's video title is only the fallback.
    title = (story_title or "").strip() or _story_front_title(lesson_title)
    front = f"\U0001F4D6 {title}".strip()
    # The same lesson is recognised by its video tag. A different lesson whose story gets the same title keeps its own
    # card (Anki refuses two notes with one front in a deck), so its title gets a number instead of the story being skipped.
    fronts = get_existing_fronts(deck_name)
    vid_tags = [t for t in (extra_tags or []) if t.startswith("vid_")]
    if vid_tags:
        if _invoke("findNotes", query=f'deck:"{deck_name}" tag:{vid_tags[0]}'):
            log(f"  Story card for '{lesson_title}' already exists -- skipping.")
            return False
        base, n = front, 2
        while front.lower() in fronts:
            front = f"{base} ({n})"
            n += 1
    elif front.lower() in fronts:
        log(f"  Story card for '{lesson_title}' already exists -- skipping.")
        return False

    # Lesson titles for this course are almost entirely Arabic, and the
    # filename sanitizer (see tts.py/generate_audio) strips everything
    # that isn't Latin/umlaut characters -- collapsing most titles down to
    # a near-empty or generic remainder (observed: 9 different stories all
    # sanitizing to the same "audio" leftover). Anki's storeMediaFile
    # silently OVERWRITES on a filename collision, so those 9 cards ended
    # up all pointing at whichever story was pushed LAST -- reported as
    # "the audio doesn't match the story at all". A hash of the actual
    # story text is unique per story regardless of script, and stable
    # across reruns of the same lesson (so a reprocess doesn't need to
    # regenerate audio it already has).
    story_slug = f"story_{hashlib.md5(story_text.encode('utf-8')).hexdigest()[:10]}"
    story_sound_tag = _store_audio(story_slug, tts_voice, tag_prefix, {}, log=log, speak_text=story_text)
    audio_html = f'<div class="story-audio">{_to_manual_play_html(story_sound_tag)}</div>' if story_sound_tag else ""

    paragraphs = _paragraphize_story(story_text)
    back_html = (
        '<div class="story-content" dir="ltr">'
        + audio_html
        + "".join(f"<p>{p}</p>" for p in paragraphs)
        + "</div>"
    )

    result = _invoke(
        "addNotes",
        notes=[
            {
                "deckName": deck_name,
                "modelName": note_type,
                "fields": {"Front": front, "Back": back_html},
                "tags": ["story", *(extra_tags or [])],
                "options": _add_options(deck_name),
            }
        ],
    )
    added = result[0] is not None
    from . import audit
    audit.save("anki_story_note_sent_and_id", {"anki_note_id": result[0], "front": front, "back": back_html, "tags": ["story", *(extra_tags or [])], "deck": deck_name})
    if added:
        log(f"  Added story card for '{lesson_title}'.")
    return added


def _rule_section_of(rule):
    """The extracted rule as a card section, field for field (no model in between)."""
    from .rule_merge import RuleSection
    explanation = (getattr(rule, "explanation", "") or "").strip()
    inline = rule_sections.inline_examples(explanation)
    return RuleSection(title=(getattr(rule, "sub_topic", "") or getattr(rule, "parent_rule", "") or "").strip(),
                       explanation=explanation, examples=list(inline or getattr(rule, "examples", None) or []))


def _append_rule_section(back_html: str, section, vid: str | None) -> str:
    """The card's Back with one more section after its last one; everything already on the card stays byte for byte."""
    new_html = _render_rule_sections([section], [vid])
    spans = rule_sections.split_section_spans(back_html)
    if spans:
        end = spans[-1][2]
        return back_html[:end] + new_html + back_html[end:]
    body = back_html.rstrip()
    if body.endswith("</div>"):          # a card with no recognisable section: add inside its wrapper
        i = body.rfind("</div>")
        return body[:i] + new_html + body[i:]
    return back_html + new_html


def plan_rule_updates(
    deck_name: str,
    rule_items,  # list[extractor.RuleItem]
    extra_tags: list[str] | None = None,
    log=print,
) -> list[dict]:
    """PHASE 1 of the rule cards: decides, without writing anything to Anki, what each lesson's grammar-rule
    contribution does to the cumulative card per parent rule -- create a new card the first time a rule is seen,
    or update the SAME card (via rule_merge.py's Gemini-driven matching + merge) every time a later lesson adds
    another part of it. Reads the existing rule cards from Anki and calls the model; returns the list of
    operations for commit_rule_updates() (PHASE 2). A card this batch creates gets a temporary negative id so a
    later rule of the same lesson can still merge into it."""
    from .rule_merge import merge_rule_update, ExistingRuleCard

    if not rule_items:
        return []

    current_vid = _vid_from_tags(extra_tags)

    note_ids = _invoke("findNotes", query=f'deck:"{deck_name}"')
    notes_info = _invoke("notesInfo", notes=note_ids) if note_ids else []

    # A flat, order-preserving list (not a dict keyed by title): matching
    # is now driven by the numeric index Gemini returns against THIS list
    # (see rule_merge.py's matched_card_index), not by re-deriving a
    # lookup key from the title text it echoes back -- a title-text-based
    # key broke whenever Gemini's returned title differed from the
    # original by even a formatting nuance (e.g. "seller vs vendor" vs
    # "vendor vs. seller"), silently creating a duplicate card instead of
    # updating the existing one.
    cards_list: list[ExistingRuleCard] = []
    # note_id -> the card's sections (lesson id, title, explanation, examples), parsed from the
    # stored HTML and kept current as cards are created/updated within this same batch. It is
    # what the merge model is shown (each section labelled with the lesson that taught it) AND
    # what the code-level guards below check -- the persisted source of truth stays the HTML in
    # Anki, re-read fresh on the next run.
    card_sections: dict[int, list[rule_sections.SectionRef]] = {}
    # note_id -> the card's current Back HTML. A section already on a card is never re-rendered or re-written by
    # anyone: a new section is appended to this HTML as it stands.
    card_back: dict[int, str] = {}
    for n in notes_info:
        fields = n.get("fields")
        if not fields:
            # A stale/invalid note id -- AnkiConnect returns a bare
            # {"noteId": ...} stub with no "fields" key for one, rather
            # than raising. Seen right after a cold Anki launch, where
            # findNotes can return ids that are still settling from Anki's
            # own startup AnkiWeb sync (see ensure_anki_running's settle
            # delay). Skip it rather than crashing the whole run over one
            # bad entry -- worst case this rule's merge treats it as new
            # and a human can merge duplicates later.
            log(f"    ⚠ Skipping stale note entry in '{deck_name}' (id={n.get('noteId')}, no fields returned).")
            continue
        title = fields["Front"]["value"].strip()
        refs = rule_sections.parse_sections(fields["Back"]["value"])
        card_sections[n["noteId"]] = refs
        card_back[n["noteId"]] = fields["Back"]["value"]
        cards_list.append(
            ExistingRuleCard(note_id=n["noteId"], title=title, plain_content=rule_sections.describe_for_merge(refs, current_vid))
        )

    def _same_lesson_examples() -> list[tuple[str, ...]]:
        """Example lists of every section THIS lesson has already put on any rule card."""
        if not current_vid:
            return []
        return [s.examples for refs in card_sections.values() for s in refs if s.vid == current_vid]

    # Guard 3: a lesson contributes to a given rule card in ONE run. The cards this lesson had already
    # contributed to BEFORE this run are closed to it: a re-run (a replay, a lesson re-processed from a
    # better transcript) must not append a second set of sections whose example sentences merely
    # happen to be worded differently from the first run's, which guards 1 and 2 cannot see. Cards the
    # lesson reaches for the first time in this run stay open, so several rule items of one lesson
    # still merge into the same card.
    preexisting = (
        {nid for nid, refs in card_sections.items() if any(s.vid == current_vid for s in refs)} if current_vid else set()
    )

    ops: list[dict] = []
    for rule in rule_items:
        # Guard 1, before spending a model call: this lesson already put these examples on a
        # card (the lesson is being re-processed, or an earlier item of this very batch
        # covered the same ground). Re-processing a lesson must be idempotent, like the vocab
        # and story cards already are -- the model is not trusted to notice.
        if current_vid and rule_sections.is_replay(list(getattr(rule, "examples", None) or []), _same_lesson_examples()):
            log(f"  Rule '{rule.parent_rule}' ({getattr(rule, 'sub_topic', '')}) is already recorded from this lesson -- skipping.")
            continue
        decision = merge_rule_update(cards_list, rule, log=log)   # a failure stops the run: nothing is written yet
        # The model decided WHERE this lesson's content goes and WHETHER it is new. The section's text is the extracted
        # rule itself, copied field for field by code; the sections already on a card are never re-written.
        new_section = _rule_section_of(rule)
        from .single_extract import unescape as _unescape
        title = _unescape(decision.rule_title or "").strip()

        matched = not decision.is_new_rule and 0 <= decision.matched_card_index < len(cards_list)
        if matched:
            existing = cards_list[decision.matched_card_index]
            title = existing.title   # a matched card keeps its title: carrying an existing value is the code's job, not the model's
            if existing.note_id in preexisting:
                log(f"  Rule card '{title}' already holds this lesson's section(s) from an earlier run -- left unchanged.")
                continue
            if not decision.add_section:
                log(f"  Rule card '{title}': nothing new from this lesson -- left unchanged.")
                continue
            # Guard 2, on what is about to be appended: same lesson + same examples as a section already on a card
            # (or appended a moment ago in this batch) is the same content.
            if current_vid and rule_sections.is_replay(new_section.examples, _same_lesson_examples()):
                log(f"    Skipped a section ('{new_section.title}') that repeats this lesson's examples already on '{title}'.")
                continue
            back_html = _append_rule_section(card_back[existing.note_id], new_section, current_vid)
        else:
            title = title or (rule.parent_rule or "").strip()
            back_html = _rtl_wrap(_render_rule_sections([new_section], [current_vid]))
        new_refs = rule_sections.refs_from_sections([new_section], [current_vid])

        if matched:
            if existing.note_id < 0:   # a card this very batch creates: fold the change into its pending operation
                op = next(o for o in ops if o["pseudo_id"] == existing.note_id)
                op["title"], op["back_html"] = title, back_html
            else:
                ops.append({"kind": "update", "note_id": existing.note_id, "title": title, "back_html": back_html})
            card_back[existing.note_id] = back_html
            card_sections[existing.note_id] = card_sections[existing.note_id] + new_refs
            cards_list[decision.matched_card_index] = ExistingRuleCard(
                note_id=existing.note_id, title=title,
                plain_content=rule_sections.describe_for_merge(card_sections[existing.note_id], current_vid),
            )
        else:
            pseudo_id = -(len(ops) + 1)
            ops.append({"kind": "create", "pseudo_id": pseudo_id, "title": title, "back_html": back_html})
            card_back[pseudo_id] = back_html
            card_sections[pseudo_id] = new_refs
            cards_list.append(
                ExistingRuleCard(note_id=pseudo_id, title=title,
                                 plain_content=rule_sections.describe_for_merge(card_sections[pseudo_id], current_vid))
            )

    return ops


def commit_rule_updates(
    deck_name: str,
    note_type: str,
    ops: list[dict],
    extra_tags: list[str] | None = None,
    log=print,
) -> tuple[int, int]:
    """PHASE 2 of the rule cards: writes the operations plan_rule_updates() decided. No model call, no decision.
    Returns (created_count, updated_count)."""
    if not ops:
        return 0, 0
    ensure_deck(deck_name)
    ensure_note_type(note_type)
    created = 0
    updated = 0
    from . import audit
    audit.save("anki_rule_ops_committed", ops)
    for op in ops:
        if op["kind"] == "update":
            _invoke("updateNoteFields", note={"id": op["note_id"], "fields": {"Back": op["back_html"]}})
            if extra_tags:
                _invoke("addTags", notes=[op["note_id"]], tags=" ".join(extra_tags))
            log(f"  Updated rule card '{op['title']}'.")
            updated += 1
        else:
            result = _invoke(
                "addNotes",
                notes=[
                    {
                        "deckName": deck_name,
                        "modelName": note_type,
                        "fields": {"Front": op["title"], "Back": op["back_html"]},
                        "tags": ["rule", *(extra_tags or [])],
                        "options": _add_options(deck_name),
                    }
                ],
            )
            if result[0] is not None:
                log(f"  Created rule card '{op['title']}'.")
                created += 1
            else:
                log(f"    \u26a0 Failed to create rule card '{op['title']}' (Anki returned no id).")
    return created, updated


def push_new_items(
    deck_name: str,
    items: list[VocabItem],
    tag_prefix: str = "",
    note_type: str = "Basic",
    tts_voice: str = "",
    extra_tags: list[str] | None = None,
    log=print,
) -> tuple[int, int]:
    """Adds items not already present in the deck (by Front field).
    Returns (added_count, skipped_duplicate_count)."""
    ensure_deck(deck_name)
    ensure_note_type(note_type)
    from . import audit
    existing = get_existing_fronts(deck_name)
    audit.event("push_start", deck=deck_name, items=len(items), existing_fronts=len(existing),
                extra_tags=list(extra_tags or []))
    # Cards already made from THIS lesson (vid_<id> tag). Re-extracting a lesson after one of
    # its cards was corrected ("cried with joy" -> "cry with joy") must not create a second
    # card for the same expression, so near-duplicates (inflection/spacing only) are matched
    # against these. Scoped to the same lesson on purpose: across lessons a similar-looking
    # word can be a genuinely different card (fry / fries).
    lesson_fronts: list[str] = []
    for tg in (extra_tags or []):
        if tg.startswith("vid_"):
            try:
                ids = _invoke("findNotes", query=f'tag:{tg}')
                lesson_fronts = [
                    plain_front(n.get("fields", {}).get("Front", {}).get("value", ""))
                    for n in (_invoke("notesInfo", notes=ids) if ids else [])
                ]
            except AnkiConnectError:
                lesson_fronts = []
            break

    to_add = []
    skipped = 0
    seen_this_batch: set[str] = set()
    seen_audio_hashes: dict[str, str] = {}
    for item in items:
        key = item.term.strip().lower()
        if key in existing or key in seen_this_batch:
            _why = "a card with this front already exists in the deck" if key in existing else "same term twice in this batch"
            log(f"    Skipping '{item.term}' -- {_why}.")
            audit.event("push_skipped", term=item.term, reason=_why)
            skipped += 1
            continue
        if item.category != "differences":
            twin = next((f for f in lesson_fronts if f and terms_match(item.term, f)), None)
            if twin is not None:
                log(f"    Skipping '{item.term}' -- same expression as existing card '{twin}' (inflection/spacing only).")
                audit.event("push_skipped", term=item.term, reason="twin of an existing card of this lesson", twin=twin)
                skipped += 1
                continue
        seen_this_batch.add(key)
        tags = [t for t in (tag_prefix, item.category.replace(" ", "_")) if t]
        tags.extend(extra_tags or [])
        if getattr(item, "meaning_status", "") in ("unverified", "reworded"):
            tags.append("meaning-unverified")
        if getattr(item, "review_flags", None):
            tags.append("review-flag")
            tags.extend("flag-" + re.sub(r"[^A-Za-z0-9_-]", "-", fl) for fl in item.review_flags)

        # Single-letter phonetics cards (e.g. term="C") don't reliably
        # synthesize correctly even via a constructed spoken-name word --
        # use the lesson's own real example word instead when one exists
        # (see tts.py's module docstring for the full investigation).
        speak_text = None
        is_single_letter = len(item.term.strip()) == 1 and item.term.strip().isalpha()
        if item.category == "phonetics" and is_single_letter and item.example:
            speak_text = item.example

        sound_tag = _store_audio(item.term, tts_voice, tag_prefix, seen_audio_hashes, log=log, speak_text=speak_text)
        front_field = f"{item.term} {sound_tag}".strip() if sound_tag else item.term

        # Same TTS pipeline, applied to the example sentence too -- lets the
        # learner hear the example spoken, not just read it. Uses the
        # example text itself as both the filename base and the spoken
        # text (no speak_text override needed, unlike the term's own
        # single-letter-phonetics special case above).
        example_sound_tag = ""
        if item.example:
            example_sound_tag = _store_audio(item.example, tts_voice, tag_prefix, seen_audio_hashes, log=log)
        teacher_example_tags = [
            _store_audio(ex.sentence, tts_voice, tag_prefix, seen_audio_hashes, log=log)
            for ex in (getattr(item, "teacher_examples", None) or [])
        ]

        audit.event("push_prepared", term=item.term, category=item.category, tags=tags, front_has_audio=bool(sound_tag),
                    example_audio=bool(example_sound_tag), teacher_example_audio=[bool(t) for t in teacher_example_tags], review_flags=list(getattr(item, "review_flags", []) or []))
        to_add.append(
            {
                "deckName": deck_name,
                "modelName": note_type,
                "fields": {"Front": front_field, "Back": _format_back(item, example_sound_tag, teacher_example_tags)},
                "tags": tags,
                "options": _add_options(deck_name),
            }
        )

    if not to_add:
        return 0, skipped

    results = _invoke("addNotes", notes=to_add)
    audit.save("anki_vocab_notes_sent_and_ids", [{"anki_note_id": r, "front": n["fields"]["Front"], "back": n["fields"]["Back"], "tags": n["tags"], "deck": n["deckName"]}
                                                 for n, r in zip(to_add, results)])
    added = sum(1 for r in results if r is not None)
    return added, skipped + (len(to_add) - added)
