"""
platform.yaml schema validation (hardening pass 1, #171).
"""

from __future__ import annotations

import pytest

from src.infrastructure import config


def test_real_config_loads_and_validates():
    cfg = config.load_platform_config()
    assert cfg["observability"]["phoenix"]["port"]
    assert cfg["observability"]["mlflow"]["tracking_uri"]


def test_validate_rejects_non_mapping():
    with pytest.raises(config.ConfigError, match="mapping"):
        config._validate_config(["not", "a", "dict"], "test")


def test_validate_rejects_missing_required_key():
    with pytest.raises(config.ConfigError, match="missing required config key"):
        config._validate_config({"observability": {"phoenix": {}}}, "test")


# ── ADR-0002 loopback / local-URI enforcement (pass-5) ────────────────────────


def _valid_cfg() -> dict:
    """A minimal platform config satisfying every required path, all loopback."""
    return {
        "observability": {
            "phoenix": {"port": 6006, "project_name": "hc-grc", "host": "localhost"},
            "mlflow": {"tracking_uri": "sqlite:///mlflow.db"},
        },
        "vector_store": {"host": "localhost", "http_port": 6333},
        "checkpointing": {"backend": "postgres", "database": "hcgrc"},
    }


def test_valid_loopback_config_passes():
    assert config._validate_config(_valid_cfg(), "test")


@pytest.mark.parametrize("bad_host", ["0.0.0.0", "192.168.1.10", "qdrant.example.com"])
def test_validate_rejects_non_loopback_vector_store_host(bad_host):
    cfg = _valid_cfg()
    cfg["vector_store"]["host"] = bad_host
    with pytest.raises(config.ConfigError, match="not loopback"):
        config._validate_config(cfg, "test")


def test_validate_rejects_non_loopback_phoenix_host():
    cfg = _valid_cfg()
    cfg["observability"]["phoenix"]["host"] = "0.0.0.0"
    with pytest.raises(config.ConfigError, match="not loopback"):
        config._validate_config(cfg, "test")


@pytest.mark.parametrize("bad_uri", [
    "http://remote.example.com:5000",
    "https://mlflow.saas.io",
    "postgresql://db.example.com:5432/mlflow",
])
def test_validate_rejects_remote_mlflow_uri(bad_uri):
    cfg = _valid_cfg()
    cfg["observability"]["mlflow"]["tracking_uri"] = bad_uri
    with pytest.raises(config.ConfigError, match="not loopback"):
        config._validate_config(cfg, "test")


@pytest.mark.parametrize("ok_uri", [
    "sqlite:///mlflow.db",
    "mlruns",
    "http://localhost:5000",
    "postgresql://localhost:5432/mlflow",
])
def test_validate_accepts_local_mlflow_uri(ok_uri):
    cfg = _valid_cfg()
    cfg["observability"]["mlflow"]["tracking_uri"] = ok_uri
    assert config._validate_config(cfg, "test")


@pytest.mark.parametrize("host", sorted({"localhost", "127.0.0.1", "::1"}))
def test_require_loopback_accepts_loopback(host):
    assert config.require_loopback(host, "x") == host


@pytest.mark.parametrize("host", ["0.0.0.0", "10.0.0.5", "example.com"])
def test_require_loopback_rejects_remote(host):
    with pytest.raises(config.ConfigError, match="not loopback"):
        config.require_loopback(host, "x")


def test_validate_rejects_null_required_value():
    # pass-7: a key present but null sails through the presence check then TypeErrors
    # downstream — reject it at load.
    cfg = _valid_cfg()
    cfg["checkpointing"]["database"] = None
    with pytest.raises(config.ConfigError, match="is null"):
        config._validate_config(cfg, "test")


@pytest.mark.parametrize("backend", ["redis", "sqlite", "", "Postgres"])
def test_validate_rejects_unknown_checkpointing_backend(backend):
    cfg = _valid_cfg()
    cfg["checkpointing"]["backend"] = backend
    with pytest.raises(config.ConfigError, match="backend"):
        config._validate_config(cfg, "test")


@pytest.mark.parametrize("backend", ["memory", "postgres"])
def test_validate_accepts_known_checkpointing_backend(backend):
    cfg = _valid_cfg()
    cfg["checkpointing"]["backend"] = backend
    assert config._validate_config(cfg, "test")
