import io

from flashcards.redact import RedactingStream, redact

KEY = "AIza" + "x" * 35
TOKEN = "bot123456789:" + "A" * 30


def test_secret_shapes_are_masked_and_other_text_is_left_alone():
    text = f"GET https://api.telegram.org/{TOKEN}/getMe failed with {KEY}; lesson 12 ok"
    out = redact(text)
    assert KEY not in out and "A" * 30 not in out
    assert out.endswith("lesson 12 ok")


def test_the_stream_wrapper_redacts_what_is_written():
    inner = io.StringIO()
    stream = RedactingStream(inner)
    stream.write(f"error {KEY}\n")
    stream.flush()
    assert KEY not in inner.getvalue() and "error" in inner.getvalue()
