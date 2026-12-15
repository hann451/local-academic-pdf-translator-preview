"""Single-instance runtime-directory lock for PaperBridge Local backend.

Prevents a second backend process from entering FastAPI's startup lifespan
(and running ``recover_orphaned_jobs``) before uvicorn binds the listening
port. Uses a named ``Global\\`` mutex via ``CreateMutexW`` on Windows (falling
back to ``Local\\`` when creating in ``Global\\`` is denied by privilege) with
``backend.lock`` written only as best-effort diagnostic PID metadata, and uses
``fcntl.flock`` on ``backend.lock`` inside the runtime data directory on POSIX.
"""

from __future__ import annotations

import ctypes
import errno
import hashlib
import os
from pathlib import Path
from types import TracebackType

_ERROR_FILE_NOT_FOUND = 2
_ERROR_ACCESS_DENIED = 5
_ERROR_ALREADY_EXISTS = 183
_SYNCHRONIZE = 0x00100000


class SingleInstanceLockError(RuntimeError):
    """Raised when the runtime-dir single-instance lock cannot be acquired."""


def _is_windows() -> bool:
    return os.name == "nt"


def _canonical_runtime_dir(runtime_dir: Path) -> Path:
    return Path(runtime_dir).expanduser().resolve()


def windows_backend_mutex_name(runtime_dir: Path, *, namespace: str = "Global") -> str:
    """Return a deterministic per-data-directory Windows mutex name."""
    if namespace not in ("Global", "Local"):
        raise ValueError(f"Unsupported Windows mutex namespace: {namespace!r}")
    resolved = _canonical_runtime_dir(runtime_dir)
    digest = hashlib.sha256(str(resolved).lower().encode("utf-8")).hexdigest()[:12].upper()
    return f"{namespace}\\PaperBridgeLocalBackend_{digest}"


def _read_existing_lock_pid(lock_file_path: Path) -> str | None:
    try:
        raw = lock_file_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    for line in raw.splitlines():
        if line.startswith("pid="):
            val = line.split("=", 1)[1].strip()
            if val.isdigit():
                return val
    return None


def _build_conflict_message(runtime_dir: Path, existing_pid: str | None) -> str:
    pid_hint = f"（起動中のPID: {existing_pid}）" if existing_pid else ""
    return (
        f"PaperBridge Local バックエンドは既に同じデータディレクトリ ({runtime_dir}) "
        f"で起動しています{pid_hint}。"
        "実行中の翻訳ジョブが中断状態に書き換わるのを防ぐため、二重起動を中止しました。"
        "既存のバックエンドを終了してから再度起動してください。"
    )


def _build_os_error_message(runtime_dir: Path, exc: OSError) -> str:
    detail = str(exc).strip() or repr(exc)
    return (
        f"PaperBridge Local バックエンドの二重起動防止ロックの取得に失敗しました "
        f"(データディレクトリ: {runtime_dir})。"
        "ディレクトリのアクセス権限やファイルシステムの状態を確認してください。"
        f"（詳細: {detail}）"
    )


class SingleInstanceLock:
    """Advisory single-instance lock scoped to a PaperBridge runtime directory."""

    def __init__(self, runtime_dir: Path, lock_filename: str = "backend.lock") -> None:
        self.runtime_dir = _canonical_runtime_dir(runtime_dir)
        self.lock_file_path = self.runtime_dir / lock_filename
        self.mutex_name = windows_backend_mutex_name(self.runtime_dir)
        self._fd: int | None = None
        self._mutex_handle: int | None = None
        self._acquired = False

    @property
    def is_acquired(self) -> bool:
        return self._acquired

    def acquire(self) -> None:
        """Acquire the single-instance lock without blocking, or raise SingleInstanceLockError."""
        if self._acquired:
            return
        try:
            self.runtime_dir.mkdir(parents=True, exist_ok=True)
            if _is_windows():
                self._acquire_windows()
            else:
                self._acquire_posix()
        except SingleInstanceLockError:
            raise
        except OSError as exc:
            raise SingleInstanceLockError(
                _build_os_error_message(self.runtime_dir, exc)
            ) from exc
        self._acquired = True

    def _acquire_posix(self) -> None:
        import fcntl

        fd = os.open(str(self.lock_file_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                    existing_pid = _read_existing_lock_pid(self.lock_file_path)
                    raise SingleInstanceLockError(
                        _build_conflict_message(self.runtime_dir, existing_pid)
                    ) from exc
                raise

            # Best-effort diagnostic metadata while holding the flock.
            try:
                os.ftruncate(fd, 0)
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, f"pid={os.getpid()}\n".encode("ascii"))
            except OSError:
                pass
            self._fd = fd
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            raise

    def _raise_windows_conflict(self) -> None:
        existing_pid = _read_existing_lock_pid(self.lock_file_path)
        raise SingleInstanceLockError(
            _build_conflict_message(self.runtime_dir, existing_pid)
        )

    def _windows_mutex_exists(self, kernel32, mutex_name: str) -> bool:
        """Return True if the named mutex already exists (including access-denied)."""
        open_mutex = getattr(kernel32, "OpenMutexW", None)
        if open_mutex is None:
            return False
        ctypes.set_last_error(0)
        handle = open_mutex(_SYNCHRONIZE, False, mutex_name)
        last_err = ctypes.get_last_error()
        if handle:
            kernel32.CloseHandle(handle)
            return True
        if last_err == _ERROR_ACCESS_DENIED:
            return True
        if last_err in (0, _ERROR_FILE_NOT_FOUND):
            return False
        raise OSError(last_err, ctypes.FormatError(last_err))

    def _acquire_windows(self) -> None:
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [
            ctypes.c_void_p,
            wintypes.BOOL,
            wintypes.LPCWSTR,
        ]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        if getattr(kernel32, "OpenMutexW", None) is not None:
            kernel32.OpenMutexW.argtypes = [
                wintypes.DWORD,
                wintypes.BOOL,
                wintypes.LPCWSTR,
            ]
            kernel32.OpenMutexW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        global_name = windows_backend_mutex_name(self.runtime_dir, namespace="Global")
        local_name = windows_backend_mutex_name(self.runtime_dir, namespace="Local")

        # If a non-privileged process in the current session fell back to Local\,
        # detect it before creating Global\.
        if self._windows_mutex_exists(kernel32, local_name):
            self._raise_windows_conflict()

        acquired_name = global_name
        ctypes.set_last_error(0)
        handle = kernel32.CreateMutexW(None, True, global_name)
        last_err = ctypes.get_last_error()

        if not handle and last_err == _ERROR_ACCESS_DENIED:
            # Existing Global\ mutex owned by another user/session is a conflict;
            # ERROR_FILE_NOT_FOUND means this account lacks SeCreateGlobalPrivilege.
            if self._windows_mutex_exists(kernel32, global_name):
                self._raise_windows_conflict()
            acquired_name = local_name
            ctypes.set_last_error(0)
            handle = kernel32.CreateMutexW(None, True, local_name)
            last_err = ctypes.get_last_error()

        if not handle:
            if last_err == _ERROR_ACCESS_DENIED:
                self._raise_windows_conflict()
            raise OSError(last_err, ctypes.FormatError(last_err))

        if last_err == _ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            self._raise_windows_conflict()

        self.mutex_name = acquired_name
        self._mutex_handle = int(handle)
        try:
            self.lock_file_path.write_text(f"pid={os.getpid()}\n", encoding="utf-8")
        except OSError:
            pass

    def release(self) -> None:
        """Release the lock if held. Safe to call multiple times."""
        if _is_windows():
            handle = self._mutex_handle
            self._mutex_handle = None
            if handle:
                # Delete diagnostic PID file before releasing the mutex so a
                # newly starting instance never has its PID file unlinked.
                try:
                    self.lock_file_path.unlink(missing_ok=True)
                except OSError:
                    pass
                from ctypes import wintypes

                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
                kernel32.ReleaseMutex.restype = wintypes.BOOL
                kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
                kernel32.CloseHandle.restype = wintypes.BOOL
                try:
                    kernel32.ReleaseMutex(wintypes.HANDLE(handle))
                finally:
                    kernel32.CloseHandle(wintypes.HANDLE(handle))
        else:
            fd = self._fd
            self._fd = None
            if fd is not None:
                import fcntl

                try:
                    try:
                        os.ftruncate(fd, 0)
                    except OSError:
                        pass
                    try:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    except OSError:
                        pass
                finally:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
        self._acquired = False

    def __enter__(self) -> SingleInstanceLock:
        self.acquire()
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _tb: TracebackType | None,
    ) -> None:
        self.release()
