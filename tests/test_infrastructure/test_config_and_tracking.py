"""
Infrastructure config + MLflow URI resolution tests.

Guarded with importorskip so they no-op in the lean CI environment (which does
not install pyyaml/mlflow — Phase 0 CI runs the structural suite only). They run
under the full local venv on the compute node.
"""

from __future__ import annotations

import pytest

pytest.importorskip("yaml")

from src.infrastructure.config import load_platform_config, repo_root  # noqa: E402


def test_platform_config_loads():
    cfg = load_platform_config()
    assert cfg["platform"]["name"] == "hc-grc"
    assert "observability" in cfg


def test_repo_root_points_at_repo():
    assert (repo_root() / "configs" / "platform.yaml").exists()


def test_mlflow_tracking_uri_resolves_sqlite_to_absolute():
    pytest.importorskip("mlflow")
    from src.infrastructure.tracking.mlflow_setup import get_tracking_uri

    uri = get_tracking_uri()
    # Default config uses a relative sqlite path; it must resolve to an absolute
    # sqlite URI rooted at the repo so the store is CWD-independent.
    assert uri.startswith("sqlite:////"), uri
    assert str(repo_root()) in uri


def test_phoenix_endpoint_matches_config():
    from src.infrastructure.observability.phoenix_setup import (
        phoenix_base_url,
        phoenix_endpoint,
    )

    cfg = load_platform_config()["observability"]["phoenix"]
    expected = f"http://{cfg['host']}:{cfg['port']}"
    assert phoenix_base_url() == expected
    assert phoenix_endpoint() == f"{expected}/v1/traces"


def test_qdrant_url_and_expected_collections():
    from src.infrastructure.vector_store import expected_collections, qdrant_url

    cfg = load_platform_config()["vector_store"]
    assert qdrant_url() == f"http://{cfg['host']}:{cfg['http_port']}"
    cols = expected_collections()
    assert "hcgrc_controls" in cols
    assert "hcgrc_mappings" in cols


# ── ADR-0002 runtime loopback guards (pass-5) ─────────────────────────────────


def test_get_qdrant_client_rejects_non_loopback_host(monkeypatch):
    # The guard must fire BEFORE importing qdrant_client, so this passes even if the
    # package is absent. A non-loopback Qdrant host is an ADR-0002 violation.
    from src.infrastructure import config
    from src.infrastructure.vector_store import qdrant_setup

    monkeypatch.setattr(qdrant_setup, "_cfg", lambda: {"host": "0.0.0.0", "http_port": 6333})
    with pytest.raises(config.ConfigError, match="not loopback"):
        qdrant_setup.get_qdrant_client()


def test_phoenix_endpoint_rejects_non_loopback_host(monkeypatch):
    from src.infrastructure import config
    from src.infrastructure.observability import phoenix_setup as ps

    monkeypatch.setattr(ps, "_phoenix_cfg", lambda: {"host": "0.0.0.0", "port": 6006})
    with pytest.raises(config.ConfigError, match="not loopback"):
        ps.phoenix_endpoint()


def test_configure_mlflow_rejects_remote_uri(monkeypatch):
    pytest.importorskip("mlflow")
    from src.infrastructure import config
    from src.infrastructure.tracking import mlflow_setup

    monkeypatch.setattr(mlflow_setup, "get_tracking_uri", lambda: "http://remote.example.com:5000")
    with pytest.raises(config.ConfigError, match="not loopback"):
        mlflow_setup.configure_mlflow()
