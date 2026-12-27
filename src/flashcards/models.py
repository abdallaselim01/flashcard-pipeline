"""
The ONE place that decides which Gemini models the whole project may call, in order.

Why it exists: the chain used to be written out separately in extractor.py, proofread.py and
rule_merge.py (and again in .env), and the copies had drifted apart -- rule_merge.py did not even
have the two newest models. Worse, every copy ended in the weakest models (3-flash-preview,
3.1-flash-lite). When the strong models were busy (503/429) the pipeline silently fell through to
them and accepted their output: a lite model extracted 27 items and 0 of the 20 words the teacher
highlights in a lesson where a strong model gets 19. A weak model that "succeeds" is worse than a
retry later, so those models are not part of the chain any more.

Order = strongest first. Change it HERE (or via GEMINI_MODELS in .env, which is filtered through the
same weak-model rule below so a stale .env can never bring them back).
"""
from __future__ import annotations
from . import settings
from .config import KEY_NAMES

import hashlib
import json
import os
import re
import time
from pathlib import Path

# 21 Dec 2026 (the owner's decision): ALL work runs on gemini-4-helium and nothing else -- no Hydrogen and no flash fallback. An overloaded
# or quota-closed Helium makes the pipeline wait instead of falling through to a weaker model. This tuple is the ONLY place the chain lives:
# .env and .env.example carry no GEMINI_MODELS line (it stays available as an optional override). Before: Hydrogen, then 3.8-flash, 3.6-flash.
DEFAULT_CHAIN: tuple[str, ...] = (
    "gemini-4-helium",
)

# Models Google has retired: every request to the old name is answered by its replacement (Gemini API
# changelog, 8 Oct 2026: 3.7 -> 3.8, 3.5 -> 3.6). Listing both names is not a fallback -- the retry lands on
# the SAME model, with the same overload and the same quota, and each failed attempt costs 50-85 seconds --
# and it makes the daily quota look twice as large as it is. get_chain() translates a stale name to its
# replacement and drops the duplicate, so an old .env or a course override cannot bring the redundancy back.
DEPRECATED_ALIASES: dict[str, str] = {
    "gemini-3.7-flash": "gemini-3.8-flash",
    "gemini-3.5-flash": "gemini-3.6-flash",
}

# Substrings that mark a model as too weak for this project's extraction/verification work.
_WEAK_MARKERS = ("lite", "preview", "8b")


def _default_chain() -> list[str]:
    """With shared keys (GEMINI_KEYS_FILE) the chain follows the project that owns them: the newest models of its family
    (its config.toml [models] family and chain_length) among the models it last saw at Google (data/models_cache.json).
    DEFAULT_CHAIN without that project or when its files cannot be read."""
    import tomllib
    from .config import PROJECT_ROOT

    source = os.environ.get("GEMINI_KEYS_FILE", "").strip()
    if source:
        try:
            root = (PROJECT_ROOT / source).parent
            conf = tomllib.loads((root / "config.toml").read_text(encoding="utf-8-sig"))["models"]
            names = json.loads((root / "data" / "models_cache.json").read_text(encoding="utf-8"))["names"]
            pattern = re.compile(rf"^gemini-(\d+)(?:\.(\d+))?-{re.escape(conf['family'])}$")
            found = sorted(((int(m[1]), int(m[2] or 0), name) for name in set(names) if (m := pattern.match(name))), reverse=True)
            newest = [name for *_, name in found][: int(conf["chain_length"])]
            if newest:
                return newest
        except (OSError, ValueError, KeyError, TypeError, re.error):
            pass
    return list(DEFAULT_CHAIN)


def is_weak(model: str) -> bool:
    m = model.lower()
    return any(mark in m for mark in _WEAK_MARKERS)


# ---- quota cool-down -------------------------------------------------------------------------------------
# A 429 states EXACTLY how long the model is closed for this key ("retryDelay: 30s" for a short limit, "69399s"
# for the free tier's daily cap), so nothing has to probe it to find out. note_failure() records that moment in a
# small file shared by every process (listener, cli, scripts) and the gateway (gateway.py) leaves the (model, key)
# out until then. The server's number is trusted as it is: no cap, and no test on the quota's NAME -- the very same
# "PerDay" quota has been answered with 30 s at times, so only the stated delay says how long the wait is.
COOLDOWN_FILE = Path(__file__).resolve().parent.parent.parent / "data" / "model_cooldowns.json"
MIN_COOLDOWN_SECONDS = settings.get("models.min_cooldown_seconds")   # a 429 that states "0s" must still keep the pair closed long enough not to spin on it

# The longest one model request may stay open. Only a LIMIT for a model that hangs: any answer -- success or an
# error such as 503 -- ends the wait at once, and the chain moves on. Measured over every audited attempt (Nov 2026, thinking_level=high
# included): the slowest successful call took 244 s (gemini-3.8-flash; gemini-3.6-flash 94 s), while a call that hangs
# waits for nothing -- 10 minutes of it per stage in one run. The old 120 s cut off answers that were about to arrive,
# so the limit was 5 minutes.
# 26 Dec 2026: thinking_level XHIGH thinks much longer, so the limit is 20 minutes.
REQUEST_TIMEOUT_MS = settings.get("models.request_timeout_ms")

_MODEL_IN_ERROR = re.compile(r"'model': '([^']+)'")
_RETRY_DELAY = re.compile(r"retryDelay['\"]?:\s*['\"](\d+(?:\.\d+)?)s")
_RETRY_IN = re.compile(r"retry in (?:(\d+)h)?(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s)?")


def _keys() -> list[str]:
    """The API keys in order of preference: GEMINI_API_KEY is the primary; GEMINI_API_KEY_FALLBACK (optional)
    is used ONLY while the primary's daily quota is closed for every model in the chain."""
    keys: list[str] = []
    for name in KEY_NAMES:
        k = os.environ.get(name, "").strip()
        if k and k not in keys:
            keys.append(k)
    return keys


def _key_id(key: str) -> str:
    """Quota belongs to the API key's PROJECT, so a cool-down is only valid for the key that earned it."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:8] if key else ""


def _read_cooldowns() -> dict[str, float]:
    """Every unexpired entry in the file, keyed "model|key-id"."""
    try:
        raw = json.loads(COOLDOWN_FILE.read_text(encoding="utf-8-sig"))
        now = time.time()
        return {k: float(t) for k, t in raw.items() if float(t) > now}
    except (OSError, ValueError, AttributeError):
        return {}


def _closed_models(key: str) -> set[str]:
    """Models whose daily quota is closed for `key`."""
    kid = _key_id(key)
    return {k.rsplit("|", 1)[0] for k in _read_cooldowns() if k.rsplit("|", 1)[-1] == kid}


def _all_closed(key: str, chain: list[str]) -> bool:
    closed = _closed_models(key)
    return all(m in closed for m in chain)


def active_key() -> str:
    """The key every model call should use: the primary, unless its daily quota is closed for EVERY model in the
    chain -- then the fallback (if there is one and it still has quota). When all keys are closed, the primary
    again: a probe fails in under a second and costs nothing, and the server's answer is fresher than our note."""
    keys = _keys()
    if not keys:
        return ""
    chain = _base_chain()
    for k in keys:
        if not _all_closed(k, chain):
            return k
    return keys[0]


def has_open_key() -> bool:
    """Is there any key whose daily quota is not known to be closed for every model?"""
    chain = _base_chain()
    return any(not _all_closed(k, chain) for k in _keys())


def _find_retry_delay(node):
    """The `retryDelay` ("30s") of a google.rpc.RetryInfo anywhere inside an API error's structured details."""
    if isinstance(node, dict):
        v = node.get("retryDelay")
        if isinstance(v, str) and v.endswith("s"):
            try:
                return float(v[:-1])
            except ValueError:
                pass
        for x in node.values():
            r = _find_retry_delay(x)
            if r is not None:
                return r
    elif isinstance(node, list):
        for x in node:
            r = _find_retry_delay(x)
            if r is not None:
                return r
    return None


def retry_after_seconds(err: Exception) -> float | None:
    """How long the server says to wait: the structured RetryInfo first (google-genai's APIError.details), the
    message text as the fallback. None when the error states no delay."""
    d = _find_retry_delay(getattr(err, "details", None))
    if d is not None:
        return d
    msg = str(err)
    m = _RETRY_DELAY.search(msg)
    if m:
        return float(m.group(1))
    m = _RETRY_IN.search(msg)
    if m and any(m.groups()):
        h, mi, sec = m.groups()
        return int(h or 0) * 3600 + int(mi or 0) * 60 + float(sec or 0)
    return None


def note_failure(err: Exception, model: str | None = None, key: str | None = None) -> None:
    """Records that `model` is closed for the key in use until the moment a 429 says it reopens. Any other error
    (503, timeout, bad output) says nothing about quota and is ignored. `model` and `key` are the ones that were
    called (the gateway knows them); the message's own "'model': ..." and the active key are the fallbacks. Best
    effort: never raises."""
    msg = str(err)
    if "429" not in msg and "RESOURCE_EXHAUSTED" not in msg and getattr(err, "code", None) != 429:
        return
    if not model:
        m = _MODEL_IN_ERROR.search(msg)
        model = m.group(1) if m else None
    if not model:
        return
    delay = retry_after_seconds(err)
    if delay is None:
        return
    try:
        COOLDOWN_FILE.parent.mkdir(parents=True, exist_ok=True)
        # the key in use: the one the caller says, else the active one -- computed BEFORE this entry is written
        data = {**_read_cooldowns(), f"{model}|{_key_id(key or active_key())}": time.time() + max(delay, MIN_COOLDOWN_SECONDS)}
        tmp = COOLDOWN_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(COOLDOWN_FILE)
    except OSError:
        pass


def seconds_until_open(chain: list[str]) -> float:
    """0 when some (model, key) pair is open right now; otherwise how long until the first one reopens."""
    cooldowns = _read_cooldowns()
    now = time.time()
    first: float | None = None
    for key in _keys():
        kid = _key_id(key)
        for m in chain:
            until = cooldowns.get(f"{m}|{kid}")
            if until is None or until <= now:
                return 0.0
            first = until if first is None else min(first, until)
    return max(first - now, 0.0) if first is not None else 0.0


def _base_chain(override=()) -> list[str]:
    """The configured chain: `override` (e.g. a course profile's list) wins over the environment (GEMINI_MODELS),
    the environment over the default; weak models are removed and retired names replaced by their successor."""
    if override:
        raw = list(override)
    else:
        env = os.environ.get("GEMINI_MODELS", "")
        raw = [m.strip() for m in env.split(",") if m.strip()] or _default_chain()
    chain: list[str] = []
    for m in raw:
        if is_weak(m):
            continue
        m = DEPRECATED_ALIASES.get(m, m)
        if m not in chain:
            chain.append(m)
    return chain or _default_chain()


def get_chain(override=(), *, skip_cooling: bool = True) -> list[str]:
    """Models to try, in order, for the key that is active now: models whose daily quota is closed for that key
    are left out (if that would leave none, all are tried: the chain is never empty)."""
    chain = _base_chain(override)
    if skip_cooling:
        closed = _closed_models(active_key())
        chain = [m for m in chain if m not in closed] or chain
    return chain
