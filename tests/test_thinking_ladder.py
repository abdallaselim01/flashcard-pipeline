"""The output-limit ladder: XHIGH, XHIGH, then HIGH until the answer is complete."""
from types import SimpleNamespace

from google.genai import types

from flashcards import gateway


def _response(reason, spent=0):
    return SimpleNamespace(candidates=[SimpleNamespace(finish_reason=reason)],
                           usage_metadata=SimpleNamespace(thoughts_token_count=spent, candidates_token_count=0))


def _run(answers, contents):
    levels = []

    def generate(*, model, contents, config):
        levels.append(config.thinking_config.thinking_level.name)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    config = types.GenerateContentConfig(system_instruction="s")
    return levels, lambda: gateway.generate_until_complete(generate, model="m", contents=contents, config=config)


def test_two_cut_off_answers_at_xhigh_then_high_until_complete():
    levels, call = _run([_response("MAX_TOKENS")] * 5 + [_response("STOP")], "ladder-a")
    assert call().candidates[0].finish_reason == "STOP"
    assert levels == ["XHIGH", "XHIGH", "HIGH", "HIGH", "HIGH", "HIGH"]


def test_another_failure_does_not_reset_the_count():
    answers = [_response("MAX_TOKENS"), _response("MAX_TOKENS"), RuntimeError("503"), _response("STOP")]
    levels, call = _run(answers, "ladder-b")
    try:
        call()
    except RuntimeError:
        call()
    assert levels == ["XHIGH", "XHIGH", "HIGH", "HIGH"]


def test_the_next_request_starts_at_xhigh_again():
    levels, call = _run([_response("MAX_TOKENS"), _response("STOP"), _response("STOP")], "ladder-c")
    call()
    call()
    assert levels == ["XHIGH", "XHIGH", "XHIGH"]


def test_an_empty_answer_counts_only_when_the_tokens_are_spent():
    assert gateway._hit_output_limit(_response("MALFORMED_RESPONSE", 65_000))
    assert not gateway._hit_output_limit(_response("MALFORMED_RESPONSE", 100))
