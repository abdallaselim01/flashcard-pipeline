from flashcards import runlock


def test_busy_sees_a_holder_without_waiting():
    assert runlock.busy() == ""
    with runlock.run_lock("lesson"):
        assert runlock.busy().startswith("lesson")
    assert runlock.busy() == ""
