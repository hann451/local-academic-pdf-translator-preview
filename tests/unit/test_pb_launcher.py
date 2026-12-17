"""Unit tests for pb_launcher, packaging namespace isolation, and CLI model dir."""

from __future__ import annotations

import importlib
import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any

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


def test_write_and_read_startup_progress_file_compat(tmp_path: Path) -> None:
    import json
    from datetime import datetime, timedelta, timezone

    from pb_launcher.startup_progress import (
        STARTUP_PROGRESS_FILENAME,
        format_elapsed_ja,
        read_recent_starting_progress,
        write_startup_progress_file,
    )

    progress_path = tmp_path / STARTUP_PROGRESS_FILENAME
    assert format_elapsed_ja(5.9) == "経過時間: 5秒"
    assert format_elapsed_ja(65.0) == "経過時間: 1分05秒"

    ok = write_startup_progress_file(
        progress_path,
        percent=135,
        stage="loading_model",
        status="starting",
        message="モデルを読み込んでいます...",
        detail="PLaMo 3 Translate",
        log_path=tmp_path / "logs" / "launcher.log",
    )
    assert ok is True
    data = json.loads(progress_path.read_text(encoding="utf-8"))
    assert data["percent"] == 100
    assert data["stage"] == "loading_model"
    assert data["status"] == "starting"
    assert data["message"] == "モデルを読み込んでいます..."
    assert data["detail"] == "PLaMo 3 Translate"
    assert data["error"] == ""
    assert data["log_path"].endswith("launcher.log")
    assert isinstance(data["updated_at"], str) and data["updated_at"]

    # Negative percent clamps to 0
    assert write_startup_progress_file(
        progress_path,
        percent=-10,
        stage="init",
        status="starting",
        message="初期化中",
    )
    assert json.loads(progress_path.read_text(encoding="utf-8"))["percent"] == 0

    # Recent starting progress returns dict; stale (>90s) returns None
    recent = read_recent_starting_progress(tmp_path)
    assert recent is not None
    assert recent["stage"] == "init"

    future_now = datetime.now(timezone.utc) + timedelta(seconds=120)
    assert read_recent_starting_progress(tmp_path, now=future_now) is None

    # Ready / failed / corrupt files return None
    write_startup_progress_file(
        progress_path,
        percent=100,
        stage="ready",
        status="ready",
        message="完了",
    )
    assert read_recent_starting_progress(tmp_path) is None

    progress_path.write_text("{broken json", encoding="utf-8")
    assert read_recent_starting_progress(tmp_path) is None

    # Unwritable path (parent is a regular file) returns False without raising
    blocker = tmp_path / "file_not_dir"
    blocker.write_text("x", encoding="utf-8")
    assert (
        write_startup_progress_file(
            blocker / "startup_progress.json",
            percent=10,
            stage="init",
            status="starting",
            message="test",
        )
        is False
    )


def test_startup_progress_controller_lifecycle_and_fail_closes_window(tmp_path: Path) -> None:
    import json

    from pb_launcher.startup_progress import StartupProgressController

    events: list[str] = []

    class FakeWindow:
        def __init__(self, state) -> None:
            self.state = state

        def start(self, timeout_sec: float = 1.0) -> bool:
            events.append("win_start")
            return True

        def close(self, timeout_sec: float = 2.5) -> None:
            events.append(f"win_close(req={self.state.snapshot().close_requested})")

    def fake_factory(*, state, title, header_text):
        win = FakeWindow(state)
        win.start()
        return win

    ctrl = StartupProgressController(
        runtime_dir=tmp_path,
        log_path=tmp_path / "launcher.log",
        show_window=True,
        window_factory=fake_factory,
    )
    ctrl.start(percent=5, stage="init", message="準備中")
    assert ctrl.has_active_window is True
    assert events == ["win_start"]

    ctrl.update(percent=50, stage="loading_model", message="モデル読み込み中")
    ctrl.close_window()
    assert ctrl.has_active_window is False
    ctrl.reopen_window(percent=34, stage="model_ready", message="再開")
    assert ctrl.has_active_window is True

    ctrl.fail("起動エラー", "詳細メッセージ")
    assert ctrl.has_active_window is False
    assert events[-1].startswith("win_close(")
    saved = json.loads((tmp_path / "startup_progress.json").read_text(encoding="utf-8"))
    assert saved["status"] == "failed"
    assert saved["stage"] == "failed"
    assert saved["message"] == "起動エラー"
    assert saved["error"] == "詳細メッセージ"
    assert saved["percent"] == 34

    # show_window=False never creates a GUI window
    no_win_calls: list[str] = []
    ctrl_headless = StartupProgressController(
        runtime_dir=tmp_path / "headless",
        show_window=False,
        window_factory=lambda **kw: no_win_calls.append("called"),  # type: ignore[arg-type,return-value]
    )
    ctrl_headless.start()
    ctrl_headless.complete(detail="done")
    assert no_win_calls == []
    assert json.loads((tmp_path / "headless" / "startup_progress.json").read_text(encoding="utf-8"))["status"] == "ready"

    # Broken window factory never aborts startup
    def broken_factory(**_kw):
        raise RuntimeError("display failed")

    ctrl_broken = StartupProgressController(
        runtime_dir=tmp_path / "broken",
        show_window=True,
        window_factory=broken_factory,
    )
    ctrl_broken.start()
    assert ctrl_broken.has_active_window is False


def test_create_progress_window_tkinter_and_win32_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    import pb_launcher.startup_progress as sp

    state = sp._ProgressState()

    class FakeTkWin:
        def __init__(self, **_kw) -> None:
            pass

        def start(self, timeout_sec: float = 1.0) -> bool:
            return True

        def close(self, timeout_sec: float = 2.5) -> None:
            pass

    class FakeTkFailWin(FakeTkWin):
        def start(self, timeout_sec: float = 1.0) -> bool:
            return False

    class FakeWin32Win:
        def __init__(self, **_kw) -> None:
            pass

        def start(self, timeout_sec: float = 1.0) -> bool:
            return True

        def close(self, timeout_sec: float = 2.5) -> None:
            pass

    # 1. tkinter available and succeeds -> returns FakeTkWin
    monkeypatch.setattr(sp, "is_tkinter_available", lambda: True)
    monkeypatch.setattr(sp, "_TkProgressWindow", FakeTkWin)
    monkeypatch.setattr(sp, "_Win32ProgressWindow", FakeWin32Win)
    monkeypatch.setattr(sp.os, "name", "nt")
    win = sp.create_progress_window(state=state)
    assert isinstance(win, FakeTkWin)

    # 2. tkinter fails -> falls back to Win32 on Windows
    monkeypatch.setattr(sp, "_TkProgressWindow", FakeTkFailWin)
    win = sp.create_progress_window(state=state)
    assert isinstance(win, FakeWin32Win)

    # 3. tkinter unavailable on non-Windows -> returns None without error
    monkeypatch.setattr(sp, "is_tkinter_available", lambda: False)
    monkeypatch.setattr(sp.os, "name", "posix")
    assert sp.create_progress_window(state=state) is None


def test_http_get_status_and_wait_for_http_or_exit_ticks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import urllib.error

    from pb_launcher import launcher_core

    class FakeResponse:
        def __init__(self, status: int) -> None:
            self.status = status

        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *_args) -> bool:
            return False

    responses: list[object] = [
        OSError("connection refused"),
        urllib.error.HTTPError("http://127.0.0.1:8000/health", 503, "Loading model", None, None),  # type: ignore[arg-type]
        FakeResponse(200),
    ]

    def fake_urlopen(_req, timeout=1.5):
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(launcher_core.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(launcher_core.time, "sleep", lambda _s: None)

    assert launcher_core._http_get_status("http://127.0.0.1:8000/health") == (False, None)
    assert launcher_core._http_get_status("http://127.0.0.1:8000/health") == (False, 503)
    assert launcher_core._http_get_status("http://127.0.0.1:8000/health") == (True, 200)

    responses.extend(
        [
            urllib.error.HTTPError("http://127.0.0.1:8000/health", 503, "Loading model", None, None),  # type: ignore[arg-type]
            FakeResponse(200),
        ]
    )

    class FakeProc:
        def poll(self):
            return None

    ticks: list[tuple[float, int | None]] = []
    ready, exited, code, err = launcher_core._wait_for_http_or_exit(
        FakeProc(),  # type: ignore[arg-type]
        "http://127.0.0.1:8000/health",
        timeout_sec=5.0,
        err_log_path=tmp_path / "err.log",
        on_tick=lambda elapsed, status: ticks.append((elapsed, status)),
    )
    assert (ready, exited, code, err) == (True, False, None, "")
    assert len(ticks) == 1
    assert ticks[0][1] == 503


def test_wait_app_window_close_invokes_on_window_launched(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from pb_launcher import launcher_core

    order: list[str] = []
    monkeypatch.setattr(launcher_core.time, "sleep", lambda _s: None)

    # Fallback browser mode (Edge missing): callback fires before blocking MsgBox
    monkeypatch.setattr(launcher_core, "_open_app_window_only", lambda _u, _d: None)
    monkeypatch.setattr(launcher_core, "_msgbox", lambda *_a, **_kw: order.append("msgbox") or 0)

    class FakeBackend:
        def poll(self):
            return 0

    launcher_core._wait_app_window_close(
        "http://127.0.0.1:8080/",
        tmp_path / "edge",
        FakeBackend(),  # type: ignore[arg-type]
        on_window_launched=lambda: order.append("launched"),
    )
    assert order == ["launched", "msgbox"]

    # Edge mode: callback fires after Edge launch sleep
    order.clear()

    class FakeEdgeProc:
        def poll(self):
            return 0

    monkeypatch.setattr(launcher_core, "_open_app_window_only", lambda _u, _d: FakeEdgeProc())
    monkeypatch.setattr(launcher_core, "_count_edge_processes_for_profile", lambda _d: 0)
    launcher_core._wait_app_window_close(
        "http://127.0.0.1:8080/",
        tmp_path / "edge",
        FakeBackend(),  # type: ignore[arg-type]
        on_window_launched=lambda: order.append("launched"),
    )
    assert order == ["launched"]


def test_run_launcher_emits_stage_progression_and_closes_window(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import argparse
    import json
    import os
    import sys

    from pb_launcher import launcher_core

    monkeypatch.setattr(launcher_core.os, "environ", os.environ.copy())
    monkeypatch.setattr(sys, "dont_write_bytecode", sys.dont_write_bytecode)

    rt = tmp_path / "runtime"
    app_root = tmp_path / "app"
    (app_root / "frontend" / "dist").mkdir(parents=True)
    (app_root / "frontend" / "dist" / "index.html").write_text("<html></html>", encoding="utf-8")
    (app_root / "backend").mkdir(parents=True)
    model_file = tmp_path / "plamo.gguf"
    model_file.write_bytes(b"GGUF")

    monkeypatch.setenv("PAPERBRIDGE_RUNTIME_DIR", str(rt))
    monkeypatch.setattr(launcher_core, "APP_ROOT", app_root)
    monkeypatch.setattr(launcher_core, "_configure_stdio_and_logging", lambda d: d / "launcher.log")
    monkeypatch.setattr(launcher_core, "_is_port_in_use", lambda _p: False)
    monkeypatch.setattr(launcher_core, "_check_unfinished_jobs", lambda _r: (0, "ok"))
    monkeypatch.setattr(launcher_core.time, "sleep", lambda _s: None)

    class FakeLock:
        def __init__(self, _rt) -> None:
            pass

        def acquire(self) -> None:
            pass

        def release(self) -> None:
            pass

    class FakeRegistry:
        def __init__(self, **_kw) -> None:
            pass

        def get_active_model(self):
            reg = SimpleNamespace(
                is_usable=True,
                file_path=str(model_file),
                display_name="PLaMo 3 Translate",
                catalog_model_id="plamo-3",
                registration_id="reg-1",
            )
            cat = SimpleNamespace(
                display_name="PLaMo 3 Translate",
                launch_settings=SimpleNamespace(alias="plamo-3-translate", ctx_size=4096, ngl=99),
            )
            return reg, cat

        def mark_runtime_verified(self, *_a, **_kw) -> None:
            pass

    class FakeSrvMgr:
        def __init__(self, **_kw) -> None:
            pass

        def _resolve_server_executables(self):
            return tmp_path / "vulkan" / "llama-server.exe", tmp_path / "cpu" / "llama-server.exe"

        def stop_running_server(self) -> None:
            pass

    class FakeProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid
            self.returncode = 0
            self.stdin = None

        def poll(self):
            return None

        def wait(self, timeout=None):
            return 0

        def terminate(self):
            pass

    spawned_pids = iter([101, 202])
    spawned_calls: list[dict[str, Any]] = []

    def fake_spawn(*args_call, **kwargs_call):
        spawned_calls.append({"args": args_call, "kwargs": kwargs_call})
        return FakeProc(next(spawned_pids))

    monkeypatch.setattr(launcher_core, "SingleInstanceLock", FakeLock)
    monkeypatch.setattr(launcher_core, "ModelRegistryManager", FakeRegistry)
    monkeypatch.setattr(launcher_core, "LlamaServerProcessManager", FakeSrvMgr)
    monkeypatch.setattr(launcher_core, "build_llama_server_launch_args", lambda **_kw: ["--port", "8000"])
    monkeypatch.setattr(launcher_core, "_spawn_hidden_server", fake_spawn)
    monkeypatch.setattr(launcher_core, "_stop_process_gracefully", lambda *_a, **_kw: None)

    recorded_stages: list[tuple[str, int, str]] = []
    window_events: list[str] = []

    class FakeWin:
        def close(self) -> None:
            window_events.append("closed")

    from pb_launcher import startup_progress as sp_mod

    orig_controller = sp_mod.StartupProgressController

    class SpyController(orig_controller):
        def __init__(self, **kw) -> None:
            super().__init__(
                **kw,
                window_factory=lambda **_wkw: (window_events.append("opened") or FakeWin()),  # type: ignore[arg-type]
            )

        def update(self, *, percent: int, stage: str, message: str, detail: str = "", status: str = "starting") -> None:
            recorded_stages.append((stage, percent, status))
            super().update(percent=percent, stage=stage, message=message, detail=detail, status=status)

    monkeypatch.setattr(launcher_core, "StartupProgressController", SpyController)

    def fake_wait_http(proc, url, timeout_sec, err_log_path, on_tick=None):
        if "/health" in url:
            if on_tick is not None:
                on_tick(0.5, None)
                on_tick(2.0, 503)
        else:
            if on_tick is not None:
                on_tick(1.0, None)
        return True, False, None, ""

    monkeypatch.setattr(launcher_core, "_wait_for_http_or_exit", fake_wait_http)

    def fake_wait_edge(app_url, edge_profile_dir, backend_proc, on_window_launched=None):
        window_events.append("edge_shown")
        if on_window_launched is not None:
            on_window_launched()

    monkeypatch.setattr(launcher_core, "_wait_app_window_close", fake_wait_edge)

    args = argparse.Namespace(cpu=False, port=8080, llama_port=8000, no_browser=False, setup_model=False)
    rc = launcher_core._run_launcher(args)
    assert rc == 0

    stage_names = [s for s, _, _ in recorded_stages]
    assert stage_names == [
        "init",
        "check_env",
        "verify_model",
        "model_ready",
        "check_ports",
        "starting_llama",
        "starting_llama",
        "loading_model",
        "llama_ready",
        "starting_backend",
        "waiting_backend",
        "opening_window",
        "ready",
    ]
    assert window_events == ["opened", "edge_shown", "closed"]

    final_json = json.loads((rt / "startup_progress.json").read_text(encoding="utf-8"))
    assert final_json["percent"] == 100
    assert final_json["stage"] == "ready"
    assert final_json["status"] == "ready"

    assert len(spawned_calls) == 2
    llama_cmd = spawned_calls[0]["args"][0]
    llama_env = spawned_calls[0]["kwargs"]["env"]
    backend_env = spawned_calls[1]["kwargs"]["env"]
    assert "--api-key" not in llama_cmd
    assert len(llama_env["LLAMA_API_KEY"]) >= 24
    assert backend_env["PAPERBRIDGE_LLAMA_API_KEY"] == llama_env["LLAMA_API_KEY"]


def test_run_launcher_error_closes_progress_window_before_error_dialog(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import argparse
    import json
    import os
    import sys

    from pb_launcher import launcher_core

    monkeypatch.setattr(launcher_core.os, "environ", os.environ.copy())
    monkeypatch.setattr(sys, "dont_write_bytecode", sys.dont_write_bytecode)

    rt = tmp_path / "runtime"
    app_root = tmp_path / "app"
    (app_root / "frontend" / "dist").mkdir(parents=True)
    # Deliberately omit index.html to trigger early error
    monkeypatch.setenv("PAPERBRIDGE_RUNTIME_DIR", str(rt))
    monkeypatch.setattr(launcher_core, "APP_ROOT", app_root)
    monkeypatch.setattr(launcher_core, "_configure_stdio_and_logging", lambda d: d / "launcher.log")

    class FakeLock:
        def __init__(self, _rt) -> None:
            pass

        def acquire(self) -> None:
            pass

        def release(self) -> None:
            pass

    monkeypatch.setattr(launcher_core, "SingleInstanceLock", FakeLock)

    sequence: list[str] = []

    class FakeWin:
        def close(self) -> None:
            sequence.append("progress_closed")

    from pb_launcher import startup_progress as sp_mod

    orig_controller = sp_mod.StartupProgressController

    class SpyController(orig_controller):
        def __init__(self, **kw) -> None:
            super().__init__(
                **kw,
                window_factory=lambda **_wkw: (sequence.append("progress_opened") or FakeWin()),  # type: ignore[arg-type]
            )

    monkeypatch.setattr(launcher_core, "StartupProgressController", SpyController)
    monkeypatch.setattr(
        launcher_core,
        "_show_error",
        lambda title, msg, no_browser=False: sequence.append(f"error_dialog:{title}"),
    )

    args = argparse.Namespace(cpu=False, port=8080, llama_port=8000, no_browser=False, setup_model=False)
    rc = launcher_core._run_launcher(args)
    assert rc == 1
    assert sequence == ["progress_opened", "progress_closed", "error_dialog:構成エラー"]

    saved = json.loads((rt / "startup_progress.json").read_text(encoding="utf-8"))
    assert saved["status"] == "failed"
    assert saved["stage"] == "failed"


def test_run_launcher_duplicate_click_shows_starting_progress_notice(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import argparse
    import os
    import sys

    from backend.api.instance_lock import SingleInstanceLockError
    from pb_launcher import launcher_core
    from pb_launcher.startup_progress import write_startup_progress_file

    monkeypatch.setattr(launcher_core.os, "environ", os.environ.copy())
    monkeypatch.setattr(sys, "dont_write_bytecode", sys.dont_write_bytecode)

    rt = tmp_path / "runtime"
    rt.mkdir(parents=True)
    write_startup_progress_file(
        rt / "startup_progress.json",
        percent=58,
        stage="loading_model",
        status="starting",
        message="モデルを読み込んでいます...",
    )

    monkeypatch.setenv("PAPERBRIDGE_RUNTIME_DIR", str(rt))
    monkeypatch.setattr(launcher_core, "_configure_stdio_and_logging", lambda d: d / "launcher.log")
    monkeypatch.setattr(launcher_core, "_http_get_ok", lambda *_a, **_kw: False)
    monkeypatch.setattr(launcher_core.time, "sleep", lambda _s: None)

    class BusyLock:
        def __init__(self, _rt) -> None:
            pass

        def acquire(self) -> None:
            raise SingleInstanceLockError("busy")

    shown_boxes: list[tuple[str, str]] = []
    monkeypatch.setattr(launcher_core, "SingleInstanceLock", BusyLock)
    monkeypatch.setattr(
        launcher_core,
        "_msgbox",
        lambda title, message, flags=0: shown_boxes.append((title, message)) or 0,
    )

    args = argparse.Namespace(cpu=False, port=8080, llama_port=8000, no_browser=False, setup_model=False)
    rc = launcher_core._run_launcher(args)
    assert rc == 1
    assert len(shown_boxes) == 1
    assert shown_boxes[0][0] == "PaperBridge Local - 起動中です"
    assert "58%" in shown_boxes[0][1]
    assert "モデルを読み込んでいます..." in shown_boxes[0][1]
