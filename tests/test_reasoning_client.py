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


def test_scrubbed_env_removes_metered_credentials(monkeypatch):
    # pass-11 + review: EVERY metered Anthropic credential the SDK reads must be
    # stripped — API key, auth token, foundry key, and any future ANTHROPIC_*KEY/
    # *TOKEN — while CLAUDE_CODE_OAUTH_TOKEN (subscription auth) and non-credential
    # ANTHROPIC_* config are kept.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-be-removed")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "tok-should-be-removed")
    monkeypatch.setenv("ANTHROPIC_FOUNDRY_API_KEY", "foundry-should-be-removed")
    monkeypatch.setenv("ANTHROPIC_FUTURE_TOKEN", "future-should-be-removed")  # forward-proofing
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://localhost:1234")  # not a credential — keep
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "subscription-keep")
    monkeypatch.setenv("HCGRC_KEEP", "1")
    env = _scrubbed_env()
    assert "ANTHROPIC_API_KEY" not in env
    assert "ANTHROPIC_AUTH_TOKEN" not in env
    assert "ANTHROPIC_FOUNDRY_API_KEY" not in env
    assert "ANTHROPIC_FUTURE_TOKEN" not in env
    assert env.get("ANTHROPIC_BASE_URL") == "http://localhost:1234"
    assert env.get("CLAUDE_CODE_OAUTH_TOKEN") == "subscription-keep"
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


def test_complete_json_varies_temperature_with_high_input(monkeypatch):
    # pass-5: a plain min(1.0, temp+bump) saturates for high temps, making retries
    # identical again. With temperature=1.0 every retry must still get a DISTINCT,
    # in-range temperature (bump downward when the upward bump would exceed 1.0).
    monkeypatch.delenv("HCGRC_DISABLE_REASONING", raising=False)
    temps = []

    def capture(tier, prompt, **kwargs):
        temps.append(kwargs.get("temperature"))
        return "still not json"

    monkeypatch.setattr(rc, "complete", capture)
    with pytest.raises(ReasoningError):
        rc.complete_json(Tier.T2, "classify", temperature=1.0)
    assert temps[0] == 1.0
    assert len(set(temps)) == len(temps)            # all distinct even at temp=1.0
    assert all(0.0 <= t <= 1.0 for t in temps)      # stay in range


def test_complete_json_does_not_retry_backend_errors(monkeypatch):
    # pass-5: a backend error from complete() (already internally retried) is NOT a
    # JSON parse failure — it must propagate immediately, not be re-attempted as if
    # the JSON was garbled.
    monkeypatch.delenv("HCGRC_DISABLE_REASONING", raising=False)
    calls = {"n": 0}

    def boom(*a, **k):
        calls["n"] += 1
        raise rc.RateLimitError("429 rate window")

    monkeypatch.setattr(rc, "complete", boom)
    with pytest.raises(rc.RateLimitError):
        rc.complete_json(Tier.T3, "x")
    assert calls["n"] == 1  # propagated on first failure, not retried as parse error


def test_submit_bounded_decrements_on_submit_failure(monkeypatch):
    # pass-5: if pool.submit() raises (e.g. pool shut down), the in-flight counter
    # must be restored — otherwise the slot leaks and eventually false-saturates.
    monkeypatch.setattr(rc, "_inflight", 0)

    class _DeadPool:
        def submit(self, fn):
            raise RuntimeError("cannot schedule new futures after shutdown")

    monkeypatch.setattr(rc, "_timeout_pool", _DeadPool())
    with pytest.raises(RuntimeError):
        rc._submit_bounded(lambda: 1)
    assert rc._inflight == 0  # slot restored, not leaked


def test_run_sync_no_running_loop():
    async def coro():
        return 7
    assert rc._run_sync(coro()) == 7


def test_run_sync_with_running_loop(monkeypatch):
    # Force the "already in a loop" branch (Path B): runs the coro in a pool worker.
    monkeypatch.setattr(rc.asyncio, "get_running_loop", lambda: object())

    async def coro():
        return 9
    assert rc._run_sync(coro()) == 9


class RateLimitEvent:
    """Mirrors the SDK shape (class name matters: code matches type(msg).__name__):
    a RateLimitEvent carrying rate_limit_info.status."""
    def __init__(self, status):
        self.rate_limit_info = type("RLI", (), {"status": status})()


def _fake_query_yielding(event):
    async def fake_query(prompt, options):
        yield event
    return fake_query


def test_t3_rejected_rate_limit_event_raises(monkeypatch):
    # pass-6: only rate_limit_info.status == 'rejected' is a hard rate window.
    pytest.importorskip("claude_agent_sdk")
    import claude_agent_sdk
    monkeypatch.setattr(claude_agent_sdk, "query", _fake_query_yielding(RateLimitEvent("rejected")))
    with pytest.raises(rc.RateLimitError):
        rc._run_sync(rc._t3_async("p", None, 1, None))


@pytest.mark.parametrize("status", ["allowed", "allowed_warning"])
def test_t3_non_rejected_rate_limit_event_does_not_error(monkeypatch, status):
    # pass-6: 'allowed'/'allowed_warning' are informational — they must NOT trigger
    # the backpressure path. The stream then has no text, so the only error is the
    # empty-reply one from _t3_complete, NOT a RateLimitError.
    pytest.importorskip("claude_agent_sdk")
    import claude_agent_sdk
    monkeypatch.setattr(claude_agent_sdk, "query", _fake_query_yielding(RateLimitEvent(status)))
    text, meta = rc._run_sync(rc._t3_async("p", None, 1, None))
    assert text == ""  # no rate error raised; just an empty drain


def test_t3_sets_dontask_permission_mode(monkeypatch):
    # pass-4 #274: the headless T3 subprocess must be configured to never prompt.
    pytest.importorskip("claude_agent_sdk")
    captured = {}

    async def fake_query(prompt, options):
        captured["options"] = options
        if False:  # make this an async generator that yields nothing
            yield

    import claude_agent_sdk
    monkeypatch.setattr(claude_agent_sdk, "query", fake_query)
    rc._run_sync(rc._t3_async("p", None, 1, None))
    assert captured["options"].permission_mode == "dontAsk"
    assert captured["options"].setting_sources == []
    assert captured["options"].allowed_tools == []


class _FakeSpan:
    def __init__(self):
        self.attrs = {}

    def set_attribute(self, k, v):
        self.attrs[k] = v

    def add_event(self, *a, **k):
        pass

    def record_exception(self, *a, **k):
        pass

    def set_status(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _FakeTracer:
    def __init__(self):
        self.span = _FakeSpan()

    def start_as_current_span(self, name):
        return self.span


def test_complete_records_finish_reason(monkeypatch):
    # pass-5: stop_reason from a successful T3 run is recorded as llm.finish_reason.
    monkeypatch.delenv("HCGRC_DISABLE_REASONING", raising=False)
    ft = _FakeTracer()
    monkeypatch.setattr(rc, "_tracer", ft)
    monkeypatch.setattr(rc, "_attempt",
                        lambda *a, **k: ("ok", {"model": "m", "stop_reason": "end_turn"}))
    assert rc.complete(Tier.T3, "x") == "ok"
    assert ft.span.attrs.get("llm.finish_reason") == "end_turn"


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


def test_is_available_t2_rejects_non_loopback_base_url(monkeypatch):
    # pass-8: the liveness probe must enforce the same ADR-0002 loopback guard as
    # _t2_complete — don't even probe a remote Ollama endpoint.
    from src.infrastructure import config
    monkeypatch.delenv("HCGRC_DISABLE_REASONING", raising=False)
    monkeypatch.setattr(rc, "T2_BASE_URL", "http://10.0.0.9:11434")
    with pytest.raises(config.ConfigError, match="not loopback"):
        is_available(Tier.T2)


def test_backoff_bases_clamped_non_negative():
    # pass-8: a negative backoff override must be clamped at config load, else
    # time.sleep(negative) raises an uncaught ValueError mid-retry. Verified in a
    # FRESH interpreter (env set before import) to avoid in-process module-reload
    # contamination of other tests.
    import os
    import subprocess
    import sys
    from pathlib import Path

    repo = Path(__file__).resolve().parents[1]
    code = (
        "import src.reasoning_client as r; "
        "assert r.BACKOFF_BASE >= 0.0, r.BACKOFF_BASE; "
        "assert r.RATE_LIMIT_BACKOFF >= 0.0, r.RATE_LIMIT_BACKOFF; "
        "print('ok')"
    )
    env = {**os.environ, "HCGRC_REASONING_BACKOFF": "-5", "HCGRC_RATELIMIT_BACKOFF": "-30"}
    result = subprocess.run([sys.executable, "-c", code], cwd=str(repo),
                            capture_output=True, text=True, env=env)
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


def test_timeouts_clamped_positive():
    # pass-11: a negative timeout override must be clamped at config load, else
    # future.result()/asyncio.wait_for() raise "Timeout value out of range".
    import os
    import subprocess
    import sys
    from pathlib import Path

    repo = Path(__file__).resolve().parents[1]
    code = (
        "import src.reasoning_client as r; "
        "assert r.T2_TIMEOUT >= 1.0, r.T2_TIMEOUT; "
        "assert r.T3_TIMEOUT >= 1.0, r.T3_TIMEOUT; "
        "print('ok')"
    )
    env = {**os.environ, "HCGRC_T2_TIMEOUT": "-120", "HCGRC_T3_TIMEOUT": "-300"}
    result = subprocess.run([sys.executable, "-c", code], cwd=str(repo),
                            capture_output=True, text=True, env=env)
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


def test_complete_records_temperature_on_span(monkeypatch):
    # pass-11: the decoding temperature is recorded on the reasoning.complete span.
    monkeypatch.delenv("HCGRC_DISABLE_REASONING", raising=False)
    ft = _FakeTracer()
    monkeypatch.setattr(rc, "_tracer", ft)
    monkeypatch.setattr(rc, "_attempt", lambda *a, **k: ("ok", {"model": "m"}))
    assert rc.complete(Tier.T2, "x", temperature=0.7) == "ok"
    assert ft.span.attrs.get("llm.temperature") == 0.7


def test_is_available_t2_handles_network_errors(monkeypatch):
    # pass-6: a wedged/absent Ollama must degrade to False, not raise — covers the
    # urlopen-raises, non-200, and malformed-JSON branches.
    import urllib.error
    import urllib.request
    monkeypatch.delenv("HCGRC_DISABLE_REASONING", raising=False)

    def _raise(*a, **k):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", _raise)
    assert is_available(Tier.T2) is False

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _FakeResp(503, b""))
    assert is_available(Tier.T2) is False  # server error status

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _FakeResp(200, b"not json"))
    assert is_available(Tier.T2) is False  # malformed body


def test_submit_bounded_saturation_is_permanent(monkeypatch):
    # pass-7: pool saturation = every worker leaked; it must fail FAST (permanent),
    # not be retried as a transient error.
    monkeypatch.setattr(rc, "_inflight", rc._TIMEOUT_POOL_WORKERS)
    with pytest.raises(rc.PermanentReasoningError, match="saturated"):
        rc._submit_bounded(lambda: 1)


def test_t2_rejects_non_loopback_base_url(monkeypatch):
    # pass-7: HCGRC_OLLAMA_BASE_URL pointing off-box is an ADR-0002 violation —
    # SCF-derived prompts must not be sent to a remote Ollama.
    from src.infrastructure import config
    monkeypatch.setattr(rc, "T2_BASE_URL", "http://192.168.1.50:11434")
    with pytest.raises(config.ConfigError, match="not loopback"):
        rc._t2_complete("p", None, 0.0, "m", False)


def _result_message(**kw):
    from claude_agent_sdk import ResultMessage
    base = dict(subtype="result", duration_ms=1, duration_api_ms=1, is_error=True,
                num_turns=1, session_id="s")
    base.update(kw)
    return ResultMessage(**base)


def test_t3_result_message_error_raises(monkeypatch):
    # pass-7: an is_error ResultMessage (CLI reports failures by completing the
    # stream, not raising) must surface — 401 classifies as permanent.
    pytest.importorskip("claude_agent_sdk")
    import claude_agent_sdk
    monkeypatch.setattr(claude_agent_sdk, "query",
                        _fake_query_yielding(_result_message(api_error_status=401)))
    with pytest.raises(rc.PermanentReasoningError):
        rc._run_sync(rc._t3_async("p", None, 1, None))


def test_t3_rate_limit_not_overwritten_by_later_result_error(monkeypatch):
    # pass-7: a RateLimitEvent('rejected') sets a 429 signal; a trailing is_error
    # ResultMessage with a different status must NOT clobber it (else the long
    # backpressure path is lost).
    pytest.importorskip("claude_agent_sdk")
    import claude_agent_sdk

    async def fake_query(prompt, options):
        yield RateLimitEvent("rejected")
        yield _result_message(api_error_status=500)

    monkeypatch.setattr(claude_agent_sdk, "query", fake_query)
    with pytest.raises(rc.RateLimitError):
        rc._run_sync(rc._t3_async("p", None, 1, None))


def test_complete_records_retries_on_failure(monkeypatch):
    # pass-7: the failure span records llm.retries too, matching the success path.
    monkeypatch.delenv("HCGRC_DISABLE_REASONING", raising=False)
    monkeypatch.setattr(rc.time, "sleep", lambda *_: None)
    ft = _FakeTracer()
    monkeypatch.setattr(rc, "_tracer", ft)

    def always_fail(*a, **k):
        raise ReasoningError("down")

    monkeypatch.setattr(rc, "_attempt", always_fail)
    with pytest.raises(ReasoningError):
        rc.complete(Tier.T2, "x")
    assert ft.span.attrs.get("llm.retries") == rc.MAX_RETRIES


def test_complete_json_records_parse_attempts_on_failure(monkeypatch):
    # pass-10: json.parse_attempts is recorded on the failure path too, mirroring the
    # success path (and complete()'s symmetric llm.retries).
    monkeypatch.delenv("HCGRC_DISABLE_REASONING", raising=False)
    ft = _FakeTracer()
    monkeypatch.setattr(rc, "_tracer", ft)
    monkeypatch.setattr(rc, "_attempt", lambda *a, **k: ("not json at all", {"model": "m"}))
    with pytest.raises(ReasoningError):
        rc.complete_json(Tier.T2, "x")
    assert ft.span.attrs.get("json.parse_attempts") == rc.MAX_RETRIES + 1


def test_complete_json_sets_session_id_on_span(monkeypatch):
    # pass-6: the complete_json parent span carries session.id, mirroring complete().
    monkeypatch.delenv("HCGRC_DISABLE_REASONING", raising=False)
    ft = _FakeTracer()
    monkeypatch.setattr(rc, "_tracer", ft)
    monkeypatch.setattr(rc, "complete", lambda *a, **k: '{"ok": 1}')
    assert rc.complete_json(Tier.T2, "x", run_id="run-7") == {"ok": 1}
    assert ft.span.attrs.get("session.id") == "run-7"
