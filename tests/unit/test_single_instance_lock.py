"""Unit and uvicorn subprocess tests for backend single-instance lock."""

from __future__ import annotations

import ctypes
import errno
import os

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows lacks POSIX fcntl
    fcntl = None  # type: ignore[assignment]
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import backend.api.instance_lock as instance_lock_mod
from backend.api.app import create_app
from backend.api.instance_lock import (
    SingleInstanceLock,
    SingleInstanceLockError,
    windows_backend_mutex_name,
)
from backend.config import AppConfig
from backend.domain.models import Document, Job, JobState
from backend.jobs.manager import JobManager
from backend.pdf.validation.preflight import compute_sha256

pytestmark = pytest.mark.unit


def _make_manager(runtime_dir: Path) -> tuple[JobManager, Document]:
    cfg = AppConfig(runtime_dir=runtime_dir)
    cfg.ensure_directories()
    pdf_path = runtime_dir.parent / "paper.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n%test\n")
    mgr = JobManager(config=cfg)
    doc = Document(
        id="doc-lock-1",
        original_filename="paper.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=2,
        extractable_Sync_status="ok",
    )
    mgr.db.save_document(doc)
    return mgr, doc


def _make_running_job(job_id: str, doc_id: str) -> Job:
    ts = datetime.now(timezone.utc).isoformat()
    return Job(
        id=job_id,
        document_id=doc_id,
        state=JobState.TRANSLATING,
        stage_code="translating",
        current_stage="translating",
        created_at=ts,
        updated_at=ts,
    )


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_single_instance_lock_acquire_conflict_and_release(tmp_path: Path) -> None:
    runtime1 = tmp_path / "runtime_1"
    runtime2 = tmp_path / "runtime_2"

    lock1 = SingleInstanceLock(runtime1)
    lock1.acquire()
    try:
        assert lock1.is_acquired is True
        assert lock1.lock_file_path.exists()
        assert f"pid={os.getpid()}" in lock1.lock_file_path.read_text(encoding="utf-8")

        # Second lock on same runtime dir must fail without blocking.
        lock_dup = SingleInstanceLock(runtime1)
        with pytest.raises(SingleInstanceLockError) as exc_info:
            lock_dup.acquire()
        msg = str(exc_info.value)
        assert "二重起動" in msg
        assert str(runtime1.resolve()) in msg
        assert lock_dup.is_acquired is False

        # Different runtime dir must NOT conflict.
        lock_other = SingleInstanceLock(runtime2)
        lock_other.acquire()
        assert lock_other.is_acquired is True
        lock_other.release()
        assert lock_other.is_acquired is False
    finally:
        lock1.release()

    # Release is idempotent and allows subsequent acquisition.
    lock1.release()
    assert lock1.is_acquired is False

    with pytest.raises(RuntimeError, match="boom"):
        with SingleInstanceLock(runtime1) as ctx_lock:
            assert ctx_lock.is_acquired is True
            raise RuntimeError("boom")

    lock_after_ctx = SingleInstanceLock(runtime1)
    lock_after_ctx.acquire()
    lock_after_ctx.release()


def test_lifespan_lock_failure_skips_orphaned_job_recovery(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runtime_dir = tmp_path / "runtime"
    mgr, doc = _make_manager(runtime_dir)
    mgr.db.save_job(_make_running_job("job-active-1", doc.id))

    held_lock = SingleInstanceLock(runtime_dir)
    held_lock.acquire()
    try:
        app2 = create_app(config=mgr.config, job_manager=mgr, session_token="t")
        with pytest.raises(SingleInstanceLockError):
            with TestClient(app2):
                pytest.fail("TestClient must not enter lifespan yield when lock fails")

        # Active job must NOT be marked interrupted because recovery was skipped.
        job_after_blocked = mgr.db.get_job("job-active-1")
        assert job_after_blocked is not None
        assert job_after_blocked.state == JobState.TRANSLATING

        err_out = capsys.readouterr().err
        assert "二重起動" in err_out
        assert err_out.count("二重起動") == 1
        assert str(runtime_dir.resolve()) in err_out
    finally:
        held_lock.release()

    # Once first instance releases lock, startup succeeds, recovers orphaned job,
    # and releases the lock cleanly when TestClient exits.
    app3 = create_app(config=mgr.config, job_manager=mgr, session_token="t")
    with TestClient(app3):
        job_recovered = mgr.db.get_job("job-active-1")
        assert job_recovered is not None
        assert job_recovered.state == JobState.INTERRUPTED

    probe_lock = SingleInstanceLock(runtime_dir)
    probe_lock.acquire()
    probe_lock.release()


def test_uvicorn_second_instance_stops_before_port_bind_and_preserves_job(
    tmp_path: Path,
) -> None:
    runtime_dir = tmp_path / "runtime"
    mgr, doc = _make_manager(runtime_dir)
    mgr.db.save_job(_make_running_job("job-live-1", doc.id))

    project_root = Path(__file__).resolve().parent.parent.parent
    env = os.environ.copy()
    env["PAPERBRIDGE_RUNTIME_DIR"] = str(runtime_dir)
    env["NO_PROXY"] = "localhost,127.0.0.1,::1"
    env["PYTHONIOENCODING"] = "utf-8"

    # Simulate an active first instance holding the runtime lock.
    with SingleInstanceLock(runtime_dir):
        port2 = _find_free_port()
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "backend.api.app:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port2),
            ],
            cwd=str(project_root),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
        assert proc.returncode != 0
        combined_output = proc.stdout + "\n" + proc.stderr
        assert "二重起動" in combined_output

        # Port must never have been bound, and running job must stay TRANSLATING.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.2)
            assert s.connect_ex(("127.0.0.1", port2)) != 0
        job_row = mgr.db.get_job("job-live-1")
        assert job_row is not None
        assert job_row.state == JobState.TRANSLATING

    # Verify a real uvicorn instance can start and release lock cleanly on SIGTERM.
    port1 = _find_free_port()
    live_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "backend.api.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port1),
        ],
        cwd=str(project_root),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        deadline = time.monotonic() + 15.0
        bound = False
        while time.monotonic() < deadline:
            if live_proc.poll() is not None:
                out, err = live_proc.communicate(timeout=5)
                pytest.fail(f"uvicorn exited unexpectedly ({live_proc.returncode}): {out}\n{err}")
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.2)
                if s.connect_ex(("127.0.0.1", port1)) == 0:
                    bound = True
                    break
            time.sleep(0.1)
        assert bound is True

        # While uvicorn is running, another lock acquisition on the same runtime_dir fails.
        with pytest.raises(SingleInstanceLockError):
            SingleInstanceLock(runtime_dir).acquire()
    finally:
        live_proc.terminate()
        live_proc.wait(timeout=10)

    # After uvicorn stops cleanly, lock is released.
    verify_lock = SingleInstanceLock(runtime_dir)
    verify_lock.acquire()
    verify_lock.release()


@pytest.mark.skipif(fcntl is None or os.name == "nt", reason="POSIX fcntl is not available on Windows")
def test_posix_non_conflict_os_errors_wrap_in_single_instance_lock_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runtime_dir = tmp_path / "nfs_runtime"

    def _raise_enolck(_fd: int, _op: int) -> None:
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(fcntl, "flock", _raise_enolck)
    lock = SingleInstanceLock(runtime_dir)
    with pytest.raises(SingleInstanceLockError) as exc_info:
        lock.acquire()
    msg = str(exc_info.value)
    assert "二重起動防止ロックの取得に失敗しました" in msg
    assert str(runtime_dir.resolve()) in msg
    assert isinstance(exc_info.value.__cause__, OSError)
    assert lock.is_acquired is False

    # Directory creation / permission OSError is also wrapped in Japanese SingleInstanceLockError.
    blocked_dir = tmp_path / "blocked_runtime"

    def _raise_eacces(*_args, **_kwargs) -> None:
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(Path, "mkdir", _raise_eacces)
    lock2 = SingleInstanceLock(blocked_dir)
    with pytest.raises(SingleInstanceLockError) as exc_info2:
        lock2.acquire()
    msg2 = str(exc_info2.value)
    assert "二重起動防止ロックの取得に失敗しました" in msg2
    assert str(blocked_dir.resolve()) in msg2
    assert isinstance(exc_info2.value.__cause__, PermissionError)


def _install_fake_windows_kernel32(
    monkeypatch: pytest.MonkeyPatch,
    *,
    deny_global_create: bool = False,
    global_create_error: int = 0,
    open_global_result: str | None = None,
    lock_file_path: Path | None = None,
):
    active_mutexes: dict[str, int] = {}
    calls: list[tuple[str, object]] = []
    last_err_box = {"val": 0}
    handle_counter = {"val": 100}
    state = {"deny_global_create": deny_global_create, "lock_file_existed_at_release": None}

    class _FakeFn:
        def __init__(self, impl):
            self._impl = impl
            self.argtypes = None
            self.restype = None

        def __call__(self, *args):
            return self._impl(*args)

    class _FakeKernel32:
        def __init__(self) -> None:
            self.CreateMutexW = _FakeFn(self._create_mutex)
            self.OpenMutexW = _FakeFn(self._open_mutex)
            self.ReleaseMutex = _FakeFn(self._release_mutex)
            self.CloseHandle = _FakeFn(self._close_handle)

        def _create_mutex(self, _attrs, _initial_owner, name: str) -> int:
            calls.append(("CreateMutexW", name))
            if global_create_error:
                last_err_box["val"] = global_create_error
                return 0
            if name.startswith("Global\\") and state["deny_global_create"]:
                last_err_box["val"] = 5  # ERROR_ACCESS_DENIED
                return 0
            handle_counter["val"] += 1
            h = handle_counter["val"]
            if name in active_mutexes:
                last_err_box["val"] = 183  # ERROR_ALREADY_EXISTS
            else:
                active_mutexes[name] = h
                last_err_box["val"] = 0
            return h

        def _open_mutex(self, _access: int, _inherit: bool, name: str) -> int:
            calls.append(("OpenMutexW", name))
            if name.startswith("Global\\") and open_global_result is not None:
                if open_global_result == "handle":
                    handle_counter["val"] += 1
                    last_err_box["val"] = 0
                    return handle_counter["val"]
                if open_global_result == "access_denied":
                    last_err_box["val"] = 5  # ERROR_ACCESS_DENIED
                    return 0
            if name in active_mutexes:
                handle_counter["val"] += 1
                last_err_box["val"] = 0
                return handle_counter["val"]
            last_err_box["val"] = 2  # ERROR_FILE_NOT_FOUND
            return 0

        def _release_mutex(self, handle) -> int:
            h_val = getattr(handle, "value", handle)
            if lock_file_path is not None:
                state["lock_file_existed_at_release"] = lock_file_path.exists()
            calls.append(("ReleaseMutex", h_val))
            for k, v in list(active_mutexes.items()):
                if v == h_val:
                    del active_mutexes[k]
            return 1

        def _close_handle(self, handle) -> int:
            h_val = getattr(handle, "value", handle)
            calls.append(("CloseHandle", h_val))
            return 1

    fake_k32 = _FakeKernel32()
    monkeypatch.setattr(instance_lock_mod, "_is_windows", lambda: True)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_kw: fake_k32, raising=False)
    monkeypatch.setattr(
        ctypes, "set_last_error", lambda v: last_err_box.__setitem__("val", v), raising=False
    )
    monkeypatch.setattr(ctypes, "get_last_error", lambda: last_err_box["val"], raising=False)
    monkeypatch.setattr(ctypes, "FormatError", lambda code: f"err={code}", raising=False)
    return active_mutexes, calls, state


def test_windows_create_mutex_branch_mocked(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runtime_dir = tmp_path / "win_runtime"
    expected_global = windows_backend_mutex_name(runtime_dir)
    expected_local = windows_backend_mutex_name(runtime_dir, namespace="Local")
    assert expected_global.startswith("Global\\PaperBridgeLocalBackend_")
    assert expected_local.startswith("Local\\PaperBridgeLocalBackend_")

    lock_path = runtime_dir.resolve() / "backend.lock"
    _active, calls, state = _install_fake_windows_kernel32(
        monkeypatch, lock_file_path=lock_path
    )

    lock1 = SingleInstanceLock(runtime_dir)
    lock1.acquire()
    assert lock1.is_acquired is True
    assert lock1.mutex_name == expected_global
    assert lock1.lock_file_path.exists()
    assert ("CreateMutexW", expected_global) in calls

    lock2 = SingleInstanceLock(runtime_dir)
    with pytest.raises(SingleInstanceLockError, match="二重起動"):
        lock2.acquire()
    assert lock2.is_acquired is False
    # Failed second acquire closes duplicate handle without calling ReleaseMutex.
    assert [c[0] for c in calls] == [
        "OpenMutexW",
        "CreateMutexW",
        "OpenMutexW",
        "CreateMutexW",
        "CloseHandle",
    ]

    lock1.release()
    assert lock1.is_acquired is False
    assert not lock1.lock_file_path.exists()
    # Lock file must already be deleted before ReleaseMutex is called.
    assert state["lock_file_existed_at_release"] is False
    assert [c[0] for c in calls] == [
        "OpenMutexW",
        "CreateMutexW",
        "OpenMutexW",
        "CreateMutexW",
        "CloseHandle",
        "ReleaseMutex",
        "CloseHandle",
    ]


def test_windows_global_fallback_to_local_and_conflict_handling(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runtime_dir = tmp_path / "win_fallback_runtime"
    expected_local = windows_backend_mutex_name(runtime_dir, namespace="Local")

    # 1) Unprivileged session: Global\ CreateMutexW returns ERROR_ACCESS_DENIED (5)
    # and OpenMutexW(Global) returns ERROR_FILE_NOT_FOUND (2) -> falls back to Local\.
    _active, calls, state = _install_fake_windows_kernel32(
        monkeypatch, deny_global_create=True
    )
    lock1 = SingleInstanceLock(runtime_dir)
    lock1.acquire()
    assert lock1.is_acquired is True
    assert lock1.mutex_name == expected_local
    assert ("CreateMutexW", expected_local) in calls

    # Another process in the same session (even if elevated!) sees the Local\ mutex.
    state["deny_global_create"] = False
    lock2 = SingleInstanceLock(runtime_dir)
    with pytest.raises(SingleInstanceLockError, match="二重起動"):
        lock2.acquire()
    lock1.release()

    # 2) Existing Global\ mutex owned by another session with restrictive DACL:
    # CreateMutexW(Global) -> ERROR_ACCESS_DENIED, OpenMutexW(Global) -> ERROR_ACCESS_DENIED
    # Must treat as conflict and NOT fall back to Local\.
    _active2, calls2, _state2 = _install_fake_windows_kernel32(
        monkeypatch, deny_global_create=True, open_global_result="access_denied"
    )
    lock3 = SingleInstanceLock(runtime_dir)
    with pytest.raises(SingleInstanceLockError, match="二重起動"):
        lock3.acquire()
    assert ("CreateMutexW", expected_local) not in calls2

    # 3) Non-conflict OS error (e.g., ERROR_INVALID_NAME = 123) wraps in SingleInstanceLockError.
    _install_fake_windows_kernel32(monkeypatch, global_create_error=123)
    lock4 = SingleInstanceLock(runtime_dir)
    with pytest.raises(SingleInstanceLockError) as exc_info:
        lock4.acquire()
    assert "二重起動防止ロックの取得に失敗しました" in str(exc_info.value)
    assert isinstance(exc_info.value.__cause__, OSError)
