"""The model chain is defined once (models.py) and never contains the weak models."""
from flashcards import extractor, models, proofread


def test_default_chain_is_helium_and_nothing_else(monkeypatch):
    monkeypatch.delenv("GEMINI_MODELS", raising=False)
    chain = ("gemini-4-helium",)      # 21 Dec 2026, the owner's decision: no Hydrogen and no flash fallback
    assert models.DEFAULT_CHAIN == chain
    assert models.get_chain() == list(chain)


def test_a_stale_env_cannot_bring_weak_models_back(monkeypatch):
    monkeypatch.setenv("GEMINI_MODELS", "gemini-3.8-flash,gemini-3-flash-preview,gemini-3.1-flash-lite,gemini-3.5-flash")
    assert models.get_chain() == ["gemini-3.8-flash", "gemini-3.6-flash"]    # 3.5 is retired -> its successor 3.6
    assert models.get_chain(("gemini-3.1-flash-lite",)) == list(models.DEFAULT_CHAIN)  # nothing strong left -> default


def test_every_module_uses_the_same_chain(monkeypatch):
    monkeypatch.delenv("GEMINI_MODELS", raising=False)
    from types import SimpleNamespace

    chain = models.get_chain()
    assert extractor._get_models(SimpleNamespace(gemini_models=())) == chain
    assert proofread._models() == chain


def test_a_retired_name_is_replaced_by_its_successor_and_never_listed_twice(monkeypatch):
    monkeypatch.delenv("GEMINI_MODELS", raising=False)
    assert models.get_chain(("gemini-3.7-flash", "gemini-3.6-flash")) == ["gemini-3.8-flash", "gemini-3.6-flash"]
    assert models.get_chain(("gemini-3.8-flash", "gemini-3.7-flash")) == ["gemini-3.8-flash"]     # 3.7 IS 3.8
    assert models.get_chain(("gemini-3.5-flash",)) == ["gemini-3.6-flash"]


def test_the_old_four_name_env_line_cleans_up_to_the_two_real_models(monkeypatch):
    monkeypatch.setenv("GEMINI_MODELS", "gemini-3.8-flash,gemini-3.7-flash,gemini-3.6-flash,gemini-3.5-flash")
    assert models.get_chain() == ["gemini-3.8-flash", "gemini-3.6-flash"]


def test_the_default_chain_holds_no_retired_name_and_no_alias_points_at_another():
    assert not set(models.DEFAULT_CHAIN) & set(models.DEPRECATED_ALIASES)
    assert not set(models.DEPRECATED_ALIASES.values()) & set(models.DEPRECATED_ALIASES)   # no chains of renames
