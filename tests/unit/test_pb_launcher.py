"""Unit tests for pb_launcher, packaging namespace isolation, and CLI model dir."""

from __future__ import annotations

import importlib
import io
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.config import save_user_settings


def test_pb_launcher_does_not_shadow_pypa_packaging() -> None:
    import pb_launcher
    import pb_launcher._backend_runner as runner
    import pb_launcher.job_object as job_obj

    assert hasattr(pb_launcher, "__file__")
    assert hasattr(runner, "main")
    assert hasattr(job_obj, "WindowsJobObject")

    # If PyPA `packaging` is installed in the environment, it must not be shadowed
    # by the repo's `packaging/` build-scripts folder.
    try:
        pypa_pkg = importlib.import_module("packaging")
        pypa_ver = importlib.import_module("packaging.version")
    except ImportError:
        pytest.skip("PyPA packaging is not installed in this environment")

    repo_root = Path(__file__).resolve().parent.parent.parent
    assert Path(pypa_pkg.__file__).resolve().parent != (repo_root / "packaging").resolve()
    assert pypa_ver.Version("1.2.3") > pypa_ver.Version("1.0.0")


def test_stdin_shutdown_watcher_sets_server_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    import pb_launcher._backend_runner as runner

    fake_server = SimpleNamespace(should_exit=False)
    monkeypatch.setenv("PAPERBRIDGE_STDIN_SHUTDOWN", "1")
    monkeypatch.setattr(runner.sys, "stdin", io.StringIO(""))

    runner._start_stdin_shutdown_watcher(fake_server)  # type: ignore[arg-type]

    # Daemon thread reads EOF immediately and sets should_exit = True
    import time

    for _ in range(50):
        if fake_server.should_exit:
            break
        time.sleep(0.01)
    assert fake_server.should_exit is True


def test_stop_process_gracefully_closes_stdin_pipe() -> None:
    from pb_launcher import launcher_core

    closed = {"flag": False}

    class FakeStdin:
        def close(self) -> None:
            closed["flag"] = True

    class FakeProc:
        pid = 12345
        returncode = 0
        stdin = FakeStdin()

        def poll(self):
            return None

        def wait(self, timeout=None):
            return 0

        def terminate(self):
            raise AssertionError("terminate should not be called when stdin close succeeds")

    launcher_core._stop_process_gracefully(FakeProc(), "backend (uvicorn)", timeout_sec=1.0)  # type: ignore[arg-type]
    assert closed["flag"] is True


def test_paperbridge_cli_registry_uses_effective_models_dir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import scripts.paperbridge_cli as cli

    rt = tmp_path / "rt"
    custom_models = tmp_path / "custom_models"
    save_user_settings(rt, {"models_dir": str(custom_models)})
    monkeypatch.setenv("PAPERBRIDGE_RUNTIME_DIR", str(rt))
    monkeypatch.delenv("PAPERBRIDGE_MODELS_DIR", raising=False)

    cfg, reg = cli._registry()
    assert cfg.runtime_dir == rt.resolve()
    assert reg.managed_models_dir == custom_models.resolve()
