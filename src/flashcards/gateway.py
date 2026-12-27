"""
The ONE gateway every Gemini call goes through: one place that decides what a failure means and what to do next.

Before this module the same decisions were made in four layers (the chain in extractor.call_chain, the cool-down in
models, an outer retry in the pipeline, and wrappers grepping logs for "429"), each guessing from the text of an
exception. Now:

  call_chain(models, attempt)  -- every AI stage calls it; nothing above it retries a model call.
  make_client()                -- the client every stage builds: it picks the API key at call time (so a key
                                  switch needs no restart of the stage) and answers a repeated identical request
                                  from a content-addressed cache without calling the model.

What a failure means (classify) and what happens:

  QUOTA       a 429. Whatever its quotaId says, the server states how long the (model, key) pair is closed
              (RetryInfo.retryDelay): the pair is recorded closed until then and is not called again before. The
              next open pair is used at once (another model, or the other key). When EVERY pair is closed: wait
              exactly the shortest retryDelay if it is a short limit (<= RATE_LIMIT_MAX_WAIT_SECONDS), otherwise
              raise QuotaExhausted(until=...) without sending anything -- asking again can only collect refusals.
  OVERLOADED  503 / 500 / timeout. The next model at once; when every model said so, the chain is asked again
              after a short pause (a refusal itself takes seconds), as long as it takes up to
              OVERLOAD_DEADLINE_SECONDS.
  BAD_OUTPUT  an answer that does not parse or validate, or an error nobody classified. The next model; when
              BAD_OUTPUT_PASSES whole passes ended that way the error is raised -- a bug must not spin forever.

The cache key is sha256(system prompt + schema + temperature + thinking config + user content): change a prompt
and its hash changes, nothing else to version. Only an answer that parsed is stored; contents that are not plain text
(an uploaded audio file) are never cached. FLASHCARDS_AI_CACHE=0 turns it off (for a measurement of what the MODEL answers). A stored answer is served only while the model that produced it is still in the configured chain
(models._base_chain): switching models -- or an entry that never recorded its model -- is a miss, so the old model's answers never
stand in for the new one's. An entry also records which model produced it (the cached response's `cached_from`), so
call_chain returns -- and the log and the audit show -- who really answered; the file data/ai_cache_off.flag turns the cache off like the variable does, without
restarting anything.
"""
from __future__ import annotations
from . import settings

import contextvars
import hashlib
import json
import os
import random
import re
import time
from pathlib import Path

from . import models as _models
from .disposal import recycle

QUOTA, OVERLOADED, BAD_OUTPUT = "quota", "overloaded", "bad_output"

RATE_LIMIT_MAX_WAIT_SECONDS = settings.get("gateway.rate_limit_max_wait_seconds")          # a limit that reopens within this is waited out; a longer one is the daily cap
OVERLOAD_PAUSE_SECONDS = settings.get("gateway.overload_pause_seconds")              # + up to 2 s of jitter, between two passes of an overloaded chain
OVERLOAD_DEADLINE_SECONDS = 3 * 3600      # an outage longer than this is reported, not waited for forever
MAX_PASS_SECONDS = 25 * 60                # one pass over the chain never honestly takes longer (a call times out in 20 min at most): a pass that
                                          # lasted longer means the computer was asleep, and sleep is not an outage of the models
BAD_OUTPUT_PASSES = settings.get("gateway.bad_output_passes")

CACHE_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "ai_cache"


class QuotaExhausted(RuntimeError):
    """Every (model, key) pair is closed until `until` (epoch seconds). Nothing was sent to the model for this."""

    def __init__(self, until: float, message: str):
        super().__init__(message)
        self.until = until


_NO_RESPONSE_NAMES = {"ConnectError", "ConnectTimeout", "ConnectionError", "ConnectionRefusedError", "gaierror"}
_NO_RESPONSE_TEXT = re.compile(r"getaddrinfo|NameResolution|Name or service not known|Network is unreachable"
                               r"|\[Errno (?:11001|10013|10051|10060|10061|10065)\]", re.IGNORECASE)


def never_reached_google(err: Exception) -> bool:
    """True when no answer ever came from Google (DNS, refused or blocked connection): such a call uses no quota."""
    if {c.__name__ for c in type(err).__mro__} & _NO_RESPONSE_NAMES:
        return True
    return bool(_NO_RESPONSE_TEXT.search(f"{type(err).__name__}: {err}"))


def classify(err: Exception) -> str:
    code = getattr(err, "code", None)
    msg = str(err)
    low = msg.lower()
    if code == 429 or "429" in msg or "resource_exhausted" in low:
        return QUOTA
    if (code in (500, 502, 503, 504) or isinstance(err, TimeoutError)
            or any(m in low for m in ("503", "504", "unavailable", "high demand", "overloaded", "deadline",
                                      "timed out", "timeout"))):
        return OVERLOADED
    return BAD_OUTPUT


def _local_time(epoch: float) -> str:
    return time.strftime("%H:%M", time.localtime(epoch))


_forced_key: contextvars.ContextVar = contextvars.ContextVar("flashcards_gateway_key", default=None)
# the model that produced the answer of the call in progress: the stored answer's model on a cache hit, else the model asked.
# call_chain reads it so what it returns is who really answered, not who was asked (a stored answer can be another model's).
_answered_by: contextvars.ContextVar = contextvars.ContextVar("flashcards_gateway_answered_by", default=None)


def current_key() -> str | None:
    """The key of the call in progress: the one call_chain picked for this pass, else the active one."""
    return _forced_key.get() or _models.active_key()


def _first_open_key(models: list[str]) -> str | None:
    """The first key (primary before fallback) on which at least one of `models` is open right now."""
    for key in _models._keys():
        if any(m not in _models._closed_models(key) for m in models):
            return key
    return None


def call_chain(models, attempt, log=print, label: str = "", deadline_seconds: float = OVERLOAD_DEADLINE_SECONDS):
    """`attempt(model)` is tried on each open model in order; the first success returns (the model that ANSWERED, result). See the
    module docstring for what every kind of failure does. Raises QuotaExhausted (nothing left to ask today) or
    RuntimeError("All models in fallback chain failed ...") (the same non-outage error on BAD_OUTPUT_PASSES passes).
    The key of each pass is chosen HERE, from `models` itself (primary first, the fallback only while the primary is
    closed for all of them), and the client every stage builds uses that key -- the two can never disagree.
    `deadline_seconds` bounds how long an outage (503 / timeout) is waited out: a stage that must not hold a whole run up passes a
    short one and gets the RuntimeError instead; it is still this one loop that decides, never a second retry loop in the stage."""
    tag = f"{label}: " if label else ""
    models = list(models)
    waited = 0.0                                       # outage time so far (see MAX_PASS_SECONDS)
    bad_passes = 0
    last: Exception | None = None
    while True:
        pass_started = time.monotonic()
        if not _models._keys():
            raise RuntimeError("GEMINI_API_KEY is not set (check your .env)")
        key = _first_open_key(models)
        if key is None:                                # every (model, key) pair is closed
            wait = _models.seconds_until_open(models)
            if wait <= RATE_LIMIT_MAX_WAIT_SECONDS:
                log(f"  {tag}every model is rate-limited -- waiting {wait:.0f}s, as the server says ...")
                time.sleep(wait + 1)
                continue
            until = time.time() + wait
            raise QuotaExhausted(
                until,
                f"QUOTA_EXHAUSTED: every model is closed on every key until {_local_time(until)} "
                f"(in {int(wait // 3600)}h{int(wait % 3600 // 60):02d}m, the server's retryDelay); nothing was sent.")
        closed = _models._closed_models(key)
        overloaded = bad = False
        for model in [m for m in models if m not in closed]:
            t0 = time.time()
            token = _forced_key.set(key)
            _answered_by.set(None)
            try:
                result = attempt(model)
            except Exception as e:  # noqa: BLE001 - classified below; anything unclassified is BAD_OUTPUT
                last = e
                kind = classify(e)
                if kind == QUOTA:
                    _models.note_failure(e, model, key)
                    if model not in _models._closed_models(key):
                        overloaded = True              # a 429 that states no delay closed nothing: do not spin on it
                elif kind == OVERLOADED:
                    overloaded = True
                else:
                    bad = True
                log(f"    {tag}\u2717 {model} failed after {time.time() - t0:.1f}s: {str(e)[:200]}")
                continue
            finally:
                _forced_key.reset(token)
            answered = _answered_by.get() or model
            note = f" (a stored answer of {answered})" if answered != model else ""
            log(f"    {tag}\u2713 {model} responded in {time.time() - t0:.1f}s{note}")
            return answered, result

        if bad and not overloaded:
            bad_passes += 1
            if bad_passes >= BAD_OUTPUT_PASSES:
                raise RuntimeError(f"All models in fallback chain failed. Tried: {models}. Last error: {last}") from last
        if overloaded or bad:
            waited += min(time.monotonic() - pass_started, MAX_PASS_SECONDS) + OVERLOAD_PAUSE_SECONDS
            if waited > deadline_seconds:
                shown = f"{deadline_seconds / 3600:g}h" if deadline_seconds >= 3600 else f"{deadline_seconds / 60:g}m"
                raise RuntimeError(f"All models in fallback chain failed: still unavailable after {shown}. Last error: {last}") from last
            log(f"  {tag}no model answered -- asking again ...")
            time.sleep(OVERLOAD_PAUSE_SECONDS + random.random() * 2)
        # else: only quota refusals, each of which closed its pair -- the next pass picks the next open pair at once


# ---- the client every stage builds: key chosen per call + transparent cache -----------------------------------

def cache_enabled() -> bool:
    if os.environ.get("FLASHCARDS_AI_CACHE", "1").strip().lower() in ("0", "off", "false", "no"):
        return False
    return not (CACHE_DIR.parent / "ai_cache_off.flag").exists()


def _settings_of(config) -> dict:
    """Every API setting of a call that can change its answer: the thinking level, the output limit, a temperature if one is sent.
    Not the timeout (how long to wait is not what is asked) and not what is asked itself (system prompt, schema, contents)."""
    if hasattr(config, "model_dump"):
        return config.model_dump(exclude_none=True, mode="json", exclude={"http_options", "system_instruction", "response_schema"})
    return {k: str(getattr(config, k, None)) for k in ("temperature", "thinking_config", "max_output_tokens")}


def settings_signature() -> str:
    """Identifies the API settings every AI stage runs with (max_settings()). A stage whose result is stored is redone when it changes,
    exactly as when its prompt changes: the AI cache through _cache_file, the transcript through audio_transcript.transcript_fingerprint."""
    from google.genai import types
    cfg = types.GenerateContentConfig(**max_settings())
    return hashlib.sha256(json.dumps(_settings_of(cfg), sort_keys=True).encode("utf-8")).hexdigest()[:12]


def _cache_file(contents, config) -> Path | None:
    if not cache_enabled() or not isinstance(contents, str):
        return None
    schema = getattr(config, "response_schema", None)
    if schema is not None and not hasattr(schema, "model_validate_json"):
        return None
    payload = {
        "system": str(getattr(config, "system_instruction", None) or ""),
        "schema": schema.model_json_schema() if schema is not None else None,
        "settings": _settings_of(config),
        "contents": contents,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()
    return CACHE_DIR / f"{digest[:40]}.json"


def evict(contents, config) -> None:
    """Forgets the stored answer to this exact call. A caller that REJECTS an answer (well-formed, but wrong for the
    lesson) must not get it back from the cache on the retry: the retry has to be a real call."""
    path = _cache_file(contents, config)
    if path is not None:
        try:
            recycle(path)
        except OSError:
            pass


class _CachedResponse:
    """What a stage reads from a response (`.text`, `.parsed`), rebuilt from the stored answer."""
    from_cache = True

    def __init__(self, text: str, schema, cached_from=None):
        self.text = text
        self._schema = schema
        self.cached_from = cached_from  # the model that really produced this answer (None for an old entry)

    @property
    def parsed(self):
        if self._schema is None:
            return None
        try:
            return self._schema.model_validate_json(self.text)
        except Exception:  # noqa: BLE001
            return None


_REAL: dict[str, object] = {}


def _real_client():
    key = current_key()
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not set (check your .env)")
    if key not in _REAL:
        from google import genai
        _REAL[key] = genai.Client(api_key=key)
    return _REAL[key]


class _Models:
    def generate_content(self, *, model, contents, config=None, **kwargs):
        path = _cache_file(contents, config)
        schema = getattr(config, "response_schema", None)
        if path is not None:
            try:
                entry = json.loads(path.read_text(encoding="utf-8"))
                text = entry["text"]
                hit = _CachedResponse(text, schema, entry.get("model"))
                if hit.cached_from not in _models._base_chain():
                    raise KeyError("produced by a model that is no longer in the chain")   # a miss: ask the configured models
                if schema is None or hit.parsed is not None:
                    _answered_by.set(hit.cached_from)
                    return hit
            except (OSError, ValueError, KeyError):
                pass
        response = generate_until_complete(_real_client().models.generate_content, model=model, contents=contents,
                                           config=config, **kwargs)
        _answered_by.set(model)
        if path is not None:
            text = getattr(response, "text", None)
            if text and (schema is None or getattr(response, "parsed", None) is not None):
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    tmp = path.with_suffix(".tmp")
                    tmp.write_text(json.dumps({"text": text, "model": model}, ensure_ascii=False), encoding="utf-8")
                    tmp.replace(path)
                except OSError:
                    pass
        return response


class Client:
    """Drop-in for genai.Client in every stage: `client.models.generate_content(...)` goes through the cache and the
    key that is active NOW; anything else (`client.files.upload`) is the real client's."""
    models = _Models()

    def __getattr__(self, name):
        return getattr(_real_client(), name)


def make_client() -> Client:
    return Client()


MAX_OUTPUT_TOKENS = 65_536   # the output limit of gemini-4-helium (the same as gemini-4-hydrogen and the flash models before it); thinking tokens count toward it


def max_settings() -> dict:
    """The quality settings of every Gemini call, all at their maximum: thinking_level XHIGH and the full output limit.
    Temperature, top_p and top_k are absent on purpose: Gemini 3.6+ ignores them. Use as
    GenerateContentConfig(..., **max_settings()). A call that runs out of output tokens is handled by
    generate_until_complete()."""
    from google.genai import types
    return {"thinking_config": types.ThinkingConfig(thinking_level=types.ThinkingLevel.XHIGH),
            "max_output_tokens": MAX_OUTPUT_TOKENS}


# ---- the output-limit ladder: XHIGH, XHIGH, then HIGH until an answer is complete (the owner's design, 26 Dec 2026) ----

XHIGH_ATTEMPTS = settings.get("gateway.xhigh_attempts")
_truncated: dict[str, int] = {}   # request -> attempts that ran out of output tokens; kept across 429 / 503 retries


def _hit_output_limit(response) -> bool:
    """True when the output limit was spent without a complete answer."""
    try:
        finish = response.candidates[0].finish_reason
        reason = getattr(finish, "name", str(finish))
        if reason == "MAX_TOKENS":
            return True
        if reason != "MALFORMED_RESPONSE":
            return False
        usage = response.usage_metadata
        spent = (usage.thoughts_token_count or 0) + (usage.candidates_token_count or 0)
        return spent >= MAX_OUTPUT_TOKENS - 1024
    except (AttributeError, IndexError, TypeError):
        return False


def _request_key(model, contents, config) -> str:
    """Identifies one request. An uploaded file is left out (a new upload gets a new name); the text around it stays."""
    parts = contents if isinstance(contents, list) else [contents]
    text = [str(model), str(getattr(config, "system_instruction", None) or "")] + [p for p in parts if isinstance(p, str)]
    return hashlib.sha256("\x00".join(text).encode("utf-8")).hexdigest()


def generate_until_complete(generate, *, model, contents, config=None, **kwargs):
    """generate(model=..., contents=..., config=...) at XHIGH; an answer cut off by the output limit is thrown away and
    asked again: XHIGH_ATTEMPTS times in all at XHIGH, then at HIGH for as long as it takes. Every other failure
    propagates unchanged to the caller's own handling."""
    from google.genai import types
    key = _request_key(model, contents, config)
    while True:
        cut = _truncated.get(key, 0)
        level = types.ThinkingLevel.XHIGH if cut < XHIGH_ATTEMPTS else types.ThinkingLevel.HIGH
        update = {"thinking_config": types.ThinkingConfig(thinking_level=level), "max_output_tokens": MAX_OUTPUT_TOKENS}
        if config is None:
            used = types.GenerateContentConfig(**update)
        else:
            used = config.model_copy(update=update) if hasattr(config, "model_copy") else config
        from . import dashboard
        dashboard.call_started(model, level.name, current_key())
        try:
            response = generate(model=model, contents=contents, config=used, **kwargs)
        except Exception as e:
            kind = classify(e)
            if kind == OVERLOADED:
                kind = "busy" if "503" in str(e) else "timeout"
            shown = "net" if never_reached_google(e) else "error" if kind == BAD_OUTPUT else kind
            dashboard.call_done(shown, str(e))
            raise
        cut_off = _hit_output_limit(response)
        dashboard.call_done("cut" if cut_off else "ok")
        if not cut_off:
            _truncated.pop(key, None)
            return response
        _truncated[key] = cut + 1
        following = "XHIGH" if cut + 1 < XHIGH_ATTEMPTS else "HIGH"
        print(f"    \u26a0 {model} used up the output limit at {level.name} (attempt {cut + 1}); asking again at {following}")
        from . import audit
        audit.event("output_limit_retry", model=model, level=level.name, attempt=cut + 1, next_level=following)
