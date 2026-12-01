"""
Tests for extractor.py's transient-error retry logic (see extract_items'
docstring): a temporary Gemini glitch (503, timeout, etc.) on the current
model should be retried with backoff before falling through to the next
model, while a permanent error (quota exhausted, auth failure) should fall
through immediately with zero wasted retries.
"""
from __future__ import annotations

import pytest

from flashcards.extractor import _call_with_retry, _is_transient_error


@pytest.mark.parametrize(
    "message",
    [
        "503 UNAVAILABLE",
        "The model is overloaded. Please try again later.",
        "Deadline Exceeded",
        "Connection reset by peer",
        "Internal error encountered.",
    ],
)
def test_transient_errors_detected(message):
    assert _is_transient_error(RuntimeError(message)) is True


@pytest.mark.parametrize(
    "message",
    [
        "429 RESOURCE_EXHAUSTED quota=0",
        "404 model not found",
        "401 Unauthorized: invalid API key",
        "400 Bad Request: invalid argument",
    ],
)
def test_permanent_errors_not_treated_as_transient(message):
    assert _is_transient_error(RuntimeError(message)) is False


def test_retry_succeeds_after_transient_failures():
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("503 UNAVAILABLE")
        return "success"

    result = _call_with_retry(flaky, log=lambda *_: None, max_retries=3, base_delay=0.01)
    assert result == "success"
    assert calls["n"] == 3


def test_retry_gives_up_after_max_retries():
    calls = {"n": 0}

    def always_flaky():
        calls["n"] += 1
        raise RuntimeError("503 UNAVAILABLE")

    with pytest.raises(RuntimeError):
        _call_with_retry(always_flaky, log=lambda *_: None, max_retries=2, base_delay=0.01)
    # initial attempt + 2 retries = 3 total calls
    assert calls["n"] == 3


def test_permanent_error_raises_immediately_without_retry():
    calls = {"n": 0}

    def perm_fail():
        calls["n"] += 1
        raise RuntimeError("429 RESOURCE_EXHAUSTED quota=0")

    with pytest.raises(RuntimeError):
        _call_with_retry(perm_fail, log=lambda *_: None, max_retries=3, base_delay=0.01)
    assert calls["n"] == 1  # no retries wasted on a permanent error


def test_default_is_a_single_attempt_so_the_chain_moves_to_the_next_model():
    calls = []

    def overloaded():
        calls.append(1)
        raise RuntimeError("503 UNAVAILABLE. high demand")

    with pytest.raises(RuntimeError):
        _call_with_retry(overloaded, log=lambda *_: None)
    assert len(calls) == 1  # no back-off on the same model; extract_items' loop tries the next one
