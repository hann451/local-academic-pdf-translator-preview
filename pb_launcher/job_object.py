"""Windows Job Object helper to ensure child servers terminate with the launcher.

Uses ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` via ``kernel32.dll`` on Windows so
that ``llama-server.exe`` and the FastAPI backend never remain orphaned if the
launcher process terminates unexpectedly. Non-Windows platforms get a safe no-op
implementation so modules remain importable and testable anywhere.
"""

from __future__ import annotations

import ctypes
import logging
import os
import subprocess

logger = logging.getLogger(__name__)

_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001


if os.name == "nt":
    from ctypes import wintypes

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]


class WindowsJobObject:
    """Manages an anonymous Windows Job Object with KILL_ON_JOB_CLOSE."""

    def __init__(self) -> None:
        self._handle: int | None = None
        self._kernel32 = None
        if os.name != "nt":
            return

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        handle = kernel32.CreateJobObjectW(None, None)
        if not handle:
            err = ctypes.get_last_error()
            logger.warning("CreateJobObjectW failed (win32=%s); continuing without Job Object", err)
            return

        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(
            handle,
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            err = ctypes.get_last_error()
            logger.warning(
                "SetInformationJobObject(KILL_ON_JOB_CLOSE) failed (win32=%s); closing handle",
                err,
            )
            kernel32.CloseHandle(handle)
            return

        self._kernel32 = kernel32
        self._handle = int(handle)

    @property
    def is_active(self) -> bool:
        return self._handle is not None

    def assign_pid(self, pid: int) -> bool:
        """Assign an existing process ID to this Job Object."""
        if os.name != "nt" or self._handle is None or self._kernel32 is None or pid <= 0:
            return False
        proc_handle = self._kernel32.OpenProcess(
            _PROCESS_SET_QUOTA | _PROCESS_TERMINATE,
            False,
            int(pid),
        )
        if not proc_handle:
            err = ctypes.get_last_error()
            logger.warning("OpenProcess(pid=%s) failed (win32=%s)", pid, err)
            return False
        try:
            ok = bool(
                self._kernel32.AssignProcessToJobObject(
                    wintypes.HANDLE(self._handle),
                    proc_handle,
                )
            )
            if not ok:
                err = ctypes.get_last_error()
                logger.warning("AssignProcessToJobObject(pid=%s) failed (win32=%s)", pid, err)
            return ok
        finally:
            self._kernel32.CloseHandle(proc_handle)

    def assign_process(self, proc: subprocess.Popen[object]) -> bool:
        """Assign a ``subprocess.Popen`` process to this Job Object."""
        return self.assign_pid(int(proc.pid))

    def close(self) -> None:
        """Close the Job Object handle (terminates remaining assigned processes)."""
        if os.name != "nt" or self._handle is None or self._kernel32 is None:
            self._handle = None
            return
        handle = self._handle
        self._handle = None
        try:
            self._kernel32.CloseHandle(wintypes.HANDLE(handle))
        except Exception as exc:
            logger.warning("CloseHandle(job) failed: %s", exc)
