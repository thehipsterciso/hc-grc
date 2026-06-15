"""
Phoenix observability bootstrap for HC-GRC (roadmap Phase 0, deliverable #2).

ADR-0009: Phoenix is the local, self-hosted LLM-tracing stack (LangSmith was
disqualified as SaaS-only). The Phoenix server runs on the compute node and
agent LLM calls export OpenTelemetry traces to it.

Two responsibilities, deliberately separated:

  1. The SERVER is a long-lived process — run it via the `phoenix serve` CLI
     (see launch_server_command()) or the launchd plist in scripts/. It is NOT
     launched from inside the application process.

  2. INSTRUMENTATION is wired per-process via bootstrap_observability(), called
     once by each run entrypoint. It registers a global OTel tracer provider
     (BatchSpanProcessor — spans are buffered and exported in the background, so
     a momentary server outage drops spans rather than blocking or failing the
     run) pointed at the running server, and turns on the LangChain instrumentor.
     Because the provider is registered globally, the spans the reasoning_client
     emits for BOTH tiers — including Tier-3 (claude-agent-sdk), which LangChain
     instrumentation does not see — export to Phoenix too.

run_id propagation (ADR-0015 #79): wrap a run in run_trace_context(run_id) so
every span produced during the run carries the run_id as session.id + metadata,
cross-referencing MLflow / PostgresSaver / PROV-DM.
"""

from __future__ import annotations

import atexit
import logging
import os
import signal
import sys
import threading
from contextlib import contextmanager

from ..config import load_platform_config

_log = logging.getLogger(__name__)

# ADR-0002: traces carry SCF-derived content and must never leave the machine.
# The OTLP endpoint is required to be loopback. 0.0.0.0 is intentionally EXCLUDED
# — it binds all interfaces (exposing traces beyond the host), which is exactly the
# data-sovereignty exposure this guard exists to prevent (#241).
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _require_loopback(host: str, what: str) -> str:
    """Reject any non-loopback host. Used for BOTH the client export endpoint and
    every server-bind code path — the bind the Phoenix server listens on, not just
    the client export host, is the actual ADR-0002 sovereignty boundary (#283)."""
    if host not in _LOOPBACK_HOSTS:
        raise ValueError(
            f"Phoenix {what} host {host!r} is not loopback. Traces contain "
            "SCF-derived content and must stay on the compute node (ADR-0002). "
            f"Use one of {sorted(_LOOPBACK_HOSTS)}."
        )
    return host

# Cached registered provider — registration is idempotent within a process
# (repeat bootstrap calls return the same provider instead of double-registering
# the instrumentor, which would duplicate every span).
_PROVIDER = None


def _phoenix_cfg() -> dict:
    return load_platform_config()["observability"]["phoenix"]


def phoenix_base_url() -> str:
    """Return the Phoenix server base URL, e.g. http://localhost:6006."""
    cfg = _phoenix_cfg()
    return f"http://{cfg.get('host', 'localhost')}:{cfg.get('port', 6006)}"


def phoenix_endpoint() -> str:
    """Return the OTLP/HTTP traces endpoint the tracer provider exports to."""
    return f"{phoenix_base_url()}/v1/traces"


def launch_server_command() -> str:
    """Return the shell command that starts the persistent Phoenix server.

    Validates the bind host is loopback (#283): the server bind, not just the
    client export host, is what determines whether traces are reachable off-box.
    """
    cfg = _phoenix_cfg()
    host = _require_loopback(str(cfg.get("host", "localhost")), "server bind")
    return f"phoenix serve --host {host} --port {cfg.get('port', 6006)}"


def instrument_langchain(project_name: str | None = None):
    """
    Register a global OTel tracer provider pointed at the Phoenix server (using a
    background BatchSpanProcessor) and enable LangChain tracing for this process.

    Idempotent: the first call registers; subsequent calls return the cached
    provider without re-instrumenting (so spans are never duplicated).

    Returns the tracer provider.
    """
    global _PROVIDER
    if _PROVIDER is not None:
        return _PROVIDER

    from openinference.instrumentation.langchain import LangChainInstrumentor
    from opentelemetry import trace as _trace
    from phoenix.otel import register

    cfg = _phoenix_cfg()
    # ADR-0002 data sovereignty: refuse to export SCF-derived traces off-box.
    _require_loopback(str(cfg.get("host", "localhost")), "OTLP export")

    # Bound the OTLP/HTTP exporter so a downed Phoenix server cannot block process
    # teardown for the exporter's default 10s on the shutdown flush. The installed
    # OTel BatchProcessor.force_flush() ignores its timeout_millis argument, so the
    # only effective cap is at the exporter level (#277). Don't clobber an explicit
    # operator override.
    os.environ.setdefault("OTEL_EXPORTER_OTLP_TRACES_TIMEOUT", "2")

    provider = register(
        project_name=project_name or cfg.get("project_name", "hc-grc"),
        endpoint=phoenix_endpoint(),
        batch=True,                        # BatchSpanProcessor: buffer + async export
        set_global_tracer_provider=True,   # so reasoning_client spans export too
    )
    # set_tracer_provider can only succeed once per process; if a competing global
    # provider already won the race, register() still RETURNS the Phoenix provider
    # (so LangChain spans, passed it explicitly, still reach Phoenix) but the GLOBAL
    # provider is something else — and reasoning_client's module-level tracer resolves
    # through the global, so Tier-3 frontier spans (their ONLY record) would silently
    # vanish. Surface that collision instead of dropping them silently (#278).
    if _trace.get_tracer_provider() is not provider:
        _log.warning(
            "Phoenix did not become the global OTel tracer provider — a competing "
            "provider was registered first. Tier-3 reasoning_client spans will not "
            "reach Phoenix. Ensure bootstrap_observability() runs before any other "
            "OTel instrumentation."
        )
    LangChainInstrumentor().instrument(tracer_provider=provider, skip_dep_check=True)
    # Flush buffered spans at process exit so the BatchSpanProcessor does not drop
    # the tail of a run on a clean exit / SIGINT (#215). atexit does NOT run on
    # SIGTERM (launchd/kill/container-stop), so also install a SIGTERM handler that
    # flushes then exits — otherwise the tail of a killed run is silently lost
    # (#281). Both flushes are bounded by the exporter timeout set above (#277).
    if hasattr(provider, "force_flush"):
        atexit.register(provider.force_flush)
        _install_sigterm_flush(provider)
    _PROVIDER = provider
    return provider


def _install_sigterm_flush(provider) -> None:
    """Flush + shut down the span processor on SIGTERM before the process exits.

    Signal handlers can only be installed from the main thread; if we're not on it
    (e.g. instrumentation wired from a worker), skip silently — atexit still covers
    the clean-exit and SIGINT paths."""
    if threading.current_thread() is not threading.main_thread():
        return

    def _handler(_signum, _frame):
        try:
            provider.force_flush()
            if hasattr(provider, "shutdown"):
                provider.shutdown()
        finally:
            sys.exit(0)

    try:
        signal.signal(signal.SIGTERM, _handler)
    except (ValueError, OSError):  # pragma: no cover - non-main-thread / unsupported
        pass


def bootstrap_observability():
    """
    Idempotently wire tracing for the current process. Called once by each run
    entrypoint (graph runners). Degrades to a no-op — never raising — when tracing
    is disabled by config, switched off via HCGRC_DISABLE_TRACING, or the
    instrumentation stack cannot be initialized. Returns the provider or None.
    """
    if os.environ.get("HCGRC_DISABLE_TRACING", "").strip():
        return None
    try:
        cfg = _phoenix_cfg()
    except Exception:
        return None
    if not cfg.get("enabled", True):
        return None
    # Also point MLflow at the local store so experiment tracking is actually
    # configured in a run path (cross-store run_id correlation, #282). Best-effort.
    try:
        from ..tracking.mlflow_setup import configure_mlflow
        configure_mlflow()
    except Exception:
        pass
    try:
        return instrument_langchain()
    except Exception:
        # Missing deps, server unreachable at registration, etc. — tracing is
        # best-effort observability and must never block the research run.
        return None


@contextmanager
def run_trace_context(run_id: str | None):
    """
    Context manager that stamps run_id onto every span produced within it, for
    cross-store correlation. Sets it two ways so BOTH span sources pick it up:
    OpenInference using_attributes (LangChain auto-spans → session.id) AND OTel
    baggage `hcgrc.run_id`, which the reasoning_client seam reads as a fallback so
    its manual T2/T3 spans carry the run_id even when the caller didn't pass it
    explicitly (#239). No-op if run_id is None or the helpers are unavailable.
    """
    if not run_id:
        yield
        return
    from contextlib import ExitStack

    from opentelemetry import baggage, context

    with ExitStack() as stack:
        try:
            from openinference.instrumentation import using_attributes
            stack.enter_context(using_attributes(session_id=run_id, metadata={"run_id": run_id}))
        except Exception:
            pass
        token = context.attach(baggage.set_baggage("hcgrc.run_id", run_id))
        try:
            yield
        finally:
            context.detach(token)


if __name__ == "__main__":  # pragma: no cover - operational entrypoint
    print(f"Phoenix base URL:    {phoenix_base_url()}")
    print(f"OTLP traces endpoint: {phoenix_endpoint()}")
    print(f"Start the server with: {launch_server_command()}")
