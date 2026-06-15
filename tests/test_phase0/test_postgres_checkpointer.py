"""
Checkpointer factory tests (hardening pass 1, #161).

MemorySaver is always exercised. The PostgresSaver path (self-healing pool) is
exercised and round-tripped against real Postgres. In CI a Postgres service
container is provisioned (see .github/workflows/test.yml), so these run there too;
locally they skip only when no database is reachable (#260).
"""

from __future__ import annotations

import os

import pytest
from langgraph.checkpoint.memory import MemorySaver

from src.checkpointer import get_checkpointer, get_postgres_connection_string
from src.state import initial_state

# GitHub Actions sets GITHUB_ACTIONS=true. In CI the durability/recovery invariant
# MUST be exercised, not silently skipped — a plain skipif on a DB-less runner left
# the cross-boundary recovery contract unverified exactly where regressions land
# (#260). Locally (no CI), missing Postgres still skips so contributors without a
# database can run the rest of the suite.
_IN_CI = os.environ.get("GITHUB_ACTIONS", "").lower() == "true"


def test_memory_checkpointer():
    cp = get_checkpointer(use_memory=True)
    assert isinstance(cp, MemorySaver)


def _postgres_reachable() -> bool:
    try:
        import psycopg
        with psycopg.connect(get_postgres_connection_string(), connect_timeout=2):
            return True
    except Exception:
        return False


def _require_postgres() -> None:
    """Skip locally when Postgres is absent, but FAIL in CI — the durability
    invariant must never silently skip on the runner where regressions slip in.

    Evaluated at call time (in the test body), not at import time like a skipif
    decorator, so a service container that finishes coming up just after collection
    is still picked up (#260)."""
    if _postgres_reachable():
        return
    if _IN_CI:
        pytest.fail(
            "Postgres is unreachable in CI — the checkpointer durability/recovery "
            "tests must run here (provision the service container and set "
            "HCGRC_POSTGRES_URL). The cross-boundary recovery invariant must not "
            "silently skip in CI (#260)."
        )
    pytest.skip("Postgres not reachable (local run without a database)")


def test_postgres_checkpointer_round_trips():
    _require_postgres()
    from langgraph.checkpoint.postgres import PostgresSaver

    cp = get_checkpointer(use_memory=False)
    assert isinstance(cp, PostgresSaver)
    cfg = {"configurable": {"thread_id": "test-cp-roundtrip", "checkpoint_ns": ""}}
    # list() must succeed against the pooled connection (no error == healthy pool).
    assert isinstance(list(cp.list(cfg)), list)


def test_checkpoint_recovers_across_a_fresh_checkpointer():
    # Durability across a process/connection boundary (#224): write a checkpoint
    # with one checkpointer/pool, then read it back through a SEPARATE checkpointer
    # (new pool) — simulating a process restart resuming a parked run.
    _require_postgres()
    from src.graph import build_graph

    run_id = "test-cp-recovery"
    cfg = {"configurable": {"thread_id": run_id}}

    cp_write = get_checkpointer(use_memory=False)
    build_graph(checkpointer=cp_write).invoke(initial_state(run_id=run_id), config=cfg)

    cp_read = get_checkpointer(use_memory=False)  # fresh pool / different connections
    recovered = build_graph(checkpointer=cp_read).get_state(cfg)
    assert recovered.values.get("run_id") == run_id
    assert recovered.next  # still parked at the Gate 1 interrupt


def test_get_checkpointer_runs_setup_once_per_conn_str(monkeypatch):
    # #276 (pass-5): setup() must run once per process per conn_str, not on every
    # get_checkpointer() call. Counts real setup() invocations across two calls.
    _require_postgres()
    from langgraph.checkpoint.postgres import PostgresSaver

    import src.checkpointer as cp_mod

    cp_mod._INITIALIZED_CONN_STRS.clear()
    calls = {"n": 0}
    orig = PostgresSaver.setup

    def counting(self):
        calls["n"] += 1
        return orig(self)

    monkeypatch.setattr(PostgresSaver, "setup", counting)
    get_checkpointer(use_memory=False)
    get_checkpointer(use_memory=False)
    assert calls["n"] == 1  # second call hits the _INITIALIZED_CONN_STRS guard


def test_get_checkpointer_raises_helpful_error_on_connection_failure(monkeypatch):
    # The error path (lines wrapping ConnectionPool/setup) must surface the
    # operator-facing RuntimeError with the "is Postgres running" guidance. Mocks
    # ConnectionPool so it needs no real database.
    import psycopg_pool

    def boom(*a, **k):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(psycopg_pool, "ConnectionPool", boom)
    with pytest.raises(RuntimeError, match="PostgresSaver connection failed"):
        get_checkpointer(use_memory=False)


def test_connection_error_does_not_leak_credentials(monkeypatch):
    # pass-10: the conn_str is documented "never logged" — a connection error must
    # not surface user:password from HCGRC_POSTGRES_URL, only host:port/db.
    import psycopg_pool

    url = "postgresql://hcgrc_agent:s3cretpw@localhost:5432/hcgrc"
    monkeypatch.setenv("HCGRC_POSTGRES_URL", url)

    def boom(*a, **k):
        # Mimic psycopg: the backend exception text itself embeds the full URI with
        # credentials — the fix must redact that too, and the __cause__ chain must
        # not re-expose it.
        raise RuntimeError(f"could not connect: connection string: {url} — FATAL")

    monkeypatch.setattr(psycopg_pool, "ConnectionPool", boom)
    with pytest.raises(RuntimeError) as ei:
        get_checkpointer(use_memory=False)
    raised = ei.value
    msg = str(raised)
    assert "s3cretpw" not in msg          # password not leaked from conn_str or {e}
    assert "hcgrc_agent" not in msg       # username not leaked
    assert "localhost:5432" in msg        # host:port still surfaced for diagnosis
    # `from None` => __cause__ is None and the context is suppressed, so the
    # original credentialed exception text is not printed in the traceback chain.
    assert raised.__cause__ is None
    assert raised.__suppress_context__ is True


def test_sanitize_conn_str_strips_credentials():
    import src.checkpointer as cp_mod
    out = cp_mod._sanitize_conn_str("postgresql://u:p@localhost:5432/hcgrc")
    assert out == "postgresql://localhost:5432/hcgrc"
    assert "u:p" not in out


def test_sanitize_conn_str_handles_ipv6():
    import src.checkpointer as cp_mod
    out = cp_mod._sanitize_conn_str("postgresql://u:p@[::1]:5432/hcgrc")
    assert out == "postgresql://[::1]:5432/hcgrc"
    assert "u:p" not in out


@pytest.mark.parametrize("pw", ["s3cretpw", "pa/ss/word", "pass word", "p@ss-tricky"])
def test_redact_creds_strips_passwords_with_special_chars(pw):
    # review of pass-10: a password containing '/', a space, or '@' must still be
    # redacted from arbitrary exception text. Exact conn_str replacement (handles any
    # characters) + the URI-userinfo regex backstop cover these. The security
    # property is "no credentials leak"; for a malformed URI the redaction may fall
    # back to a coarse placeholder (still safe), so we don't assert the host survives.
    import src.checkpointer as cp_mod
    conn = f"postgresql://hcgrc_agent:{pw}@localhost:5432/hcgrc"
    text = f"could not connect: connection string: {conn} FATAL"
    out = cp_mod._redact_creds(text, conn)
    assert pw not in out
    assert "hcgrc_agent" not in out


def test_connection_string_rejects_remote_env_url(monkeypatch):
    # #6/#11 (pass-6): HCGRC_POSTGRES_URL bypasses config-load validation, so a
    # remote host must be rejected at the point of use (ADR-0002).
    from src.infrastructure import config
    monkeypatch.setenv("HCGRC_POSTGRES_URL", "postgresql://remote.example.com:5432/hcgrc")
    with pytest.raises(config.ConfigError, match="not loopback"):
        get_postgres_connection_string()


def test_connection_string_accepts_loopback_env_url(monkeypatch):
    monkeypatch.setenv("HCGRC_POSTGRES_URL", "postgresql://localhost:5432/hcgrc")
    assert get_postgres_connection_string() == "postgresql://localhost:5432/hcgrc"


def test_safe_close_swallows_errors_and_continues():
    # #3 (pass-6): one pool whose close() raises must not abort cleanup of the rest.
    import src.checkpointer as cp_mod
    closed = []

    class _Pool:
        def __init__(self, bad):
            self.bad = bad

        def close(self):
            if self.bad:
                raise RuntimeError("close boom")
            closed.append(self)

    pools = [_Pool(bad=True), _Pool(bad=False)]
    # Mirror the registered atexit handler; the good pool must still be closed.
    [cp_mod._safe_close(p) for p in pools]
    assert len(closed) == 1


def test_get_checkpointer_setup_once_under_concurrency(monkeypatch):
    # #8 (pass-6): _init_lock must make setup() run exactly once even when many
    # threads call get_checkpointer() simultaneously.
    _require_postgres()
    import threading

    from langgraph.checkpoint.postgres import PostgresSaver

    import src.checkpointer as cp_mod

    cp_mod._INITIALIZED_CONN_STRS.clear()
    calls = {"n": 0}
    count_lock = threading.Lock()
    orig = PostgresSaver.setup

    def counting(self):
        with count_lock:
            calls["n"] += 1
        return orig(self)

    monkeypatch.setattr(PostgresSaver, "setup", counting)
    barrier = threading.Barrier(5)
    results = []

    def worker():
        barrier.wait()  # release all threads at once
        results.append(get_checkpointer(use_memory=False))

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert calls["n"] == 1  # setup ran exactly once despite 5 concurrent callers
    assert len(results) == 5
