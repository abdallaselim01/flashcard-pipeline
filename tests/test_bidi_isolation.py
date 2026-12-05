"""English phrases inside Arabic text must be laid out as ONE left-to-right unit (formulas, sentences),
not word by word -- otherwise the Arabic right-to-left order reverses them ("had + been + v-ing")."""
import pytest

from flashcards.anki import _isolate_ltr_runs


def spans(html):
    import re
    return re.findall(r'<span dir="ltr">(.*?)</span>', html)


def test_formula_in_parentheses_is_one_isolate_including_the_parentheses():
    out = _isolate_ltr_runs("يُستخدم زمن الماضي التام المستمر (had + been + v-ing) للتعبير عن حدث")
    assert spans(out) == ["(had + been + v-ing)"]


@pytest.mark.parametrize("text,expected", [
    ("القاعدة: have/has + V3 مع الفاعل", ["have/has + V3"]),
    ("نقول subject + had + been + v-ing هنا", ["subject + had + been + v-ing"]),
    ("مثل verb(s) في آخر الجملة", ["verb(s)"]),
    ("نستخدم e.g. I have been working مع الزمن", ["e.g. I have been working"]),
    ("خبر عاجل: I have broken my leg. ثم قال", ["I have broken my leg"]),
    ("كلمتين: take it easy و bite the bullet", ["take it easy", "bite the bullet"]),
])
def test_english_phrases_stay_whole(text, expected):
    assert spans(_isolate_ltr_runs(text)) == expected


def test_arabic_around_a_formula_is_never_pulled_inside_the_isolate():
    out = _isolate_ltr_runs("الصيغة had + been ثم فعل")
    assert spans(out) == ["had + been"] and "ثم" not in "".join(spans(out))


def test_isolation_is_idempotent_and_html_safe():
    once = _isolate_ltr_runs("اكتب (had + been + v-ing) هنا")
    assert _isolate_ltr_runs(once) == once                       # no double wrapping
    html = '<p>جملة <b>bold word</b> و&amp;نص</p>'
    out = _isolate_ltr_runs(html)
    assert "<b><span dir=\"ltr\">bold word</span></b>" in out and "&amp;" in out and "amp</span>" not in out


def test_ltr_blocks_are_left_alone():
    html = '<div dir="ltr">Plain English title here</div>'
    assert _isolate_ltr_runs(html) == html
