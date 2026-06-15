"""
Platform configuration loader.

Single source of truth for reading configs/platform.yaml. Infrastructure
modules use this so host/port/uri parameters are never hardcoded — they
track the version-controlled config.
"""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml


def repo_root() -> Path:
    """Return the repository root (three levels up from this file)."""
    return Path(__file__).resolve().parents[2]


class ConfigError(ValueError):
    """Raised when configs/platform.yaml is malformed or missing required keys."""


# ── ADR-0002 data-sovereignty: the canonical loopback guard ───────────────────
# SCF-derived content (embeddings, traces, experiment metadata) must NEVER leave
# the compute node. This is the single shared validator used by EVERY infra module
# that takes a host/URI from config — Phoenix, Qdrant, MLflow — so the boundary is
# enforced identically everywhere instead of one guard per module (pass-5).
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def require_loopback(host: str, what: str) -> str:
    """Return host if it is loopback, else raise ConfigError. 0.0.0.0 is rejected:
    it binds all interfaces, exposing data off-box — exactly what ADR-0002 forbids."""
    if host not in LOOPBACK_HOSTS:
        raise ConfigError(
            f"{what} host {host!r} is not loopback. SCF-derived content must stay on "
            f"the compute node (ADR-0002). Use one of {sorted(LOOPBACK_HOSTS)}."
        )
    return host


def require_local_uri(uri: str, what: str) -> str:
    """Validate a backing-store URI is local (ADR-0002). A bare path or sqlite:///
    file is local; any networked scheme (http/https/postgresql/mysql/mssql) must
    point at a loopback host. Rejects remote tracking servers that would exfiltrate."""
    if uri.startswith("sqlite:") or "://" not in uri:
        return uri  # local sqlite file or a bare relative directory store
    host = (urlparse(uri).hostname or "").strip()
    # No host component (e.g. file:///path) is local; a host must be loopback.
    if host and host not in LOOPBACK_HOSTS:
        raise ConfigError(
            f"{what} URI host {host!r} is not loopback ({uri!r}). Experiment/tracking "
            f"data must stay on the compute node (ADR-0002)."
        )
    return uri


# Required structure (dotted paths). Validated at load so a silent typo or a
# dropped section fails loudly at startup rather than as a confusing KeyError deep
# in an infrastructure module (#171).
_REQUIRED_PATHS = (
    "observability.phoenix.port",
    "observability.phoenix.project_name",
    "observability.mlflow.tracking_uri",
    "vector_store.host",       # dereferenced by qdrant_setup (#207)
    "vector_store.http_port",
    "checkpointing.backend",   # drives PostgresSaver selection (#271)
    "checkpointing.database",
)


def _validate_config(cfg: Any, source: str) -> dict[str, Any]:
    if not isinstance(cfg, dict):
        raise ConfigError(f"{source}: top-level YAML must be a mapping, got {type(cfg).__name__}.")
    for path in _REQUIRED_PATHS:
        node: Any = cfg
        for key in path.split("."):
            if not isinstance(node, dict) or key not in node:
                raise ConfigError(f"{source}: missing required config key '{path}'.")
            node = node[key]
        # A key present but null (YAML `key:` with no value) is as broken as a
        # missing one — it sails through the presence check then blows up downstream
        # as a TypeError. Reject it here (pass-7).
        if node is None:
            raise ConfigError(f"{source}: required config key '{path}' is null.")

    # checkpointing.backend selects the checkpointer; an unrecognized value silently
    # falls through to the Postgres path. Validate the enum at load (pass-7).
    backend = cfg["checkpointing"]["backend"]
    if backend not in ("memory", "postgres"):
        raise ConfigError(
            f"{source}: checkpointing.backend must be 'memory' or 'postgres', got {backend!r}."
        )

    # ADR-0002 fail-fast: enforce loopback/local on every host/URI value at LOAD
    # time, not just at point-of-use, so a misconfigured platform.yaml is rejected
    # at startup rather than silently exfiltrating to a remote host (pass-5). These
    # are value checks; the loop above only checked key presence.
    require_loopback(str(cfg["vector_store"]["host"]), f"{source}: vector_store")
    require_local_uri(
        str(cfg["observability"]["mlflow"]["tracking_uri"]), f"{source}: observability.mlflow"
    )
    phoenix = cfg["observability"].get("phoenix", {})
    if isinstance(phoenix, dict) and "host" in phoenix:
        require_loopback(str(phoenix["host"]), f"{source}: observability.phoenix")
    checkpointing = cfg.get("checkpointing", {})
    if isinstance(checkpointing, dict) and "host" in checkpointing:
        require_loopback(str(checkpointing["host"]), f"{source}: checkpointing")
    return cfg


@functools.lru_cache(maxsize=1)
def load_platform_config() -> dict[str, Any]:
    """
    Load, validate, and cache configs/platform.yaml.

    Cached for the process lifetime — platform-scope config is stable within a
    run. Call load_platform_config.cache_clear() in tests that mutate the file.
    Raises ConfigError if required sections are missing.
    """
    config_path = repo_root() / "configs" / "platform.yaml"
    if not config_path.exists():
        raise FileNotFoundError(
            f"Platform config not found at {config_path}. "
            "Infrastructure modules require configs/platform.yaml."
        )
    with config_path.open("r", encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    return _validate_config(cfg, str(config_path))
