"""
PostgresSaver configuration for HC-GRC.

LangGraph uses the checkpointer to persist graph state between turns,
enabling interrupt/resume across the operator approval gates.

Per ADR-0015 (#79): run_id propagates to PostgresSaver as thread_id.
Cross-store query procedure in RUNBOOK.md §5.

LOCAL-FIRST CONSTRAINT: PostgreSQL instance runs on-device.
No state leaves the machine. SaaS checkpointers are disqualified.

Connection config:
  Database: hcgrc
  Host: localhost (default)
  Port: 5432 (default)

For Phase 0 testing: use MemorySaver (no Postgres required).
For Phase 1+: use PostgresSaver with the connection string below.
"""

from __future__ import annotations

import atexit
import os
import re
import threading

from langgraph.checkpoint.memory import MemorySaver

# Arbitrary fixed key for the Postgres session advisory lock that serializes
# checkpoint schema migrations across concurrent initializers (get_checkpointer).
_MIGRATION_LOCK_KEY = 0x4843_4752  # "HCGR"

# Guards the process-local one-time-init bookkeeping below. The PG advisory lock
# serializes the DDL across PROCESSES, but the in-memory check-and-set guards
# (_atexit_registered, _INITIALIZED_CONN_STRS) are not atomic on their own — two
# threads calling get_checkpointer() concurrently could both pass the check and
# double-register the atexit handler / double-run setup(). This lock makes those
# check-and-set sequences atomic within the process (pass-5).
_init_lock = threading.Lock()

# Pools opened by get_checkpointer, closed once at process exit. A single atexit
# handler closes them all — registering one per call would accumulate handlers
# across repeated get_checkpointer() calls (#249).
_OPEN_POOLS: list = []
_atexit_registered = False

# conn_strs whose schema bootstrap (advisory lock + setup() DDL + migration SELECT)
# has already run in this process. setup() is idempotent but not free — re-running
# it on every get_checkpointer() call takes a global advisory lock and replays the
# migration version query at each run start. Bootstrap once per process per schema;
# the advisory lock still guards the first-time cross-process migration race (#276).
_INITIALIZED_CONN_STRS: set[str] = set()


# Strips `://user:password@` (URI userinfo) from any URI-like substring. Allows '/'
# inside the userinfo so a password containing '/' is still redacted; only '@' (the
# userinfo terminator) and whitespace bound the match (pass-10 + its review).
_CREDS_RE = re.compile(r"://[^@\s]+@")


def _redact_creds(text: str, conn_str: str = "") -> str:
    """Remove credentials a backend exception (e.g. psycopg OperationalError) may
    embed in its message text. Two layers: an exact replacement of the known
    conn_str (precise, handles any password characters incl. spaces), then a generic
    URI-userinfo strip as a backstop for any other URI in the text."""
    if conn_str:
        text = text.replace(conn_str, _sanitize_conn_str(conn_str))
    return _CREDS_RE.sub("://", text)


def _sanitize_conn_str(conn_str: str) -> str:
    """Return scheme://host:port/db with any user:password userinfo stripped, so a
    connection string carrying credentials is never surfaced in an error message —
    the conn_str is documented "never logged" (pass-10). IPv6 hosts are re-bracketed."""
    from urllib.parse import urlsplit
    try:
        u = urlsplit(conn_str)
        host = u.hostname or ""
        if ":" in host:  # IPv6 literal — urlsplit drops the brackets; restore them
            host = f"[{host}]"
        netloc = f"{host}:{u.port}" if u.port else host
        return f"{u.scheme}://{netloc}{u.path}" if u.scheme else "<postgres>"
    except Exception:
        return "<postgres>"


def _safe_close(pool) -> None:
    """Close one pool, swallowing errors so a single failing close() does not abort
    cleanup of the remaining pools at interpreter exit (pass-6). close() ultimately
    calls a C finish() that can raise."""
    try:
        pool.close()
    except Exception:
        pass


def _register_pool_cleanup(pool) -> None:
    global _atexit_registered
    with _init_lock:
        _OPEN_POOLS.append(pool)
        if not _atexit_registered:
            atexit.register(lambda: [_safe_close(p) for p in _OPEN_POOLS])
            _atexit_registered = True

# ── Connection string ─────────────────────────────────────────────────────────

def get_postgres_connection_string() -> str:
    """
    Return the PostgreSQL connection string.

    Precedence: HCGRC_POSTGRES_URL env var → the checkpointing.{host,port,database}
    section of platform.yaml → localhost default. This makes the platform.yaml
    checkpointing config live instead of dead (#225). Never logged, never committed.

    ADR-0002: the resolved URI MUST point at a loopback host — graph state holds the
    full corpus analysis / hypotheses / gate decisions and must not leave the box.
    The env-var path bypasses config-load validation, so it is guarded here too
    (point-of-use defense-in-depth, mirroring Qdrant/MLflow) (pass-6).
    """
    from .infrastructure.config import require_local_uri

    env_url = os.environ.get("HCGRC_POSTGRES_URL")
    if env_url:
        return require_local_uri(env_url, "checkpointing (HCGRC_POSTGRES_URL)")
    try:
        from .infrastructure.config import load_platform_config
        cp = load_platform_config().get("checkpointing", {}) or {}
        host = cp.get("host", "localhost")
        port = cp.get("port", 5432)
        database = cp.get("database", "hcgrc")
        url = f"postgresql://{host}:{port}/{database}"
    except Exception:
        return "postgresql://localhost:5432/hcgrc"
    # Validate OUTSIDE the try so a non-loopback host raises rather than being
    # masked by the localhost fallback.
    return require_local_uri(url, "checkpointing")


def configured_checkpointer():
    """
    Return the checkpointer the platform config asks for: MemorySaver when
    checkpointing.backend == 'memory', else the pooled PostgresSaver (#226).
    Runners use this as the default instead of hardcoding in-memory.
    """
    backend = "postgres"
    try:
        from .infrastructure.config import load_platform_config
        backend = (load_platform_config().get("checkpointing", {}) or {}).get("backend", "postgres")
    except Exception:
        backend = "postgres"
    return get_checkpointer(use_memory=(backend == "memory"))


# ── Checkpointer factory ──────────────────────────────────────────────────────

def get_checkpointer(use_memory: bool = False):
    """
    Return a configured checkpointer.

    Args:
        use_memory: If True, return MemorySaver (Phase 0 testing, no Postgres needed).
                    If False, return PostgresSaver (Phase 1+ production).

    Returns:
        MemorySaver | PostgresSaver
    """
    if use_memory:
        return MemorySaver()

    try:
        from langgraph.checkpoint.postgres import PostgresSaver
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool
    except ImportError as e:
        raise ImportError(
            "langgraph-checkpoint-postgres and psycopg[pool] are required for PostgresSaver. "
            "Run: pip install 'langgraph-checkpoint-postgres' 'psycopg[binary,pool]'"
        ) from e

    conn_str = get_postgres_connection_string()
    try:
        # A single raw Connection has no recovery: when the Postgres backend goes
        # away (node sleep/restart, idle timeout, network blip) the cached
        # connection is permanently broken and every subsequent checkpoint op
        # raises — silent loss of durability exactly during interrupt/resume across
        # the approval gates. Use a self-healing ConnectionPool instead: it runs a
        # liveness check on checkout and discards/replaces dead connections.
        # PostgresSaver natively accepts a ConnectionPool. (Hardening pass 1, #4.)
        pool = ConnectionPool(
            conn_str,
            min_size=1,
            max_size=8,
            kwargs={
                "autocommit": True,
                "prepare_threshold": 0,
                "row_factory": dict_row,
            },
            check=ConnectionPool.check_connection,
            open=True,
        )
        # PostgresSaver does not own the pool, so close it cleanly at process exit
        # (otherwise the pool's worker thread cannot be joined during interpreter
        # finalization, raising a noisy PythonFinalizationError). A single shared
        # atexit handler closes all pools — no per-call accumulation (#249).
        _register_pool_cleanup(pool)
        # Serialize schema migrations across processes with a session advisory
        # lock (pass-1 #33). The lock and the migration DDL MUST run on the SAME
        # connection — pg_advisory_lock is session-scoped, and a pool-backed
        # PostgresSaver.setup() would check out a *different* connection for the
        # DDL, leaving the lock ineffective (pass-3 #2). So run setup() through a
        # saver bound to the single locked connection, then return the pool-backed
        # saver for normal operation.
        # Bootstrap the schema once per process per conn_str. setup() is idempotent
        # but a redundant advisory lock + migration SELECT on every run start is
        # wasteful; the lock still protects the first-time cross-process race (#276).
        # _init_lock makes the in-process check-and-set atomic so concurrent threads
        # don't both run setup() (pass-5); the held lock also serializes the DDL,
        # which is fine — it runs at most once per conn_str per process.
        with _init_lock:
            if conn_str not in _INITIALIZED_CONN_STRS:
                with pool.connection() as conn:
                    conn.execute("SELECT pg_advisory_lock(%s)", (_MIGRATION_LOCK_KEY,))
                    try:
                        PostgresSaver(conn).setup()  # DDL on the locked connection
                    finally:
                        # Best-effort unlock: if this raised it would MASK a setup()
                        # exception (the one worth surfacing). The advisory lock is
                        # session-scoped and auto-releases when the connection returns
                        # to the pool, so swallowing here is safe (pass-7).
                        try:
                            conn.execute("SELECT pg_advisory_unlock(%s)", (_MIGRATION_LOCK_KEY,))
                        except Exception:
                            pass
                _INITIALIZED_CONN_STRS.add(conn_str)
        return PostgresSaver(pool)
    except Exception as e:
        # Redact credentials from BOTH the conn_str and the backend exception text
        # (psycopg/psycopg_pool can embed the full URI with user:password in their
        # own messages), and raise `from None` so the original exception's text is
        # not re-exposed through the __cause__ chain (pass-10 + its review).
        raise RuntimeError(
            f"PostgresSaver connection failed. Is Postgres running on "
            f"{_sanitize_conn_str(conn_str)}? Error: {_redact_creds(str(e), conn_str)}\n"
            "For Phase 0 testing without Postgres, use get_checkpointer(use_memory=True)."
        ) from None
