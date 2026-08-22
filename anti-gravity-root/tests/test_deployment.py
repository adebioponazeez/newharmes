"""Deployment artifacts sanity (Dockerfile, compose, env template, config)."""
from __future__ import annotations

import os
from pathlib import Path

from _util import raises
from engine.config import Config, ConfigError

ROOT = Path(__file__).resolve().parent.parent


def test_deployment_artifacts_exist():
    assert (ROOT / "Dockerfile").exists()
    assert (ROOT / "docker-compose.yml").exists()
    assert (ROOT / ".env.example").exists()
    docker = (ROOT / "Dockerfile").read_text()
    assert "python:3.12-slim" in docker
    assert "HEALTHCHECK" in docker and "/healthz" in docker
    compose = (ROOT / "docker-compose.yml").read_text()
    assert "service" in compose and "AG_CONTROL_TOKEN" in compose and "healthcheck" in compose


def test_config_defaults_and_validation():
    cfg = Config.load(env={})
    assert cfg.control_port == 8765
    assert cfg.control_token is None
    assert cfg.job_wall_ms == 1_200_000
    assert cfg.enforce_latency is True
    # invalid token rejected
    with raises(ConfigError, match="16"):
        Config.load(env={"AG_CONTROL_TOKEN": "short"})
    # bad int rejected
    with raises(ConfigError, match="numeric"):
        Config.load(env={"AG_CONTROL_PORT": "abc"})


def test_config_reads_llm_settings():
    cfg = Config.load(env={"AG_LLM_BASE_URL": "https://api.example.com/v1",
                           "AG_LLM_MODEL": "claude-x",
                           "AG_CONTROL_TOKEN": "x" * 32})
    assert cfg.llm_base_url == "https://api.example.com/v1"
    assert cfg.llm_model == "claude-x"
    assert cfg.control_token == "x" * 32


def test_prometheus_text_valid_shape():
    from observability.metrics import Metrics
    m = Metrics()
    m.inc("factory.jobs.merged")
    m.inc("kernel.syscalls.denied", label_key="x") if False else None
    m.observe("kernel.latency_ms", 12.5, labels={"latency_class": "SRT"})
    text = m.prometheus_text()
    assert "ag_factory_jobs_merged_total" in text
    assert "ag_kernel_latency_ms_count{latency_class=\"SRT\"}" in text
    assert 'quantile="0.95"' in text
    # every line parses as prometheus-ish
    for line in text.splitlines():
        if line.startswith("#"):
            continue
        assert " " in line or "{" in line
