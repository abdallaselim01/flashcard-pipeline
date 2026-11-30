"""task_dispatch.py / tasks.last_boundary / tasks.overdue: a Scheduled Task that Windows skipped is started by the listener guard, once."""
from datetime import datetime, timedelta

from flashcards import task_dispatch
from flashcards.tasks import RUNNING, TASKS, last_boundary, overdue


def _task(name):
    return next(t for t in TASKS if t.name == name)


def test_a_daily_tasks_latest_time_is_today_once_it_has_passed_and_yesterday_before_that():
    reminder = _task("FlashcardCycleReviewReminder")          # 09:00
    assert last_boundary(reminder, datetime(2026, 11, 28, 10, 34)) == datetime(2026, 11, 28, 9, 0)
    assert last_boundary(reminder, datetime(2026, 11, 28, 8, 0)) == datetime(2026, 11, 27, 9, 0)


def test_a_weekly_tasks_latest_time_is_its_weekday_this_week_or_last():
    backup = _task("FlashcardScheduledBackup")                # Sunday 10:15
    assert last_boundary(backup, datetime(2026, 11, 28, 12, 0)) == datetime(2026, 11, 22, 10, 15)   # a Saturday
    assert last_boundary(backup, datetime(2026, 11, 29, 10, 0)) == datetime(2026, 11, 22, 10, 15)   # Sunday, not yet 10:15
    assert last_boundary(backup, datetime(2026, 11, 29, 10, 20)) == datetime(2026, 11, 29, 10, 15)


def test_the_guard_has_no_fixed_time():
    assert last_boundary(_task("FlashcardListenerGuard"), datetime(2026, 11, 28, 12, 0)) is None


def _infos(now, **last_runs):
    """Every task ran at its latest time, except where `last_runs` says otherwise (a datetime, or None = never)."""
    infos = {t.name: {"last_run": last_boundary(t, now) or now, "result": 0} for t in TASKS}
    for name, when in last_runs.items():
        infos[name] = {"last_run": when, "result": 0}
    return infos


def test_overdue_names_only_the_tasks_whose_latest_time_passed_without_a_run():
    now = datetime(2026, 11, 28, 10, 34)
    assert overdue(_infos(now), now) == []
    late = overdue(_infos(now, FlashcardCycleReviewReminder=datetime(2026, 11, 26, 9, 0)), now)
    assert [t.name for t in late] == ["FlashcardCycleReviewReminder"]


def test_a_running_a_never_run_and_an_unregistered_task_are_not_overdue():
    now = datetime(2026, 11, 28, 10, 34)
    infos = _infos(now, FlashcardCycleReviewReminder=datetime(2026, 11, 20, 9, 0), FlashcardProcessVoiceNotes=None)
    infos["FlashcardCycleReviewReminder"]["result"] = RUNNING
    del infos["FlashcardDeckHealthCheck"]
    assert overdue(infos, now) == []


class _Machine:
    """A fake scheduler: what each task last did, and what was started."""

    def __init__(self, infos):
        self.infos, self.reads, self.started = infos, 0, []

    def read(self):
        self.reads += 1
        return self.infos

    def start(self, name):
        self.started.append(name)


def test_27_november_the_pc_wakes_at_12_33_after_every_daily_task_was_skipped(tmp_path):
    state = tmp_path / "state.json"
    skipped = datetime(2026, 11, 26, 9, 0)
    machine = _Machine(_infos(datetime(2026, 11, 27, 12, 33), FlashcardCycleReviewReminder=skipped, FlashcardProcessVoiceNotes=skipped,
                              FlashcardDeckHealthCheck=skipped, FlashcardTaskWatch=skipped))
    tick = datetime(2026, 11, 27, 12, 33)
    results = []
    for _ in range(5):                                           # 12:33, 12:38, 12:43, 12:48, 12:53: the guard's passes
        results.append(task_dispatch.dispatch_overdue(tick, read=machine.read, start=machine.start, state_path=state))
        tick += timedelta(minutes=5)
    assert results[:3] == [[], [], []]                            # still settling: Windows's own catch-up gets the first chance
    assert sorted(results[3]) == ["FlashcardCycleReviewReminder", "FlashcardDeckHealthCheck", "FlashcardProcessVoiceNotes", "FlashcardTaskWatch"]
    assert results[4] == [] and len(machine.started) == 4         # once per missed time, never again


def test_windows_own_catch_up_during_the_settling_time_means_nothing_is_started(tmp_path):
    state = tmp_path / "state.json"
    machine = _Machine(_infos(datetime(2026, 11, 28, 10, 28), FlashcardDeckHealthCheck=datetime(2026, 11, 27, 10, 0)))
    task_dispatch.dispatch_overdue(datetime(2026, 11, 28, 10, 28), read=machine.read, start=machine.start, state_path=state)
    machine.infos["FlashcardDeckHealthCheck"]["last_run"] = datetime(2026, 11, 28, 10, 34)     # Windows ran it at 10:34
    for minutes in (5, 10, 15, 20):
        assert task_dispatch.dispatch_overdue(datetime(2026, 11, 28, 10, 28) + timedelta(minutes=minutes), read=machine.read,
                                              start=machine.start, state_path=state) == []
    assert machine.started == []


def test_a_task_that_ran_on_time_costs_no_further_query(tmp_path):
    state = tmp_path / "state.json"
    now = datetime(2026, 11, 28, 14, 0)
    machine = _Machine(_infos(now))
    for minutes in range(0, 60, 5):
        task_dispatch.dispatch_overdue(now + timedelta(minutes=minutes), read=machine.read, start=machine.start, state_path=state)
    assert machine.started == [] and machine.reads == 1           # one look settled every task; the later passes asked nothing


def test_a_long_silence_between_passes_means_the_pc_slept_and_the_settling_starts_again(tmp_path):
    state = tmp_path / "state.json"
    machine = _Machine(_infos(datetime(2026, 11, 28, 14, 0)))
    for minutes in range(0, 30, 5):
        task_dispatch.dispatch_overdue(datetime(2026, 11, 28, 14, 0) + timedelta(minutes=minutes), read=machine.read, start=machine.start, state_path=state)
    woke = datetime(2026, 11, 29, 13, 0)
    machine.infos = _infos(woke + timedelta(minutes=15), FlashcardTaskWatch=datetime(2026, 11, 28, 12, 0))   # a new day's 12:00 was missed in the sleep
    results = [task_dispatch.dispatch_overdue(woke + timedelta(minutes=m), read=machine.read, start=machine.start, state_path=state)
               for m in (0, 5, 10, 15)]                          # the guard's passes after the wake
    assert results == [[], [], [], ["FlashcardTaskWatch"]]       # settling first, then the one task the sleep made it miss


def test_a_time_that_is_only_minutes_old_is_left_to_the_scheduler(tmp_path):
    state = tmp_path / "state.json"
    base = datetime(2026, 11, 28, 11, 0)
    machine = _Machine(_infos(base))
    for minutes in range(0, 75, 5):                              # awake since 11:00; TaskWatch's 12:00 is due, passes run to 12:10
        now = base + timedelta(minutes=minutes)
        if now >= datetime(2026, 11, 28, 12, 0):
            machine.infos["FlashcardTaskWatch"]["last_run"] = datetime(2026, 11, 27, 12, 0)
        task_dispatch.dispatch_overdue(now, read=machine.read, start=machine.start, state_path=state)
        if now < datetime(2026, 11, 28, 12, 10):
            assert machine.started == []
    assert machine.started == ["FlashcardTaskWatch"]
