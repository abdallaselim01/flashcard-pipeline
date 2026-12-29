"""
Core pipeline logic, shared by the CLI (cli.py) and the local trigger
listener (listener.py). Keeping this separate means both entry points stay
thin and can't drift out of sync.

Every run also writes a detailed, timestamped, per-run log file under
logs/<course_id>/ -- separate from listener.log (which stays as the
lightweight live-progress view). This exists specifically to diagnose
per-course reliability issues after the fact (e.g. "sometimes this course
doesn't respond, sometimes it's very slow, especially if Anki was already
open") -- each stage's start/end time and duration is recorded, and any
exception's full traceback is captured, not just its message, so a
retrospective look at a bad run shows exactly which stage it was in and
for how long before it failed or returned.

process_lesson() does fetch -> extract -> push. replay_lesson() skips
fetch entirely and reuses content already saved by archive.py for a
previously-fetched lesson -- see replay_lesson's docstring for why this
exists. Both funnel into the shared _extract_and_push() so the
extract/push logic (and its error handling) lives in exactly one place.
"""
from __future__ import annotations

import shutil
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import archive
from .courses import DEFAULT_COURSE_ID, get_course, CourseProfile
from .transcript import extract_video_id, fetch_transcript, fetch_audio
from . import lesson_audio, recall
from .coverage import apply_coverage
from .extractor import COMPLETENESS_ROUNDS, extract_items, verify_items, verify_vocab_completeness
from .meaning_repair import order_by_transcript
from . import dashboard
from .gateway import QuotaExhausted
from .models import get_chain, has_open_key
from .proofread import proofread_items
from .extraction_snapshot import save_snapshot
from .grounding import align_terms_with_story
from .anki import push_new_items, push_story_card, plan_rule_updates, commit_rule_updates, sync, ensure_anki_running, AnkiConnectError
from . import review
from .arabic_check import check_arabic
from .note_merge import commit_note_additions, plan_note_additions
from .formatting_check import check_formatting
from .tagsync import sync_lesson_tags
from . import audit
from . import incomplete as incomplete_store
from . import stays
from .runlock import serialized

LOGS_DIR = Path(__file__).resolve().parent.parent.parent / "logs"
AUDIO_ARCHIVE_DIR = archive.AUDIO_ARCHIVE_DIR


@dataclass
class PipelineResult:
    ok: bool
    message: str
    added: int = 0
    incomplete: bool = False   # the run finished, but taught words are still without a card (incomplete.py schedules a retry)
    missing_words: list = field(default_factory=list)


class _RunLogger:
    """Wraps the caller's `log` callback: every line is both passed through
    to it (unchanged behavior -- still reaches listener.log / the CLI
    console) AND appended, timestamped, to a dedicated per-run log file.
    Also tracks stage durations and captures full tracebacks on error,
    neither of which the lightweight console log needs cluttered with."""

    def __init__(self, course_id: str, url: str, outer_log):
        self._outer_log = outer_log
        self._t0 = time.monotonic()
        self._stage_t0 = self._t0

        run_dir = LOGS_DIR / course_id
        run_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.path = run_dir / f"{stamp}.log"

        self._fh = open(self.path, "a", encoding="utf-8")
        self._write_raw(f"=== run started {datetime.now().isoformat()} ===")
        self._write_raw(f"course={course_id} url={url}")
        audit.init(run_dir / f"{stamp}_audit", course=course_id, url=url, text_log=str(self.path))
        self._write_raw(f"audit trail: {run_dir / (stamp + '_audit')}")

    def _write_raw(self, line: str) -> None:
        self._fh.write(line + "\n")
        self._fh.flush()

    def __call__(self, line: str) -> None:
        self._outer_log(line)
        elapsed = time.monotonic() - self._t0
        self._write_raw(f"[+{elapsed:6.1f}s] {line}")

    def stage_done(self, stage_name: str) -> None:
        """Call after a major stage (fetch/extract/push/sync) completes --
        records how long that specific stage took, not just total elapsed."""
        now = time.monotonic()
        self._write_raw(f"    (stage '{stage_name}' took {now - self._stage_t0:.1f}s)")
        dashboard.stage(stage_name)
        audit.event("stage_done", stage=stage_name, seconds=round(now - self._stage_t0, 1))
        self._stage_t0 = now

    def exception(self, context: str, exc: Exception) -> None:
        self._write_raw(f"--- exception during {context} ---")
        self._write_raw(traceback.format_exc())
        audit.event("exception", context=context, error=repr(exc), traceback=traceback.format_exc())

    def close(self, outcome: str) -> None:
        total = time.monotonic() - self._t0
        self._write_raw(f"=== run finished: {outcome} (total {total:.1f}s) ===\n")
        audit.event("run_finished", outcome=outcome, total_seconds=round(total, 1))
        self._fh.close()


# Retry of the FETCH step (transcript / audio download and transcription): the services behind it refuse
# instantly and often (503), and are not to be hammered (YouTube answers that with a 429), so the whole step is
# retried after growing waits. Model calls of the extraction stages do NOT come through here: gateway.call_chain owns
# every retry decision for them (what a 429 / 503 / bad answer means, when a quota reopens).
_OUTER_RETRY_DELAYS_SECONDS = [180, 360, 720]  # 3, 6, 12 min -- ~21 min total before giving up


def _is_daily_quota_exhausted(e: Exception) -> bool:
    """The free tier's per-day request cap (per model, per project). It resets at midnight Pacific time,
    so waiting a few minutes and trying again only burns the person's time.
    Recognised by TYPE first (gateway.QuotaExhausted: every model is closed on every key), then by the server's own words (the
    per-day quota id of a raw 429, or the gateway's QUOTA_EXHAUSTED text carried inside another error's message) -- one definition,
    so a stage that wraps the error in its own message is still told apart from an outage."""
    if isinstance(e, QuotaExhausted):
        return True
    text = str(e)
    return "GenerateRequestsPerDay" in text or "QUOTA_EXHAUSTED" in text


def _with_outer_retry(fn, description: str, rlog):
    """Generic outer-retry wrapper: runs fn() once, and on failure waits and retries the
    WHOLE thing (not a single sub-step) using _OUTER_RETRY_DELAYS_SECONDS, so a transient
    multi-minute outage in an external dependency (Gemini, YouTube) self-heals without the
    person needing to notice a failure toast and re-trigger the lesson by hand. Used for both
    the transcript/audio fetch step and the extraction step -- see their call sites for the
    specific reasoning about why retrying each of those is safe/cheap."""
    last_exc: Exception | None = None
    skip_wait = False  # a key switch retries at once: the other key's quota is a different matter from an outage
    for attempt, delay in enumerate([0] + _OUTER_RETRY_DELAYS_SECONDS, start=1):
        if delay and not skip_wait:
            rlog(f"  \u26a0 {description} -- waiting {delay // 60}m before retrying "
                 f"(retry {attempt - 1}/{len(_OUTER_RETRY_DELAYS_SECONDS)}) ...")
            time.sleep(delay)
        skip_wait = False
        try:
            return fn()
        except Exception as e:
            last_exc = e
            if _is_daily_quota_exhausted(e):
                if has_open_key() and attempt <= len(_OUTER_RETRY_DELAYS_SECONDS):
                    rlog("  \u26a0 The daily quota of the key in use is closed -- retrying with the fallback key.")
                    skip_wait = True
                    continue
                rlog("  \u2717 The daily Gemini quota is used up on every key (the server reports when it reopens, "
                     "see the 429 retryDelay): waiting would not help, stopping here.")
                raise
            if attempt <= len(_OUTER_RETRY_DELAYS_SECONDS):
                rlog(f"  {description}: attempt {attempt} failed: {e}")
    raise last_exc


def _log_model_used(outcome, course, rlog) -> None:
    """Names the model that really produced the extraction (a stored answer counts as the model that gave it) and says so when it is
    not the primary one: a weaker model drops more words, so the completeness checks below matter more."""
    rlog(f"  Model used: {outcome.model_used}")
    # The CONFIGURED first model, not the first one still open: get_chain() drops a model whose daily quota is closed, so
    # asking it for the primary would name the fallback itself and this warning would vanish exactly when it matters.
    primary = get_chain(course.gemini_models, skip_cooling=False)[0]
    if outcome.model_used != primary:
        rlog(f"  ⚠ Extraction came from the FALLBACK model {outcome.model_used}, not the primary {primary}: "
             "a weaker model drops more words, so the completeness checks below matter more.")


def _abort_before_anki(rlog, stage: str, e: Exception) -> PipelineResult:
    """A model stage could not finish (gateway.QuotaExhausted, or an answer that stayed unusable): the run stops
    BEFORE anything is written to Anki. Running the lesson again resumes -- every answer already received is cached."""
    rlog(f"\u2717 {stage} could not finish: {e}")
    rlog("  Nothing was sent to Anki. Run the lesson again when the cause is gone: every model answer already "
         "received is cached, so it resumes at the stage that stopped.")
    rlog.exception(stage, e)
    rlog.close(f"failed ({stage})")
    return PipelineResult(ok=False, message=f"{stage} failed: {e}")


def _extract_and_push(
    course: CourseProfile,
    title: str,
    transcript_text: str | None,
    audio_path: str | None,
    rlog: _RunLogger,
    video_id: str | None = None,
    snapshot_only: bool = False,
) -> PipelineResult:
    """Shared second half of the pipeline: send the already-obtained lesson
    content (transcript text OR an audio file path -- either freshly
    fetched by process_lesson, or reloaded from the archive by
    replay_lesson) to Gemini, then push the results to Anki. Neither
    caller needs to duplicate this logic or its error handling.

    snapshot_only=True stops right after the extraction snapshot is saved: nothing is pushed to Anki (refresh_stale_snapshots)."""
    try:
        rlog(f"\u2192 Extracting with Gemini ({course.id}) ...")
        audit.save("lesson_input", {"title": title, "video_id": video_id, "course": course.id, "input_mode": course.input_mode,
                                    "sectioned": bool(getattr(course, "sectioned", False)), "deck": course.deck_name,
                                    "transcript_chars": len(transcript_text or ""),
                                    "transcript_lines": len([x for x in (transcript_text or "").split("\n") if x.strip()])})
        audit.save("transcript_full", transcript_text or "")
        # Set by the completion pass / the recall check below: True while taught words may still lack a card because no model
        # answered. A lesson that ends this way is marked in incomplete.py and replayed later by the listener.
        completion_failed, gap_words = False, []
        # PHASE 1 -- compute: every model call, in memory. Fail-closed: if one cannot finish (the daily quota is
        # closed on every key, or a model keeps answering unusably) the run stops HERE with Anki untouched -- no
        # half-processed cards to delete. gateway.call_chain already waited out what could be waited out and caches
        # every answer it received, so running the same lesson again resumes at the stage that stopped and spends
        # nothing on the stages that succeeded.
        try:
            if getattr(course, "sectioned", False):
                from .single_extract import extract_single
                outcome = extract_single(course, title, transcript_text, rlog)
                rlog.stage_done("extract")
                _log_model_used(outcome, course, rlog)
                rlog(f"  Items extracted: {len(outcome.items)}")
                if transcript_text:
                    # a taught word the single call skipped gets its card BEFORE the push (completion.py): fail-open, only adds
                    try:
                        from .completion import complete_outcome
                        completion_report = complete_outcome(course, outcome, transcript_text, rlog)
                        if completion_report.error:
                            completion_failed, gap_words = True, list(completion_report.missing)
                    except Exception as e:  # noqa: BLE001 - an optional pass never stops the run
                        completion_failed = True
                        rlog(f"  ⚠ Completion pass errored, continuing without it: {e}")
                    rlog(f"  Items after completion: {len(outcome.items)}")
                # The one independent reading of the cards' Arabic: the extraction call writes it, this stage corrects the
                # words speech recognition got wrong and the verb forms (arabic_check.py). Fail-closed like every model stage.
                check_arabic(course, outcome, transcript_text, rlog)
                rlog.stage_done("arabic_check")
                outcome.skipped_unverified = []  # nothing is dropped: checks only tag cards review-flag
            else:
                outcome = extract_items(
                    course,
                    lesson_title=title,
                    transcript_text=transcript_text,
                    audio_path=audio_path,
                    log=rlog,
                )
                rlog.stage_done("extract")
                _log_model_used(outcome, course, rlog)
                rlog(f"  Items extracted: {len(outcome.items)}")

                # Second-pass completeness check on the vocabulary section -- see verify_vocab_completeness()'s
                # docstring for why it exists (the main call bundles several exhaustive-enumeration subtasks into one
                # generation, a real source of missed words on long transcripts).
                if transcript_text and course.text_input:
                    for round_no in range(1, COMPLETENESS_ROUNDS + 1):
                        already_terms = [it.term for it in outcome.items if it.category == "vocabulary"]
                        known = {it.term.strip().lower() for it in outcome.items}  # every kind: a differences item found in round 1 is known in round 2
                        extra_items = [it for it in verify_vocab_completeness(course, title, transcript_text, already_terms, log=rlog)
                                       if it.term.strip().lower() not in known]
                        if not extra_items:
                            rlog("  Completeness check: nothing missing." if round_no == 1
                                 else f"  Completeness check round {round_no}: nothing more.")
                            break
                        rlog(f"  Completeness check round {round_no} found {len(extra_items)} additional vocabulary item(s): "
                             f"{[it.term for it in extra_items]}")
                        outcome.items.extend(extra_items)
                rlog.stage_done("verify_vocab_completeness")
                if transcript_text and course.candidate_rules:
                    outcome.items = apply_coverage(course, title, transcript_text, outcome.items, rlog)
                rlog.stage_done("coverage")

                if outcome.items:
                    proofread_items(outcome.items, course.proofread_terms, rlog)
                    rlog.stage_done("proofread")

                # The ONE verification stage, on the final text (after completeness + proofreading): see verify_items().
                # It also selects each meaning from the teacher's statements (a model call).
                outcome.skipped_unverified = verify_items(course, outcome.items, transcript_text, rlog, strict=True)
                if transcript_text:
                    order_by_transcript(outcome.items, transcript_text)  # in the order the lesson teaches them
        except Exception as e:
            return _abort_before_anki(rlog, "Extraction and verification", e)
        skipped_unverified = outcome.skipped_unverified
        if skipped_unverified:
            rlog(f"  \u26a0 {len(skipped_unverified)} term(s) not turned into cards (no checkable "
                 f"Arabic meaning from the instructor): {skipped_unverified}")
        if not getattr(course, "sectioned", False):  # the sectioned extraction grounds and selects nothing: no status to report
            rlog.stage_done("verify_items")
            # what will REALLY be tagged: the status after the last change (gloss selection), the one anki.py reads
            _unverified = [it.term for it in outcome.items if getattr(it, "meaning_status", "") in ("unverified", "reworded")]
            rlog(f"  Meaning status after selection: {len(outcome.items) - len(_unverified)} verified, "
                 f"{len(_unverified)} will be tagged 'meaning-unverified'" + (f": {_unverified}" if _unverified else "."))

        if outcome.items and outcome.story_text:
            try:
                for old, new in align_terms_with_story(outcome.items, outcome.story_text):
                    rlog(f"  Term respelled to match the story: {old!r} -> {new!r}")
            except Exception as e:  # cosmetic -- never block card creation
                rlog(f"    \u26a0 Story spelling alignment errored, continuing: {e}")

        if video_id:
            try:
                save_snapshot(course.id, video_id, title, outcome.items)
            except Exception as e:  # a record only -- never block card creation
                rlog(f"    \u26a0 Could not save the extraction snapshot: {e}")

        if snapshot_only:
            rlog("  Snapshot saved -- nothing is pushed (snapshot-only run).")
            rlog.close("ok (snapshot only)")
            return PipelineResult(ok=True, message=f"'{title}': extraction snapshot refreshed.")

        if not outcome.items and not (course.extract_story and outcome.story_text) and not (course.extract_rules and outcome.rules):
            rlog("  Nothing to add — done.")
            rlog.close("ok (nothing to add)")
            return PipelineResult(ok=True, message=f"'{title}': nothing new to add.")

        lesson_tag_list: list[str] = []
        if course.track_lessons and video_id:
            try:
                lesson_tag_list = archive.lesson_tags(course.id, video_id)
                rlog(f"  Lesson tags: {lesson_tag_list}")
            except Exception as e:  # tagging must never block card creation
                rlog(f"    \u26a0 Could not compute lesson tags: {e}")

        # The rule cards need the model too (match + merge against the cards Anki already holds): planned HERE, read-only,
        # so that the only thing left after this point is writing.
        rule_ops: list[dict] = []
        if course.extract_rules and outcome.rules:
            try:
                ensure_anki_running(log=rlog)
                rule_ops = plan_rule_updates(f"{course.deck_name}::Rules", outcome.rules, extra_tags=lesson_tag_list, log=rlog)
                rlog.stage_done("plan_rule_updates")
            except Exception as e:
                return _abort_before_anki(rlog, "Rule merge", e)

        # A word this lesson teaches again may bring a note its old card lacks: planned HERE like the rule cards (read-only; one
        # model call only when a known word brings a note) and written after the new cards (note_merge.py).
        vocab_deck = f"{course.deck_name}::Vocabulary"  # its own subdeck: see the comment at push_new_items below
        try:
            ensure_anki_running(log=rlog)
            note_ops = plan_note_additions(course, vocab_deck, outcome.items, lesson_tag_list, rlog)
            rlog.stage_done("plan_note_additions")
        except Exception as e:
            return _abort_before_anki(rlog, "Note merge", e)

        audit.save("pre_push_state", {"lesson_tags": lesson_tag_list, "story_text_chars": len(outcome.story_text or ""),
                                      "rule_ops": rule_ops, "note_ops": note_ops, "items": outcome.items})
        rlog(f"→ Pushing to Anki deck '{course.deck_name}' ...")
        try:
            ensure_anki_running(log=rlog)
            rlog.stage_done("ensure_anki_running")

            if course.extract_story and outcome.story_text:
                # Separate subdeck, not the vocab deck itself: the story
                # isn't meant to be graded/scheduled via Anki's normal
                # Again/Hard/Good/Easy review flow -- it's a reference the
                # user reads (via Anki's Browse screen) for context before
                # studying that lesson's vocab. Keeping it in its own
                # subdeck also means it never competes for review-queue
                # position against a backlog of older unreviewed vocab
                # cards the way a shared deck would.
                story_deck = f"{course.deck_name}::Stories"
                try:
                    push_story_card(
                        story_deck,
                        course.note_type,
                        title,
                        outcome.story_text,
                        tts_voice=course.tts_voice,
                        tag_prefix=course.id,
                        extra_tags=lesson_tag_list,
                        log=rlog,
                        story_title=getattr(outcome, "story_title", ""),
                    )
                except Exception as e:
                    # Non-fatal on purpose: a story card is a nice-to-have
                    # reference, not the pipeline's core deliverable. Letting
                    # it fail here used to abort the ENTIRE run -- including
                    # the vocabulary cards below and the AnkiWeb sync at the
                    # very end -- over what's ultimately a browsing extra.
                    rlog(f"    ⚠ Could not save story card: {e}")
                    rlog.exception("push_story_card", e)
                rlog.stage_done("push_story_card")

            if course.extract_rules and outcome.rules:
                # Own subdeck, same reasoning as Stories: a cumulative
                # reference to browse/read, not something graded via the
                # normal SRS review flow.
                rules_deck = f"{course.deck_name}::Rules"
                try:
                    rules_created, rules_updated = commit_rule_updates(
                        rules_deck,
                        course.note_type,
                        rule_ops,
                        extra_tags=lesson_tag_list,
                        log=rlog,
                    )
                    rlog(f"  Rules: {rules_created} created, {rules_updated} updated.")
                except Exception as e:
                    # Same reasoning as the story card above -- a rules-merge
                    # hiccup (e.g. a stale note id right after a cold Anki
                    # launch, see anki.py's ensure_anki_running/
                    # plan_rule_updates) shouldn't block this lesson's
                    # vocabulary cards or the sync step that follows.
                    rlog(f"    ⚠ Could not push rule updates: {e}")
                    rlog.exception("commit_rule_updates", e)
                rlog.stage_done("commit_rule_updates")

            # Own subdeck too, same reasoning as Stories/Rules: keeping
            # vocabulary cards in a dedicated subdeck (rather than directly
            # in the root deck) means a review session limited to this
            # subdeck contains only vocab/differences cards -- not Stories
            # or Rules cards mixed in, which aren't meant to be graded via
            # the normal SRS review flow in the first place.
            added, skipped = push_new_items(
                vocab_deck,
                outcome.items,
                tag_prefix=course.id,
                note_type=course.note_type,
                tts_voice=course.tts_voice,
                extra_tags=lesson_tag_list,
                log=rlog,
            )
            rlog.stage_done("push_new_items")
            try:
                commit_note_additions(note_ops, log=rlog)
            except Exception as e:  # the new cards are saved: running the lesson again adds the note (the verdict is cached)
                rlog(f"    \u26a0 Could not add the new notes to existing cards: {e}")
                rlog.exception("commit_note_additions", e)
            rlog.stage_done("commit_note_additions")
        except AnkiConnectError as e:
            rlog(f"✗ AnkiConnect error: {e}")
            rlog.exception("Anki push", e)
            rlog.close("failed (anki)")
            return PipelineResult(ok=False, message=f"AnkiConnect error: {e}")

        rlog(f"✓ Added {added} new cards, skipped {skipped} duplicates.")
        audit.event("push_new_items_result", added=added, skipped=skipped, items_given=len(outcome.items))

        if course.track_lessons:
            sync_lesson_tags(course, log=rlog)  # before the sync below, so the new numbering reaches the phone too
        rlog("→ Syncing with AnkiWeb ...")
        _synced = sync()
        audit.event("anki_sync", ok=bool(_synced))
        if _synced:
            rlog("✓ Sync started and Anki is responding again — new cards will appear on your phone next time AnkiDroid/AnkiMobile syncs.")
        else:
            rlog("⚠ Sync did not complete. Cards are saved locally — sync manually when ready.")
        rlog.stage_done("sync")

        if transcript_text and course.input_mode == "audio_transcript":
            # Smoke detector, never a gate, and it runs AFTER the cards are saved and synced: a model names the
            # words the teacher taught that no FINAL item accounts for (see recall.py), so a poor extraction is
            # visible. Because nothing waits for it, it can retry a busy server without holding the cards up.
            if getattr(outcome, "recall_done", False):
                rlog("  Recall check: already done before the push (completion pass) -- not repeated.")
            else:
                try:
                    recall_report = recall.check_recall(transcript_text, outcome.items, course=course, log=rlog)
                    rlog(recall_report.summary())
                    # the review that could not run before the push has now run, or still cannot: either way this is the verdict
                    gap_words = [t for t, _r in (getattr(recall_report, "missed", None) or [])]
                    completion_failed = bool(getattr(recall_report, "error", None)) or bool(gap_words)
                except Exception as e:
                    completion_failed = True
                    rlog(f"    ⚠ Recall check errored, continuing without it: {e}")

        if course.track_lessons and video_id:
            review.maybe_generate_cycle_review(course, video_id, log=rlog)

        format_note = ""
        if course.track_lessons:
            # Read-only check of how the cards look (F1-F6): a formatting regression shows in this run's log and toast.
            try:
                format_results, _ = check_formatting(course.deck_name, course.note_type)
                for check_id, status, detail in format_results:
                    rlog(f"  Formatting {check_id} {status}: {detail}")
                failed = [check_id for check_id, status, _ in format_results if status == "FAIL"]
                format_note = f" Formatting FAILED {', '.join(failed)} (see the run log)." if failed else " Formatting: all checks pass."
            except Exception as e:  # noqa: BLE001 - a check never stops the run
                rlog(f"    \u26a0 Formatting check errored, continuing: {e}")
        # Only a course whose extraction has the completion pass (a sectioned audio-transcript course) can be put right by a replay.
        can_complete = bool(getattr(course, "sectioned", False) and transcript_text and course.input_mode == "audio_transcript")
        is_incomplete = bool(can_complete and completion_failed)
        incomplete_note = ""
        if video_id:
            try:
                if is_incomplete:
                    marker = incomplete_store.mark(course.id, video_id, title, gap_words)
                    shown = ", ".join(gap_words) if gap_words else "the check for missing words could not run"
                    if marker["state"] == incomplete_store.PENDING:
                        incomplete_note = f" INCOMPLETE ({shown}): the lesson is retried automatically."
                    else:
                        incomplete_note = f" INCOMPLETE ({shown}): automatic retries are used up -- run the lesson again later."
                    rlog(f"  ⚠ Lesson incomplete ({shown}); marker state: {marker['state']}")
                elif incomplete_store.clear(course.id, video_id):
                    rlog("  ✓ The lesson is complete now; its incomplete-marker was removed.")
            except Exception as e:  # noqa: BLE001 - bookkeeping never stops the run
                rlog(f"    ⚠ Could not update the incomplete-marker: {e}")
        rlog.close(f"ok (added {added}, skipped {skipped})" + (" -- INCOMPLETE" if is_incomplete else ""))
        return PipelineResult(
            ok=True,
            message=f"'{title}': added {added}, skipped {skipped}."
            + (f" {len(skipped_unverified)} unverifiable term(s) left out." if skipped_unverified else "")
            + incomplete_note
            + format_note,
            added=added,
            incomplete=is_incomplete,
            missing_words=list(gap_words) if is_incomplete else [],
        )
    except Exception as e:
        # Catch-all: anything unexpected that slipped past the specific
        # try/excepts above still gets a full traceback in the log file
        # instead of silently killing the background thread.
        rlog(f"✗ Unexpected error: {e}")
        rlog.exception("unexpected", e)
        rlog.close("failed (unexpected)")
        return PipelineResult(ok=False, message=f"Unexpected error: {e}")


def process_lesson(url: str, course_id: str = DEFAULT_COURSE_ID, log=print) -> PipelineResult:
    """One lesson run, kept in the status queue (stays.py) until it finishes complete, whoever started it."""
    try:
        get_course(course_id)
        key = (course_id, extract_video_id(url))
    except ValueError:
        key = None
    if key:
        stays.enter(*key, url)
    sent_before = dashboard.SENT
    try:
        result = _process_lesson(url, course_id, log)
    except Exception as e:
        if key:
            stays.failed(*key, f"{type(e).__name__}: {e}", sent=dashboard.SENT > sent_before)
        raise
    if key and not result.ok:
        stays.failed(*key, result.message, sent=dashboard.SENT > sent_before)
    elif key and not result.incomplete:
        stays.leave(*key)
    return result


@serialized("lesson")
def _process_lesson(url: str, course_id: str = DEFAULT_COURSE_ID, log=print) -> PipelineResult:
    """Runs the full pipeline for one lesson URL against the given course
    profile. `log` is called with each progress line -- defaults to print
    (CLI), but the listener passes a function that also writes to its own
    console so a background request is still observable."""
    rlog = _RunLogger(course_id, url, log)

    try:
        course: CourseProfile = get_course(course_id)
    except ValueError as e:
        rlog(f"✗ {e}")
        rlog.close("failed (unknown course)")
        return PipelineResult(ok=False, message=str(e))

    title = url
    transcript_text = None
    audio_result = None
    video_id = None
    upload_ts = None

    def _do_fetch():
        nonlocal title, transcript_text, video_id, audio_result, upload_ts
        if course.input_mode == "captions":
            rlog(f"→ Fetching transcript for {url} ...")
            transcript = fetch_transcript(url, lang_priority=course.caption_langs, log=rlog)
            title = transcript.title
            transcript_text = transcript.raw_text
            video_id = transcript.video_id
            upload_ts = getattr(transcript, "upload_ts", None)
            rlog(f"  Lesson: {title}")
            rlog(f"  Transcript length: {len(transcript_text)} chars")
            archive.save_lesson(course.id, video_id, url, title, "captions", transcript_text=transcript_text, upload_ts=upload_ts)
        elif course.input_mode == "audio_transcript":
            # The text the whole pipeline works from is made from the lesson AUDIO (see
            # audio_transcript.py for why, and for the quality gate that decides whether a
            # transcript is accepted at all). lesson_audio keeps the audio and the accepted
            # transcript on disk and reuses them, so a retry -- this outer one, a re-clicked
            # bookmarklet or `replay` -- never repeats the download or the transcription.
            # No fallback to captions: when no model of the strong chain gives an acceptable
            # transcript this raises, and the outer retry / failure toast take over -- a weaker
            # source is never silently substituted.
            source = lesson_audio.ensure_transcript(course, url, log=rlog)
            title = source.title
            video_id = source.video_id
            upload_ts = source.upload_ts
            transcript_text = source.transcript_text
        else:  # "audio"
            rlog(f"→ Downloading audio for {url} ...")
            audio_result = fetch_audio(url, log=rlog)
            title = audio_result.title
            video_id = audio_result.video_id
            upload_ts = getattr(audio_result, "upload_ts", None)
            rlog(f"  Lesson: {title}")
            # Archive the audio file itself before it's cleaned up at the end
            # of this function -- this is the only "raw content" available
            # to keep for an audio-mode course (there's no separate text
            # transcript step for these).
            archived_path = lesson_audio.find_archived_audio(video_id, course.id)
            if archived_path is None:  # a video's audio is kept ONCE, whichever course it came through
                archive_dir = AUDIO_ARCHIVE_DIR / course.id
                archive_dir.mkdir(parents=True, exist_ok=True)
                archived_path = archive_dir / f"{video_id}.mp3"
                shutil.copy(audio_result.audio_path, archived_path)
            archive.save_lesson(course.id, video_id, url, title, "audio", audio_archive_path=str(archived_path), upload_ts=upload_ts)

    try:
        # fetch_transcript/fetch_audio already retry a rate-limited (429) request a few
        # times over a few minutes (see transcript.py); THIS outer retry is for when that
        # whole cycle still fails -- YouTube rate-limits are often IP-wide and can outlast
        # a few minutes, so waiting longer (per _OUTER_RETRY_DELAYS_SECONDS) before trying
        # the whole fetch again gives it a real chance to clear, same self-healing goal as
        # the extraction retry below.
        _with_outer_retry(_do_fetch, "Fetch kept failing", rlog)
        rlog.stage_done("fetch")
    except Exception as e:
        rlog(f"✗ Fetch failed (all retries exhausted): {e}")
        rlog.exception("fetch", e)
        rlog.close("failed (fetch)")
        return PipelineResult(ok=False, message=f"Fetch failed after retries: {e}")

    try:
        return _extract_and_push(
            course,
            title,
            transcript_text,
            str(audio_result.audio_path) if audio_result else None,
            rlog,
            video_id=video_id,
        )
    finally:
        if audio_result:
            audio_result.cleanup()


@serialized("lesson replay")
def replay_lesson(video_id: str, course_id: str = DEFAULT_COURSE_ID, log=print, retranscribe: bool = False,
                  snapshot_only: bool = False) -> PipelineResult:
    """Re-runs extraction+push for a lesson using content already saved in
    the local archive (see archive.py) -- skips the fetch stage entirely.

    Why this exists: if a previous run's FETCH stage succeeded but a LATER
    stage (Gemini extraction, Anki push) failed, the only recovery before
    this was re-clicking the bookmarklet -- which re-downloads the whole
    lesson from YouTube from scratch. That's slow, and repeated fast
    downloads of the same video can get rate-limited by YouTube. This
    instead reuses the already-fetched transcript text (captions-mode
    courses) or the already-archived audio file (audio-mode courses), so
    recovering from a failure downstream of fetch costs only the
    extraction+push time, not the fetch time again.

    `video_id` is YouTube's video id (the same one archive.py stores and
    the same one visible in the per-run log line for the original attempt),
    not the full URL. Usage: python -m flashcards.cli replay <video_id>
    [course_id] [--retranscribe]

    For audio-transcript courses the archived AUDIO and TRANSCRIPT are both reused (nothing is
    downloaded or re-transcribed); `retranscribe=True` makes a fresh transcript from the archived
    audio (still no download), e.g. to try a better model, and replaces the saved one.

    snapshot_only=True extracts and saves the extraction snapshot but pushes nothing to Anki."""
    rlog = _RunLogger(course_id, f"replay:{video_id}", log)

    try:
        course: CourseProfile = get_course(course_id)
    except ValueError as e:
        rlog(f"✗ {e}")
        rlog.close("failed (unknown course)")
        return PipelineResult(ok=False, message=str(e))

    record = archive.get_lesson(course_id, video_id)
    if record is None:
        msg = f"No archived lesson found for course='{course_id}' video_id='{video_id}'."
        rlog(f"✗ {msg}")
        rlog.close("failed (not archived)")
        return PipelineResult(ok=False, message=msg)

    rlog(f"→ Replaying archived lesson: {record.title}")

    audio_path = None
    if course.input_mode == "audio_transcript" and (
        retranscribe or not lesson_audio.is_current(record)
    ):
        # The saved text is not a usable audio transcript -- a lesson archived back when captions
        # were the source (its text is the garbled captions), or one whose transcription never
        # succeeded -- or a new one was asked for: make it from the archived audio (downloaded
        # only if that is missing too).
        try:
            lesson_audio.ensure_transcript(course, record.url, log=rlog, force=True)
        except Exception as e:
            rlog(f"✗ Transcription failed: {e}")
            rlog.exception("transcribe", e)
            rlog.close("failed (transcription)")
            return PipelineResult(ok=False, message=f"Transcription failed: {e}")
        record = archive.get_lesson(course_id, video_id)
        rlog.stage_done("transcribe")
    if course.input_mode == "audio":
        if not record.audio_archive_path or not Path(record.audio_archive_path).exists():
            msg = f"Archived audio file is missing on disk: {record.audio_archive_path}"
            rlog(f"✗ {msg}")
            rlog.close("failed (archived audio missing)")
            return PipelineResult(ok=False, message=msg)
        audio_path = record.audio_archive_path
        rlog(f"  Using archived audio: {audio_path}")
    else:
        if not record.transcript_text:
            msg = "Archived record has no transcript_text."
            rlog(f"✗ {msg}")
            rlog.close("failed (archived transcript missing)")
            return PipelineResult(ok=False, message=msg)
        rlog(f"  Using archived transcript ({len(record.transcript_text)} chars)")

    rlog.stage_done("load from archive")

    return _extract_and_push(course, record.title, record.transcript_text, audio_path, rlog, video_id=video_id,
                             snapshot_only=snapshot_only)


def refresh_stale_snapshots(course_id: str = DEFAULT_COURSE_ID, log=print) -> list[str]:
    """Re-extracts, WITHOUT pushing anything, every lesson whose extraction snapshot was made under other prompts or API settings
    than the ones in force now, so analysis that reads snapshots (scripts/compare_extraction.py, apply_card_actions.py) never works
    from an old one. A lesson whose model answers are all in the cache costs no call; a changed one costs about 8, so this stops
    at the first failure (usually the daily quota). Returns the video ids that are still stale."""
    from .extraction_snapshot import is_current, load_snapshot

    def still_stale() -> list[str]:
        return [l.video_id for l in archive.ordered_lessons(course_id)
                if (s := load_snapshot(course_id, l.video_id)) is not None and not is_current(s)]

    stale = still_stale()
    for n, vid in enumerate(stale, 1):
        log(f"[refresh] {vid} ({n}/{len(stale)}) ...")
        if not replay_lesson(vid, course_id, log=lambda *_: None, snapshot_only=True).ok:
            log(f"[refresh] stopped at {vid}: the rest stay stale. Run again later -- the lessons already done cost nothing.")
            break
    return still_stale()
