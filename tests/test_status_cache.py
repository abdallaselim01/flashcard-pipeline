import threading
import time

from flashcards import dashboard


def test_an_old_answer_is_shown_at_once_and_replaced_behind_the_page():
    dashboard._cache["t"] = (0, "old")
    gate = threading.Event()
    assert dashboard._cached("t", 30, lambda: (gate.wait(5), "new")[1]) == "old"
    gate.set()
    deadline = time.time() + 5
    while dashboard._cache["t"][1] != "new" and time.time() < deadline:
        time.sleep(0.01)
    assert dashboard._cached("t", 30, lambda: "other") == "new"
    del dashboard._cache["t"]
