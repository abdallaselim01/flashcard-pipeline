"""The run lock (flashcards.runlock): re-entrant inside a process, exclusive across processes, inherited by a holder's children,
and never stuck (it is an OS lock that dies with its process)."""
import os
import subprocess
import sys

from flashcards import runlock

CHILD = (
    "import sys, pathlib, flashcards.runlock as rl\n"
    "rl.LOCK_PATH = pathlib.Path(sys.argv[1])\n"
    "sys.exit(rl.run_locked_main('child', lambda: 0, timeout=float(sys.argv[2])))\n"
)


def _child(lock_path, timeout, inherit_env):
    env = dict(os.environ)
    if not inherit_env:
        env.pop(runlock.HELD_ENV, None)
    return subprocess.run([sys.executable, "-B", "-c", CHILD, str(lock_path), str(timeout)], capture_output=True, text=True, env=env)


def test_reentrant_in_one_process():
    with runlock.run_lock("outer", log=lambda *_: None):
        with runlock.run_lock("inner", log=lambda *_: None):
            assert "outer" in runlock.holder()
    assert runlock.holder() == ""


def test_another_process_waits_then_gives_up_with_tempfail():
    with runlock.run_lock("holder", log=lambda *_: None):
        r = _child(runlock.LOCK_PATH, 3, inherit_env=False)
    assert r.returncode == runlock.EX_TEMPFAIL
    assert "skipped" in r.stdout and "holder" in r.stdout


def test_a_child_of_the_holder_passes_straight_through():
    with runlock.run_lock("holder", log=lambda *_: None):
        assert os.environ[runlock.HELD_ENV] == str(os.getpid())
        r = _child(runlock.LOCK_PATH, 3, inherit_env=True)
    assert r.returncode == 0
    assert runlock.HELD_ENV not in os.environ


def test_released_lock_can_be_taken_by_another_process():
    with runlock.run_lock("holder", log=lambda *_: None):
        pass
    assert _child(runlock.LOCK_PATH, 3, inherit_env=False).returncode == 0


def test_disabled_lock_is_a_no_op():
    with runlock.run_lock("dry run", enabled=False):
        assert runlock.HELD_ENV not in os.environ
    assert not runlock.LOCK_PATH.exists()


def test_serialized_decorator_holds_the_lock_while_the_function_runs():
    seen = []

    @runlock.serialized("job")
    def job():
        seen.append(runlock.holder())

    job()
    assert "job" in seen[0] and runlock.holder() == ""
