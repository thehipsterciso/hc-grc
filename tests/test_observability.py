"""
Tests for the Phoenix/OpenTelemetry bootstrap (ADR-0009).

Offline-safe: these never register a real global tracer provider (that would
mutate process-global OTel state for the rest of the suite). They exercise the
guards, the idempotency cache, and the run_id context manager.
"""

from __future__ import annotations

import pytest

import src.infrastructure.observability.phoenix_setup as ps


def test_bootstrap_noop_when_disabled(monkeypatch):
    monkeypatch.setenv("HCGRC_DISABLE_TRACING", "1")
    assert ps.bootstrap_observability() is None


def test_bootstrap_returns_none_when_cfg_raises(monkeypatch):
    # pass-6: documented graceful degradation — a broken config must yield None,
    # never raise out of the run entrypoint.
    monkeypatch.delenv("HCGRC_DISABLE_TRACING", raising=False)
    monkeypatch.setattr(ps, "_PROVIDER", None)

    def boom():
        raise RuntimeError("bad config")

    monkeypatch.setattr(ps, "_phoenix_cfg", boom)
    assert ps.bootstrap_observability() is None


def test_bootstrap_returns_none_when_instrument_raises(monkeypatch):
    # pass-6: a failure inside instrument_langchain (missing deps, server down at
    # registration) must degrade to None, not propagate.
    monkeypatch.delenv("HCGRC_DISABLE_TRACING", raising=False)
    monkeypatch.setattr(ps, "_PROVIDER", None)
    monkeypatch.setattr(ps, "_phoenix_cfg",
                        lambda: {"enabled": True, "host": "localhost", "port": 6006})

    def boom():
        raise RuntimeError("instrument failed")

    monkeypatch.setattr(ps, "instrument_langchain", boom)
    assert ps.bootstrap_observability() is None


def test_bootstrap_noop_when_cfg_disabled(monkeypatch):
    monkeypatch.delenv("HCGRC_DISABLE_TRACING", raising=False)
    monkeypatch.setattr(ps, "_PROVIDER", None)
    monkeypatch.setattr(ps, "_phoenix_cfg", lambda: {"enabled": False})
    assert ps.bootstrap_observability() is None


def test_instrument_is_idempotent(monkeypatch):
    # With a provider already cached, instrument_langchain must return it without
    # re-registering / re-instrumenting (which would duplicate every span).
    monkeypatch.delenv("HCGRC_DISABLE_TRACING", raising=False)
    sentinel = object()
    monkeypatch.setattr(ps, "_PROVIDER", sentinel)
    assert ps.instrument_langchain() is sentinel
    assert ps.bootstrap_observability() is sentinel


def test_run_trace_context_is_a_safe_noop_without_run_id():
    with ps.run_trace_context(None):
        pass


def test_run_trace_context_stamps_run_id():
    # Should not raise whether or not the OpenInference helper is importable.
    with ps.run_trace_context("run-z"):
        pass


# ── ADR-0002 loopback guard on the server bind (pass-5 #283) ───────────────────


def test_launch_server_command_rejects_non_loopback(monkeypatch):
    from src.infrastructure import config
    monkeypatch.setattr(ps, "_phoenix_cfg", lambda: {"host": "0.0.0.0", "port": 6006})
    with pytest.raises(config.ConfigError, match="not loopback"):
        ps.launch_server_command()


def test_launch_server_command_accepts_loopback(monkeypatch):
    monkeypatch.setattr(ps, "_phoenix_cfg", lambda: {"host": "127.0.0.1", "port": 6006})
    assert "127.0.0.1" in ps.launch_server_command()


# ── SIGTERM flush handler (pass-5 #281) ───────────────────────────────────────


def test_install_sigterm_flush_skips_on_non_main_thread(monkeypatch):
    import signal
    import threading
    calls = []
    monkeypatch.setattr(signal, "signal", lambda *a: calls.append(a))
    monkeypatch.setattr(threading, "current_thread", lambda: object())  # not main
    ps._install_sigterm_flush(object())
    assert calls == []  # no handler installed off the main thread


def test_install_sigterm_flush_registers_on_main_thread(monkeypatch):
    import signal
    captured = {}
    monkeypatch.setattr(signal, "signal",
                        lambda signum, handler: captured.update(signum=signum, handler=handler))

    class _P:
        def force_flush(self):
            pass

    ps._install_sigterm_flush(_P())
    assert captured["signum"] == signal.SIGTERM
    assert callable(captured["handler"])


# ── global tracer-provider collision warning (pass-5 #278) ─────────────────────


def test_instrument_langchain_warns_on_competing_provider(monkeypatch, caplog):
    import logging

    pytest.importorskip("phoenix.otel")
    pytest.importorskip("openinference.instrumentation.langchain")
    monkeypatch.delenv("HCGRC_DISABLE_TRACING", raising=False)
    monkeypatch.setattr(ps, "_PROVIDER", None)
    monkeypatch.setattr(ps, "_phoenix_cfg",
                        lambda: {"host": "localhost", "port": 6006, "project_name": "t"})

    class _Prov:  # no force_flush attr -> skips atexit/sigterm registration
        pass

    provider = _Prov()
    competing = object()

    import phoenix.otel as po
    monkeypatch.setattr(po, "register", lambda **k: provider)

    import openinference.instrumentation.langchain as oil

    class _Instr:
        def instrument(self, **k):
            pass

    monkeypatch.setattr(oil, "LangChainInstrumentor", lambda: _Instr())

    from opentelemetry import trace as ot
    monkeypatch.setattr(ot, "get_tracer_provider", lambda: competing)

    with caplog.at_level(logging.WARNING):
        result = ps.instrument_langchain()
    assert result is provider
    assert any("did not become the global" in r.message for r in caplog.records)
