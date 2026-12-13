"""Unit tests for configurable inference timeout (PAPERBRIDGE_INFERENCE_TIMEOUT_SEC)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

import backend.jobs.manager as manager_mod
from backend.config import AppConfig, load_inference_timeout_sec
from backend.domain.models import TranslationJobConfig
from backend.jobs.manager import JobManager
from backend.translation.adapters.llama_cpp_adapter import LlamaCppPlamoAdapter


@pytest.mark.unit
def test_load_inference_timeout_sec_unset_returns_default(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.delenv("PAPERBRIDGE_INFERENCE_TIMEOUT_SEC", raising=False)
    with caplog.at_level(logging.WARNING, logger="backend.config"):
        val = load_inference_timeout_sec()
    assert val == 1800.0
    assert caplog.records == []


@pytest.mark.unit
@pytest.mark.parametrize(
    ("raw_val", "expected"),
    [
        ("2400", 2400.0),
        (" 2400 ", 2400.0),
        ("1e3", 1000.0),
        ("0.001", 0.001),
        ("1e9", 1e9),
    ],
)
def test_load_inference_timeout_sec_valid_value(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    raw_val: str,
    expected: float,
) -> None:
    with caplog.at_level(logging.WARNING, logger="backend.config"):
        assert load_inference_timeout_sec(raw_val) == expected
        monkeypatch.setenv("PAPERBRIDGE_INFERENCE_TIMEOUT_SEC", raw_val)
        assert load_inference_timeout_sec() == expected
    assert caplog.records == []


@pytest.mark.unit
@pytest.mark.parametrize("raw_val", ["", "   ", "\t\n"])
def test_load_inference_timeout_sec_blank_returns_default_without_warning(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    raw_val: str,
) -> None:
    monkeypatch.setenv("PAPERBRIDGE_INFERENCE_TIMEOUT_SEC", raw_val)
    with caplog.at_level(logging.WARNING, logger="backend.config"):
        assert load_inference_timeout_sec(raw_val) == 1800.0
        assert load_inference_timeout_sec() == 1800.0
    assert caplog.records == []


@pytest.mark.unit
@pytest.mark.parametrize("raw_val", ["abc", "0", "-5", "nan", "inf", "-inf"])
def test_load_inference_timeout_sec_invalid_values_warn_and_fallback(
    caplog: pytest.LogCaptureFixture,
    raw_val: str,
) -> None:
    with caplog.at_level(logging.WARNING, logger="backend.config"):
        val = load_inference_timeout_sec(raw_val)
    assert val == 1800.0
    assert any(r.levelno == logging.WARNING for r in caplog.records)


@pytest.mark.unit
def test_app_config_reflects_inference_timeout_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("PAPERBRIDGE_INFERENCE_TIMEOUT_SEC", raising=False)
    default_cfg = AppConfig(runtime_dir=tmp_path / "rt_default")
    assert default_cfg.inference_timeout_sec == 1800.0

    monkeypatch.setenv("PAPERBRIDGE_INFERENCE_TIMEOUT_SEC", "2400")
    custom_cfg = AppConfig(runtime_dir=tmp_path / "rt_custom")
    assert custom_cfg.inference_timeout_sec == 2400.0


@pytest.mark.unit
def test_llama_cpp_adapter_client_timeout_uses_read_timeout_and_caps_connect(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    cfg = AppConfig(runtime_dir=tmp_path / "rt_adapter")
    adapter = LlamaCppPlamoAdapter(config=cfg, timeout_sec=1800.0)
    client = adapter._get_client()
    try:
        assert client.timeout.read == 1800.0
        assert client.timeout.connect is not None
        assert client.timeout.connect <= 10.0
        assert client.timeout.connect == 10.0
        assert client.timeout.write is not None
        assert client.timeout.write <= 60.0
        assert client.timeout.write == 60.0
        assert client.timeout.pool is not None
        assert client.timeout.pool <= 10.0
        assert client.timeout.pool == 10.0
    finally:
        client.close()

    probe_adapter = LlamaCppPlamoAdapter(config=cfg, timeout_sec=2.0)
    probe_client = probe_adapter._get_client()
    try:
        assert probe_client.timeout.read == 2.0
        assert probe_client.timeout.connect == 2.0
        assert probe_client.timeout.write == 2.0
        assert probe_client.timeout.pool == 2.0
    finally:
        probe_client.close()


@pytest.mark.unit
def test_job_manager_passes_inference_timeout_to_adapter(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("PAPERBRIDGE_INFERENCE_TIMEOUT_SEC", "2400")
    cfg = AppConfig(runtime_dir=tmp_path / "rt_mgr")
    manager = JobManager(config=cfg)

    captured_kwargs: dict[str, Any] = {}
    sentinel = object()

    def fake_adapter_factory(**kwargs: Any) -> Any:
        captured_kwargs.update(kwargs)
        return sentinel

    monkeypatch.setattr(manager_mod, "LlamaCppPlamoAdapter", fake_adapter_factory)

    resolved = manager._resolve_translator(TranslationJobConfig(use_mock_translator=False))
    assert resolved is sentinel
    assert captured_kwargs["timeout_sec"] == 2400.0
