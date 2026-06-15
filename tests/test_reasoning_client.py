"""
Unit tests for the reasoning_client seam (ADR-0016).

Covers the deterministic, offline-safe paths: routing guards, the kill-switch,
JSON recovery, cheap liveness, metered-API scrubbing, and the retry loop. Live
backend calls are covered by the integration smoke paths, not here.
"""

from __future__ import annotations

import pytest

import src.reasoning_client as rc
from src.reasoning_client import (
    ReasoningError,
    Tier,
    _extract_json,
    _first_balanced_json,
    _scrubbed_env,
    complete,
    is_available,
)


def test_t1_is_a_routing_bug(monkeypatch):
    monkeypatch.delenv("HCGRC_DISABLE_REASONING", raising=False)
    with pytest.raises(ReasoningError, match="deterministic ML"):
        complete(Tier.T1, "anything")


def test_kill_switch_fails_fast(monkeypatch):
    monkeypatch.setenv("HCGRC_DISABLE_REASONING", "1")
    with pytest.raises(ReasoningError, match="disabled"):
        complete(Tier.T2, "anything")


@pytest.mark.parametrize("raw,expected", [
    ('{"a": 1}', {"a": 1}),
    ('```json\n{"a": 1}\n```', {"a": 1}),
    ('```\n[1, 2, 3]\n```', [1, 2, 3]),
    ('prefix {"relation": "subset"} trailing prose {junk', {"relation": "subset"}),
    ('[{"x": 1}] and commentary', [{"x": 1}]),
    ('{"nested": {"s": "a } brace in a string"}}', {"nested": {"s": "a } brace in a string"}}),
])
def test_extract_json_recovers(raw, expected):
    assert _extract_json(raw) == expected


def test_extract_json_raises_when_absent():
    with pytest.raises(ReasoningError):
        _extract_json("there is no json here at all")


def test_first_balanced_json_respects_strings():
    # The closing brace inside the string must not terminate the object.
    assert _first_balanced_json('{"a": "}"} tail') == '{"a": "}"}'
    assert _first_balanced_json("plain text") is None


def test_is_available_t1_always_true():
    assert is_available(Tier.T1) is True


def test_is_available_disabled(monkeypatch):
    monkeypatch.setenv("HCGRC_DISABLE_REASONING", "1")
    assert is_available(Tier.T2) is False
    assert is_available(Tier.T3) is False


def test_scrubbed_env_removes_metered_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-be-removed")
    monkeypatch.setenv("HCGRC_KEEP", "1")
    env = _scrubbed_env()
    assert "ANTHROPIC_API_KEY" not in env
    assert env.get("HCGRC_KEEP") == "1"


def test_retry_then_success(monkeypatch):
    monkeypatch.delenv("HCGRC_DISABLE_REASONING", raising=False)
    monkeypatch.setattr(rc.time, "sleep", lambda *_: None)
    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] < 2:
            raise ReasoningError("transient")
        return "ok", {"model": "m"}

    monkeypatch.setattr(rc, "_attempt", flaky)
    assert complete(Tier.T2, "x") == "ok"
    assert calls["n"] == 2


def test_retry_exhausted_raises(monkeypatch):
    monkeypatch.delenv("HCGRC_DISABLE_REASONING", raising=False)
    monkeypatch.setattr(rc.time, "sleep", lambda *_: None)
    calls = {"n": 0}

    def always_fail(*args, **kwargs):
        calls["n"] += 1
        raise ReasoningError("down")

    monkeypatch.setattr(rc, "_attempt", always_fail)
    with pytest.raises(ReasoningError, match="down"):
        complete(Tier.T2, "x")
    assert calls["n"] == rc.MAX_RETRIES + 1


def test_permanent_error_is_not_retried(monkeypatch):
    monkeypatch.delenv("HCGRC_DISABLE_REASONING", raising=False)
    monkeypatch.setattr(rc.time, "sleep", lambda *_: None)
    calls = {"n": 0}

    def permanent(*args, **kwargs):
        calls["n"] += 1
        raise rc.PermanentReasoningError("model missing")

    monkeypatch.setattr(rc, "_attempt", permanent)
    with pytest.raises(rc.PermanentReasoningError):
        complete(Tier.T2, "x")
    assert calls["n"] == 1  # exactly one attempt, no retry


def test_rate_limit_uses_extended_backpressure(monkeypatch):
    monkeypatch.delenv("HCGRC_DISABLE_REASONING", raising=False)
    sleeps = []
    monkeypatch.setattr(rc.time, "sleep", lambda s: sleeps.append(s))
    calls = {"n": 0}

    def rate_limited(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise rc.RateLimitError("429 too many requests")
        return "recovered", {"model": "m"}

    monkeypatch.setattr(rc, "_attempt", rate_limited)
    assert complete(Tier.T3, "x") == "recovered"
    # backpressure waits are the long rate-limit ones, not the short transient base
    assert all(s >= rc.RATE_LIMIT_BACKOFF for s in sleeps)


def test_complete_json_parses_stubbed_reply(monkeypatch):
    monkeypatch.delenv("HCGRC_DISABLE_REASONING", raising=False)
    monkeypatch.setattr(rc, "_attempt", lambda *a, **k: ('{"relation": "subset"}', {"model": "m"}))
    assert rc.complete_json(Tier.T2, "classify") == {"relation": "subset"}


def test_t2_classifies_missing_model_as_permanent(monkeypatch):
    # pass-4 #257: a missing Ollama model is a PermanentReasoningError (not retried).
    monkeypatch.delenv("HCGRC_DISABLE_REASONING", raising=False)

    class _Boom:
        def invoke(self, *a, **k):
            raise RuntimeError('model "llama3.1:8b" not found, try pulling it first')

    monkeypatch.setattr(rc, "_ollama", lambda *a, **k: _Boom())
    with pytest.raises(rc.PermanentReasoningError):
        rc._t2_complete("p", None, 0.0, "llama3.1:8b", False)


def test_with_timeout_raises_on_overrun():
    import time
    with pytest.raises(ReasoningError, match="timed out"):
        rc._with_timeout(lambda: time.sleep(5), 0.1, "slow op")


def test_complete_json_exhausts_retries_then_raises(monkeypatch):
    # #270: when the reply never parses as JSON, complete_json must retry the full
    # budget (MAX_RETRIES + 1) and then surface ReasoningError — the give-up branch
    # that reports the failure to the caller.
    monkeypatch.delenv("HCGRC_DISABLE_REASONING", raising=False)
    monkeypatch.setattr(rc.time, "sleep", lambda *_: None)
    calls = {"n": 0}

    def always_prose(*args, **kwargs):
        calls["n"] += 1
        return "this is not json at all", {"model": "m"}

    monkeypatch.setattr(rc, "_attempt", always_prose)
    with pytest.raises(ReasoningError):
        rc.complete_json(Tier.T2, "classify")
    assert calls["n"] == rc.MAX_RETRIES + 1  # retried the full budget, then gave up


def test_complete_json_varies_temperature_across_retries(monkeypatch):
    # #275: deterministic T2 decoding (fixed seed + temp 0) would reproduce a
    # byte-identical bad reply on every retry, so complete_json must bump the
    # temperature on each regeneration to make a retry meaningful.
    monkeypatch.delenv("HCGRC_DISABLE_REASONING", raising=False)
    temps = []

    def capture(tier, prompt, **kwargs):
        temps.append(kwargs.get("temperature"))
        return "still not json"

    monkeypatch.setattr(rc, "complete", capture)
    with pytest.raises(ReasoningError):
        rc.complete_json(Tier.T2, "classify", temperature=0.0)
    assert len(temps) == rc.MAX_RETRIES + 1
    assert temps[0] == 0.0
    assert temps == sorted(temps)              # non-decreasing
    assert len(set(temps)) == len(temps)       # every retry actually differs


def test_submit_bounded_fails_fast_when_pool_saturated(monkeypatch):
    # #272: once every worker slot is leaked to a hung backend, a further submit
    # must fail loud/fast with a distinct error instead of queueing behind work
    # that never starts (which would silently turn all traffic into timeouts).
    monkeypatch.setattr(rc, "_inflight", rc._TIMEOUT_POOL_WORKERS)
    with pytest.raises(ReasoningError, match="saturated"):
        rc._submit_bounded(lambda: 42)


def test_submit_bounded_releases_slot_on_completion(monkeypatch):
    # A normally-completing call must return its slot to the pool.
    import time
    monkeypatch.setattr(rc, "_inflight", 0)
    fut = rc._submit_bounded(lambda: 7)
    assert fut.result(timeout=2) == 7
    deadline = time.monotonic() + 2
    while rc._inflight != 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert rc._inflight == 0


def test_record_usage_folds_cache_tokens_into_total():
    # #280: cache_read/creation tokens are part of input consumption but reported
    # in separate fields; the recorded total must include them, not undercount.
    class _Span:
        def __init__(self):
            self.attrs = {}

        def set_attribute(self, k, v):
            self.attrs[k] = v

    span = _Span()
    rc._record_usage(span, {
        "input_tokens": 100,
        "output_tokens": 20,
        "cache_read_input_tokens": 500,
        "cache_creation_input_tokens": 30,
    })
    assert span.attrs["llm.token_count.prompt_details.cache_read"] == 500
    assert span.attrs["llm.token_count.prompt_details.cache_write"] == 30
    assert span.attrs["llm.token_count.prompt"] == 100 + 500 + 30
    assert span.attrs["llm.token_count.completion"] == 20
    assert span.attrs["llm.token_count.total"] == 100 + 500 + 30 + 20


class _FakeResp:
    def __init__(self, status, body):
        self.status = status
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_is_available_t2_checks_model_pulled(monkeypatch):
    import urllib.request
    monkeypatch.delenv("HCGRC_DISABLE_REASONING", raising=False)

    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda *a, **k: _FakeResp(200, b'{"models":[{"name":"llama3.1:8b"}]}'))
    assert is_available(Tier.T2) is True

    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda *a, **k: _FakeResp(200, b'{"models":[{"name":"other:1b"}]}'))
    assert is_available(Tier.T2) is False  # server up but configured model not pulled


def test_is_available_t3_requires_cli_and_creds(monkeypatch):
    import shutil
    monkeypatch.delenv("HCGRC_DISABLE_REASONING", raising=False)

    monkeypatch.setattr(shutil, "which", lambda _: None)
    assert is_available(Tier.T3) is False  # no CLI

    monkeypatch.setattr(shutil, "which", lambda _: "/usr/local/bin/claude")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "tok")
    assert is_available(Tier.T3) is True
