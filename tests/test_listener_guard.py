"""The listener guard's decisions: leave a healthy listener alone, give a restarting one a moment, start a supervisor only when none exists."""
from flashcards import listener_guard as g


class Machine:
    """A fake machine: the port answers from `answers_from` on (counted in answers() calls), a supervisor is or is not there."""

    def __init__(self, port_up=False, supervisor=False, up_after_start=True):
        self.port_up, self.supervisor, self.up_after_start = port_up, supervisor, up_after_start
        self.started = 0
        self.slept = []
        self.logs = []

    def answers(self):
        return self.port_up

    def supervised(self):
        return self.supervisor

    def start(self):
        self.started += 1
        if self.up_after_start:
            self.port_up = True

    def sleep(self, s):
        self.slept.append(s)

    def run(self):
        return g.ensure_listener(answers=self.answers, supervised=self.supervised, start=self.start, sleep=self.sleep, log=self.logs.append)


def test_a_healthy_listener_is_left_alone_and_nothing_is_printed():
    m = Machine(port_up=True)
    assert m.run() == g.HEALTHY
    assert m.started == 0 and m.slept == [] and m.logs == []      # silent: the guard's log must not grow every 5 minutes


def test_a_listener_that_was_only_restarting_is_not_treated_as_dead():
    m = Machine(port_up=False)
    m.sleep = lambda s: setattr(m, "port_up", True)               # it came back during the settle pause
    assert m.run() == g.HEALTHY and m.started == 0


def test_no_listener_and_no_supervisor_starts_exactly_one_supervisor():
    m = Machine(port_up=False, supervisor=False)
    assert m.run() == g.STARTED
    assert m.started == 1 and any("starting" in line for line in m.logs)


def test_a_supervisor_that_exists_is_never_duplicated_even_if_the_port_stays_dead():
    m = Machine(port_up=False, supervisor=True)
    assert m.run() == g.SUPERVISED_DOWN
    assert m.started == 0                                         # a crash loop is reported, a second supervisor would not fix it


def test_a_supervisor_that_never_brings_the_port_up_is_reported_as_failed():
    m = Machine(port_up=False, supervisor=False, up_after_start=False)
    assert m.run() == g.FAILED
    assert m.started == 1 and sum(m.slept) >= 45


def test_only_healthy_and_started_count_as_ok():
    assert g.OK_OUTCOMES == (g.HEALTHY, g.STARTED)
    assert g.SUPERVISED_DOWN not in g.OK_OUTCOMES and g.FAILED not in g.OK_OUTCOMES


def test_the_guard_asks_about_the_same_port_the_listener_serves():
    from flashcards import config, listener
    assert listener.PORT == config.LISTENER_PORT
    assert g.port_answers.__defaults__[1] == config.LISTENER_PORT


def test_the_supervisor_batch_file_is_path_independent_and_single_instance():
    from pathlib import Path
    bat = (Path(__file__).resolve().parent.parent / "run_listener_supervised.bat").read_text(encoding="utf-8")
    vbs = (Path(__file__).resolve().parent.parent / "start_listener_silent.vbs").read_text(encoding="utf-8")
    assert "%~dp0" in bat and "C:\\" not in bat and "C:\\" not in vbs        # no hard-coded project path
    assert "GetParentFolderName(WScript.ScriptFullName)" in vbs
    assert '9>"logs\\.supervisor.lock"' in bat                                # the lock that keeps it to one supervisor
