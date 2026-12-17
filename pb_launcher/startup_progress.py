"""Startup progress window and telemetry helper for PaperBridge Local launcher.

Provides:
- Old-compatible ``startup_progress.json`` atomic telemetry writer & reader
  (matching ``scripts/progress_window_common.ps1`` and ``scripts/launcher.ps1``).
- Non-blocking startup splash window (``PaperBridge Local - 起動中``) with
  ``tkinter`` primary implementation and ``ctypes`` Win32 GDI fallback for
  ``python-build-standalone`` environments where Tcl/Tk might be unavailable.
- Best-effort fault isolation: UI creation or update failures never abort
  application startup.
"""

from __future__ import annotations

import ctypes
import importlib.util
import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Protocol

logger = logging.getLogger("paperbridge.launcher.progress")

STARTUP_PROGRESS_FILENAME = "startup_progress.json"
WINDOW_TITLE = "PaperBridge Local - 起動中"
WINDOW_HEADER = "PaperBridge Local を起動しています"
RECENT_STARTUP_MAX_AGE_SEC = 90.0

_WINDOW_WIDTH = 500
_WINDOW_HEIGHT = 225


class ProgressWindowBackend(Protocol):
    """Minimal interface implemented by GUI progress window backends."""

    def start(self, timeout_sec: float = 1.0) -> bool: ...

    def close(self, timeout_sec: float = 2.5) -> None: ...


@dataclass(frozen=True)
class ProgressSnapshot:
    percent: int
    stage: str
    status: str
    message: str
    detail: str
    elapsed_sec: float
    close_requested: bool


class _ProgressState:
    """Thread-safe shared state polled by the GUI event loop thread."""

    def __init__(
        self,
        *,
        percent: int = 0,
        stage: str = "init",
        status: str = "starting",
        message: str = "起動環境を準備しています...",
        detail: str = "",
        started_monotonic: float | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._percent = _clamp_percent(percent)
        self._stage = str(stage)
        self._status = str(status)
        self._message = str(message)
        self._detail = str(detail)
        self._started_monotonic = (
            time.monotonic() if started_monotonic is None else float(started_monotonic)
        )
        self._close_requested = False

    def update(
        self,
        *,
        percent: int | None = None,
        stage: str | None = None,
        status: str | None = None,
        message: str | None = None,
        detail: str | None = None,
    ) -> None:
        with self._lock:
            if percent is not None:
                self._percent = _clamp_percent(percent)
            if stage is not None:
                self._stage = str(stage)
            if status is not None:
                self._status = str(status)
            if message is not None and str(message).strip():
                self._message = str(message)
            if detail is not None:
                self._detail = str(detail)

    def request_close(self) -> None:
        with self._lock:
            self._close_requested = True

    def reset_close_request(self) -> None:
        with self._lock:
            self._close_requested = False

    def snapshot(self) -> ProgressSnapshot:
        with self._lock:
            elapsed = max(0.0, time.monotonic() - self._started_monotonic)
            return ProgressSnapshot(
                percent=self._percent,
                stage=self._stage,
                status=self._status,
                message=self._message,
                detail=self._detail,
                elapsed_sec=elapsed,
                close_requested=self._close_requested,
            )


def _clamp_percent(value: int | float) -> int:
    try:
        iv = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, min(100, iv))


def format_elapsed_ja(seconds: float) -> str:
    """Format elapsed seconds matching scripts/progress_window_common.ps1."""
    total = max(0, int(seconds))
    if total >= 60:
        mins, rem = divmod(total, 60)
        return f"経過時間: {mins}分{rem:02d}秒"
    return f"経過時間: {total}秒"


def write_startup_progress_file(
    file_path: Path,
    *,
    percent: int,
    stage: str,
    status: str,
    message: str,
    detail: str = "",
    error_message: str = "",
    log_path: Path | str = "",
) -> bool:
    """Atomically write ``startup_progress.json`` in legacy PS1-compatible schema."""
    try:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        clamped = _clamp_percent(percent)
        payload = {
            "percent": clamped,
            "stage": str(stage),
            "status": str(status),
            "message": str(message),
            "detail": str(detail),
            "error": str(error_message),
            "log_path": str(log_path) if log_path else "",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        raw = json.dumps(payload, ensure_ascii=False, indent=2)
        tmp = file_path.with_name(f".{file_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(raw, encoding="utf-8")
        os.replace(tmp, file_path)
        return True
    except Exception as exc:
        logger.debug("startup_progress.json 書き込み失敗 (非致命的): %s", exc)
        return False


def read_recent_starting_progress(
    runtime_dir: Path,
    *,
    max_age_sec: float = RECENT_STARTUP_MAX_AGE_SEC,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Return parsed ``startup_progress.json`` if an instance is actively starting."""
    progress_path = runtime_dir / STARTUP_PROGRESS_FILENAME
    if not progress_path.is_file():
        return None
    try:
        raw = progress_path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    if data.get("status") != "starting":
        return None
    updated_raw = data.get("updated_at")
    if not isinstance(updated_raw, str) or not updated_raw.strip():
        return None
    try:
        ts_str = updated_raw.strip()
        if ts_str.endswith("Z"):
            ts_str = ts_str[:-1] + "+00:00"
        updated_dt = datetime.fromisoformat(ts_str)
        if updated_dt.tzinfo is None:
            updated_dt = updated_dt.replace(tzinfo=timezone.utc)
        ref_now = now if now is not None else datetime.now(timezone.utc)
        age_sec = (ref_now - updated_dt.astimezone(timezone.utc)).total_seconds()
    except Exception:
        return None
    if -5.0 <= age_sec < max_age_sec:
        return data
    return None


def is_tkinter_available() -> bool:
    """Return True if ``tkinter`` appears importable in this Python runtime."""
    try:
        return importlib.util.find_spec("tkinter") is not None
    except Exception:
        return False


class _TkProgressWindow:
    """Tkinter progress splash window running on a dedicated GUI thread."""

    def __init__(
        self,
        *,
        state: _ProgressState,
        title: str = WINDOW_TITLE,
        header_text: str = WINDOW_HEADER,
    ) -> None:
        self._state = state
        self._title = title
        self._header_text = header_text
        self._ready_event = threading.Event()
        self._init_ok = False
        self._aborted = False
        self._thread: threading.Thread | None = None

    def start(self, timeout_sec: float = 1.0) -> bool:
        self._thread = threading.Thread(
            target=self._run_loop,
            name="pb-startup-progress-tk",
            daemon=True,
        )
        self._thread.start()
        if not self._ready_event.wait(timeout=timeout_sec):
            self._aborted = True
            self._state.request_close()
            return False
        return self._init_ok

    def close(self, timeout_sec: float = 2.5) -> None:
        self._state.request_close()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout_sec)

    def _run_loop(self) -> None:
        root = None
        try:
            import tkinter as tk

            root = tk.Tk()
            root.title(self._title)
            root.configure(bg="#f8fafc")
            root.resizable(False, False)
            try:
                root.attributes("-topmost", True)
            except Exception:
                pass

            screen_w = root.winfo_screenwidth()
            screen_h = root.winfo_screenheight()
            pos_x = max(0, (screen_w - _WINDOW_WIDTH) // 2)
            pos_y = max(0, (screen_h - _WINDOW_HEIGHT) // 2)
            root.geometry(f"{_WINDOW_WIDTH}x{_WINDOW_HEIGHT}+{pos_x}+{pos_y}")

            def _on_wm_delete() -> None:
                if self._state.snapshot().close_requested:
                    root.destroy()

            root.protocol("WM_DELETE_WINDOW", _on_wm_delete)

            accent = tk.Frame(root, bg="#2563eb", height=5, bd=0, highlightthickness=0)
            accent.place(x=0, y=0, width=_WINDOW_WIDTH, height=5)

            lbl_header = tk.Label(
                root,
                text=self._header_text,
                font=("Yu Gothic UI", 12, "bold"),
                fg="#0f172a",
                bg="#f8fafc",
                anchor="w",
            )
            lbl_header.place(x=22, y=18, width=374, height=28)

            lbl_percent = tk.Label(
                root,
                text="0%",
                font=("Yu Gothic UI", 17, "bold"),
                fg="#2563eb",
                bg="#f8fafc",
                anchor="e",
            )
            lbl_percent.place(x=398, y=13, width=80, height=34)

            lbl_message = tk.Label(
                root,
                text="",
                font=("Yu Gothic UI", 10, "bold"),
                fg="#1e293b",
                bg="#f8fafc",
                anchor="w",
            )
            lbl_message.place(x=22, y=54, width=456, height=24)

            bar_width = 456
            bar_height = 22
            canvas = tk.Canvas(
                root,
                width=bar_width,
                height=bar_height,
                bg="#e2e8f0",
                bd=0,
                highlightthickness=1,
                highlightbackground="#cbd5e1",
            )
            canvas.place(x=22, y=84, width=bar_width, height=bar_height)
            bar_rect = canvas.create_rectangle(0, 0, 0, bar_height, fill="#2563eb", outline="")

            lbl_detail = tk.Label(
                root,
                text="",
                font=("Yu Gothic UI", 9),
                fg="#475569",
                bg="#f8fafc",
                anchor="nw",
                justify="left",
                wraplength=456,
            )
            lbl_detail.place(x=22, y=114, width=456, height=62)

            lbl_elapsed = tk.Label(
                root,
                text="経過時間: 0秒",
                font=("Yu Gothic UI", 9),
                fg="#64748b",
                bg="#f8fafc",
                anchor="w",
            )
            lbl_elapsed.place(x=22, y=187, width=350, height=22)

            last_state: tuple[int, str, str, str, int] | None = None

            def _apply_snapshot(snap: ProgressSnapshot) -> None:
                nonlocal last_state
                elapsed_int = int(snap.elapsed_sec)
                key = (snap.percent, snap.message, snap.detail, snap.status, elapsed_int)
                if key == last_state:
                    return
                last_state = key

                is_ready = snap.status in ("ready", "completed")
                accent_color = "#16a34a" if is_ready else "#2563eb"
                detail_color = "#166534" if is_ready else "#475569"

                accent.configure(bg=accent_color)
                lbl_percent.configure(text=f"{snap.percent}%", fg=accent_color)
                lbl_message.configure(text=snap.message)
                lbl_detail.configure(text=snap.detail, fg=detail_color)
                lbl_elapsed.configure(text=format_elapsed_ja(elapsed_int))

                fill_w = int(round(bar_width * (snap.percent / 100.0)))
                canvas.coords(bar_rect, 0, 0, max(0, fill_w), bar_height)
                canvas.itemconfigure(bar_rect, fill=accent_color)

            def _poll() -> None:
                snap = self._state.snapshot()
                if snap.close_requested or self._aborted:
                    try:
                        root.destroy()
                    except Exception:
                        pass
                    return
                _apply_snapshot(snap)
                root.after(80, _poll)

            snap = self._state.snapshot()
            if snap.close_requested or self._aborted:
                root.destroy()
                self._init_ok = True
                self._ready_event.set()
                return

            _apply_snapshot(snap)
            root.update_idletasks()
            root.update()
            self._init_ok = True
            self._ready_event.set()
            root.after(80, _poll)
            root.mainloop()
        except Exception as exc:
            logger.debug("tkinter 進捗ウィンドウの起動に失敗しました: %s", exc)
            if root is not None:
                try:
                    root.destroy()
                except Exception:
                    pass
            self._init_ok = False
            self._ready_event.set()


def _win32_rgb(r: int, g: int, b: int) -> int:
    return (int(r) & 0xFF) | ((int(g) & 0xFF) << 8) | ((int(b) & 0xFF) << 16)


class _Win32ProgressWindow:
    """Pure ctypes Win32 GDI progress window fallback (no Tcl/Tk required)."""

    _WM_DESTROY = 0x0002
    _WM_PAINT = 0x000F
    _WM_CLOSE = 0x0010
    _WM_ERASEBKGND = 0x0014
    _WM_TIMER = 0x0113
    _WM_APP_CLOSE = 0x8001

    _CS_HREDRAW = 0x0002
    _CS_VREDRAW = 0x0001
    _WS_OVERLAPPED = 0x00000000
    _WS_CAPTION = 0x00C00000
    _WS_SYSMENU = 0x00080000
    _WS_MINIMIZEBOX = 0x00020000
    _WS_EX_TOPMOST = 0x00000008
    _SW_SHOWNORMAL = 1
    _SM_CXSCREEN = 0
    _SM_CYSCREEN = 1
    _SC_CLOSE = 0xF060
    _MF_BYCOMMAND = 0x00000000
    _MF_GRAYED = 0x00000001
    _TRANSPARENT = 1
    _SRCCOPY = 0x00CC0020
    _DT_LEFT = 0x00000000
    _DT_TOP = 0x00000000
    _DT_RIGHT = 0x00000002
    _DT_WORDBREAK = 0x00000010
    _DT_SINGLELINE = 0x00000020
    _DT_END_ELLIPSIS = 0x00008000
    _FW_NORMAL = 400
    _FW_BOLD = 700
    _DEFAULT_CHARSET = 1
    _CLEARTYPE_QUALITY = 5

    def __init__(
        self,
        *,
        state: _ProgressState,
        title: str = WINDOW_TITLE,
        header_text: str = WINDOW_HEADER,
    ) -> None:
        self._state = state
        self._title = title
        self._header_text = header_text
        self._ready_event = threading.Event()
        self._init_ok = False
        self._aborted = False
        self._hwnd: int | None = None
        self._thread: threading.Thread | None = None
        self._wndproc_ref: Any = None
        self._user32: Any = None

    def start(self, timeout_sec: float = 1.0) -> bool:
        if os.name != "nt":
            return False
        self._thread = threading.Thread(
            target=self._run_loop,
            name="pb-startup-progress-win32",
            daemon=True,
        )
        self._thread.start()
        if not self._ready_event.wait(timeout=timeout_sec):
            self._aborted = True
            self._state.request_close()
            return False
        return self._init_ok

    def close(self, timeout_sec: float = 2.5) -> None:
        self._state.request_close()
        hwnd = self._hwnd
        if hwnd and self._user32 is not None:
            try:
                self._user32.PostMessageW(ctypes.wintypes.HWND(hwnd), self._WM_APP_CLOSE, 0, 0)
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout_sec)

    def _run_loop(self) -> None:
        from ctypes import wintypes

        lresult_t = ctypes.c_ssize_t
        wndproc_t = ctypes.WINFUNCTYPE(
            lresult_t,
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        )

        class _WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("style", wintypes.UINT),
                ("lpfnWndProc", wndproc_t),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON),
            ]

        class _PAINTSTRUCT(ctypes.Structure):
            _fields_ = [
                ("hdc", wintypes.HDC),
                ("fErase", wintypes.BOOL),
                ("rcPaint", wintypes.RECT),
                ("fRestore", wintypes.BOOL),
                ("fIncUpdate", wintypes.BOOL),
                ("rgbReserved", ctypes.c_byte * 32),
            ]

        class _MSG(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("message", wintypes.UINT),
                ("wParam", wintypes.WPARAM),
                ("lParam", wintypes.LPARAM),
                ("time", wintypes.DWORD),
                ("pt", wintypes.POINT),
            ]

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._user32 = user32

        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE

        user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
        user32.LoadIconW.restype = wintypes.HICON
        user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
        user32.LoadCursorW.restype = wintypes.HANDLE
        user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        user32.RegisterClassExW.restype = wintypes.ATOM
        user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
        user32.UnregisterClassW.restype = wintypes.BOOL
        user32.AdjustWindowRectEx.argtypes = [
            ctypes.POINTER(wintypes.RECT),
            wintypes.DWORD,
            wintypes.BOOL,
            wintypes.DWORD,
        ]
        user32.AdjustWindowRectEx.restype = wintypes.BOOL
        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        user32.GetSystemMetrics.restype = ctypes.c_int
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            wintypes.HMENU,
            wintypes.HINSTANCE,
            wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.GetSystemMenu.argtypes = [wintypes.HWND, wintypes.BOOL]
        user32.GetSystemMenu.restype = wintypes.HMENU
        user32.EnableMenuItem.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT]
        user32.EnableMenuItem.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.UpdateWindow.argtypes = [wintypes.HWND]
        user32.UpdateWindow.restype = wintypes.BOOL
        user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
        user32.SetTimer.restype = ctypes.c_size_t
        user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
        user32.KillTimer.restype = wintypes.BOOL
        user32.InvalidateRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT), wintypes.BOOL]
        user32.InvalidateRect.restype = wintypes.BOOL
        user32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
        user32.BeginPaint.restype = wintypes.HDC
        user32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
        user32.EndPaint.restype = wintypes.BOOL
        user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetClientRect.restype = wintypes.BOOL
        user32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
        user32.FillRect.restype = ctypes.c_int
        user32.DrawTextW.argtypes = [
            wintypes.HDC,
            wintypes.LPCWSTR,
            ctypes.c_int,
            ctypes.POINTER(wintypes.RECT),
            wintypes.UINT,
        ]
        user32.DrawTextW.restype = ctypes.c_int
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        user32.PostQuitMessage.restype = None
        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = lresult_t
        user32.GetMessageW.argtypes = [ctypes.POINTER(_MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = wintypes.BOOL
        user32.TranslateMessage.argtypes = [ctypes.POINTER(_MSG)]
        user32.TranslateMessage.restype = wintypes.BOOL
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(_MSG)]
        user32.DispatchMessageW.restype = lresult_t

        gdi32.CreateSolidBrush.argtypes = [wintypes.COLORREF]
        gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteObject.restype = wintypes.BOOL
        gdi32.DeleteDC.argtypes = [wintypes.HDC]
        gdi32.DeleteDC.restype = wintypes.BOOL
        gdi32.BitBlt.argtypes = [
            wintypes.HDC,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HDC,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.DWORD,
        ]
        gdi32.BitBlt.restype = wintypes.BOOL
        gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
        gdi32.SetBkMode.restype = ctypes.c_int
        gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
        gdi32.SetTextColor.restype = wintypes.COLORREF
        gdi32.CreateFontW.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPCWSTR,
        ]
        gdi32.CreateFontW.restype = wintypes.HFONT

        def _make_font(pt: int, bold: bool) -> Any:
            px = -int(round(pt * 96 / 72))
            weight = self._FW_BOLD if bold else self._FW_NORMAL
            return gdi32.CreateFontW(
                px,
                0,
                0,
                0,
                weight,
                0,
                0,
                0,
                self._DEFAULT_CHARSET,
                0,
                0,
                self._CLEARTYPE_QUALITY,
                0,
                "Yu Gothic UI",
            )

        fonts = {
            "header": _make_font(12, True),
            "percent": _make_font(17, True),
            "message": _make_font(10, True),
            "detail": _make_font(9, False),
        }
        last_render_key: tuple[int, str, str, str, int] | None = None
        hinstance = kernel32.GetModuleHandleW(None)
        class_name = f"PaperBridgeStartupSplash_{os.getpid()}_{threading.get_ident()}"

        def _fill_rect_rgb(hdc: Any, left: int, top: int, right: int, bottom: int, rgb: int) -> None:
            rc = wintypes.RECT(left, top, right, bottom)
            brush = gdi32.CreateSolidBrush(rgb)
            if brush:
                user32.FillRect(hdc, ctypes.byref(rc), brush)
                gdi32.DeleteObject(brush)

        def _draw_text(
            hdc: Any,
            text: str,
            font: Any,
            color: int,
            left: int,
            top: int,
            right: int,
            bottom: int,
            flags: int,
        ) -> None:
            old_font = gdi32.SelectObject(hdc, font) if font else None
            gdi32.SetTextColor(hdc, color)
            rc = wintypes.RECT(left, top, right, bottom)
            user32.DrawTextW(hdc, text, -1, ctypes.byref(rc), flags)
            if old_font:
                gdi32.SelectObject(hdc, old_font)

        def _paint(hwnd: Any) -> None:
            ps = _PAINTSTRUCT()
            hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
            if not hdc:
                return
            try:
                client = wintypes.RECT()
                user32.GetClientRect(hwnd, ctypes.byref(client))
                cw = max(1, client.right - client.left)
                ch = max(1, client.bottom - client.top)

                mem_dc = gdi32.CreateCompatibleDC(hdc)
                bmp = gdi32.CreateCompatibleBitmap(hdc, cw, ch)
                old_bmp = gdi32.SelectObject(mem_dc, bmp)
                try:
                    snap = self._state.snapshot()
                    is_ready = snap.status in ("ready", "completed")
                    accent_rgb = _win32_rgb(22, 163, 74) if is_ready else _win32_rgb(37, 99, 235)
                    detail_rgb = _win32_rgb(22, 101, 52) if is_ready else _win32_rgb(71, 85, 105)

                    _fill_rect_rgb(mem_dc, 0, 0, cw, ch, _win32_rgb(248, 250, 252))
                    _fill_rect_rgb(mem_dc, 0, 0, cw, 5, accent_rgb)
                    gdi32.SetBkMode(mem_dc, self._TRANSPARENT)

                    _draw_text(
                        mem_dc,
                        self._header_text,
                        fonts["header"],
                        _win32_rgb(15, 23, 42),
                        22,
                        18,
                        396,
                        46,
                        self._DT_LEFT | self._DT_TOP | self._DT_SINGLELINE | self._DT_END_ELLIPSIS,
                    )
                    _draw_text(
                        mem_dc,
                        f"{snap.percent}%",
                        fonts["percent"],
                        accent_rgb,
                        398,
                        13,
                        478,
                        47,
                        self._DT_RIGHT | self._DT_TOP | self._DT_SINGLELINE,
                    )
                    _draw_text(
                        mem_dc,
                        snap.message,
                        fonts["message"],
                        _win32_rgb(30, 41, 59),
                        22,
                        54,
                        478,
                        78,
                        self._DT_LEFT | self._DT_TOP | self._DT_SINGLELINE | self._DT_END_ELLIPSIS,
                    )

                    _fill_rect_rgb(mem_dc, 22, 84, 478, 106, _win32_rgb(226, 232, 240))
                    fill_right = 22 + int(round(456 * (snap.percent / 100.0)))
                    if fill_right > 22:
                        _fill_rect_rgb(mem_dc, 22, 84, min(478, fill_right), 106, accent_rgb)

                    _draw_text(
                        mem_dc,
                        snap.detail,
                        fonts["detail"],
                        detail_rgb,
                        22,
                        114,
                        478,
                        176,
                        self._DT_LEFT | self._DT_TOP | self._DT_WORDBREAK | self._DT_END_ELLIPSIS,
                    )
                    _draw_text(
                        mem_dc,
                        format_elapsed_ja(snap.elapsed_sec),
                        fonts["detail"],
                        _win32_rgb(100, 116, 139),
                        22,
                        187,
                        478,
                        210,
                        self._DT_LEFT | self._DT_TOP | self._DT_SINGLELINE,
                    )

                    gdi32.BitBlt(hdc, 0, 0, cw, ch, mem_dc, 0, 0, self._SRCCOPY)
                finally:
                    gdi32.SelectObject(mem_dc, old_bmp)
                    gdi32.DeleteObject(bmp)
                    gdi32.DeleteDC(mem_dc)
            finally:
                user32.EndPaint(hwnd, ctypes.byref(ps))

        def _wndproc(hwnd: Any, msg: int, wparam: int, lparam: int) -> int:
            nonlocal last_render_key
            if msg == self._WM_ERASEBKGND:
                return 1
            if msg == self._WM_PAINT:
                _paint(hwnd)
                return 0
            if msg == self._WM_TIMER:
                snap = self._state.snapshot()
                if snap.close_requested or self._aborted:
                    user32.KillTimer(hwnd, 1)
                    user32.DestroyWindow(hwnd)
                    return 0
                key = (snap.percent, snap.message, snap.detail, snap.status, int(snap.elapsed_sec))
                if key != last_render_key:
                    last_render_key = key
                    user32.InvalidateRect(hwnd, None, False)
                return 0
            if msg == self._WM_APP_CLOSE:
                user32.KillTimer(hwnd, 1)
                user32.DestroyWindow(hwnd)
                return 0
            if msg == self._WM_CLOSE:
                if self._state.snapshot().close_requested or self._aborted:
                    user32.KillTimer(hwnd, 1)
                    user32.DestroyWindow(hwnd)
                return 0
            if msg == self._WM_DESTROY:
                user32.KillTimer(hwnd, 1)
                user32.PostQuitMessage(0)
                return 0
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        self._wndproc_ref = wndproc_t(_wndproc)
        registered = False
        try:
            wcex = _WNDCLASSEXW()
            wcex.cbSize = ctypes.sizeof(_WNDCLASSEXW)
            wcex.style = self._CS_HREDRAW | self._CS_VREDRAW
            wcex.lpfnWndProc = self._wndproc_ref
            wcex.cbClsExtra = 0
            wcex.cbWndExtra = 0
            wcex.hInstance = hinstance
            wcex.hIcon = user32.LoadIconW(None, ctypes.c_void_p(32512))
            wcex.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32512))
            wcex.hbrBackground = None
            wcex.lpszMenuName = None
            wcex.lpszClassName = class_name
            wcex.hIconSm = None

            if not user32.RegisterClassExW(ctypes.byref(wcex)):
                self._init_ok = False
                self._ready_event.set()
                return
            registered = True

            style = self._WS_OVERLAPPED | self._WS_CAPTION | self._WS_SYSMENU | self._WS_MINIMIZEBOX
            ex_style = self._WS_EX_TOPMOST
            adj = wintypes.RECT(0, 0, _WINDOW_WIDTH, _WINDOW_HEIGHT)
            user32.AdjustWindowRectEx(ctypes.byref(adj), style, False, ex_style)
            win_w = adj.right - adj.left
            win_h = adj.bottom - adj.top
            pos_x = max(0, (user32.GetSystemMetrics(self._SM_CXSCREEN) - win_w) // 2)
            pos_y = max(0, (user32.GetSystemMetrics(self._SM_CYSCREEN) - win_h) // 2)

            hwnd = user32.CreateWindowExW(
                ex_style,
                class_name,
                self._title,
                style,
                pos_x,
                pos_y,
                win_w,
                win_h,
                None,
                None,
                hinstance,
                None,
            )
            if not hwnd:
                self._init_ok = False
                self._ready_event.set()
                return

            self._hwnd = int(hwnd)
            sys_menu = user32.GetSystemMenu(hwnd, False)
            if sys_menu:
                user32.EnableMenuItem(sys_menu, self._SC_CLOSE, self._MF_BYCOMMAND | self._MF_GRAYED)

            snap = self._state.snapshot()
            if snap.close_requested or self._aborted:
                user32.DestroyWindow(hwnd)
                self._init_ok = True
                self._ready_event.set()
                return

            user32.ShowWindow(hwnd, self._SW_SHOWNORMAL)
            user32.UpdateWindow(hwnd)
            user32.SetTimer(hwnd, 1, 100, None)
            self._init_ok = True
            self._ready_event.set()

            msg = _MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:
            logger.debug("Win32 進捗ウィンドウの起動に失敗しました: %s", exc)
            self._init_ok = False
            self._ready_event.set()
        finally:
            self._hwnd = None
            for f in fonts.values():
                if f:
                    try:
                        gdi32.DeleteObject(f)
                    except Exception:
                        pass
            if registered:
                try:
                    user32.UnregisterClassW(class_name, hinstance)
                except Exception:
                    pass


def create_progress_window(
    *,
    state: _ProgressState,
    title: str = WINDOW_TITLE,
    header_text: str = WINDOW_HEADER,
) -> ProgressWindowBackend | None:
    """Create and start a progress window using tkinter first, then Win32 ctypes."""
    if is_tkinter_available():
        tk_win = _TkProgressWindow(state=state, title=title, header_text=header_text)
        try:
            if tk_win.start():
                return tk_win
        except Exception as exc:
            logger.debug("tkinter 進捗ウィンドウ起動例外: %s", exc)

    if os.name == "nt":
        w32_win = _Win32ProgressWindow(state=state, title=title, header_text=header_text)
        try:
            if w32_win.start():
                return w32_win
        except Exception as exc:
            logger.debug("Win32 進捗ウィンドウ起動例外: %s", exc)

    return None


class StartupProgressController:
    """Coordinates startup splash window lifecycle and ``startup_progress.json``."""

    def __init__(
        self,
        *,
        runtime_dir: Path,
        log_path: Path | str = "",
        show_window: bool = True,
        window_factory: Callable[..., ProgressWindowBackend | None] | None = None,
    ) -> None:
        self.runtime_dir = runtime_dir
        self.progress_path = runtime_dir / STARTUP_PROGRESS_FILENAME
        self.log_path = str(log_path) if log_path else ""
        self.show_window = show_window
        self._window_factory = window_factory or create_progress_window
        self._state = _ProgressState()
        self._window: ProgressWindowBackend | None = None
        self._last_percent = 0
        self._last_status = "starting"

    @property
    def has_active_window(self) -> bool:
        return self._window is not None

    @property
    def last_status(self) -> str:
        return self._last_status

    def start(
        self,
        *,
        percent: int = 5,
        stage: str = "init",
        message: str = "起動環境を準備しています...",
        detail: str = "初期化中（完了すると自動でアプリ画面が開きます）",
    ) -> None:
        self._state.reset_close_request()
        self.update(percent=percent, stage=stage, message=message, detail=detail, status="starting")
        self._open_window_if_needed()

    def reopen_window(
        self,
        *,
        percent: int,
        stage: str,
        message: str,
        detail: str = "",
    ) -> None:
        self._state.reset_close_request()
        self.update(percent=percent, stage=stage, message=message, detail=detail, status="starting")
        self._open_window_if_needed()

    def _open_window_if_needed(self) -> None:
        if not self.show_window or self._window is not None:
            return
        try:
            self._window = self._window_factory(
                state=self._state,
                title=WINDOW_TITLE,
                header_text=WINDOW_HEADER,
            )
        except Exception as exc:
            logger.warning("起動進捗ウィンドウの表示に失敗しました（起動は継続します）: %s", exc)
            self._window = None

    def update(
        self,
        *,
        percent: int,
        stage: str,
        message: str,
        detail: str = "",
        status: str = "starting",
    ) -> None:
        clamped = _clamp_percent(percent)
        self._last_percent = clamped
        self._last_status = status
        self._state.update(
            percent=clamped,
            stage=stage,
            status=status,
            message=message,
            detail=detail,
        )
        write_startup_progress_file(
            self.progress_path,
            percent=clamped,
            stage=stage,
            status=status,
            message=message,
            detail=detail,
            log_path=self.log_path,
        )

    def complete(
        self,
        *,
        message: str = "起動が完了しました！",
        detail: str = "",
    ) -> None:
        self.update(
            percent=100,
            stage="ready",
            status="ready",
            message=message,
            detail=detail,
        )

    def fail(self, title: str, error_message: str) -> None:
        self.close_window()
        self._last_status = "failed"
        self._state.update(
            percent=self._last_percent,
            stage="failed",
            status="failed",
            message=title,
            detail=error_message,
        )
        write_startup_progress_file(
            self.progress_path,
            percent=self._last_percent,
            stage="failed",
            status="failed",
            message=title,
            detail=error_message,
            error_message=error_message,
            log_path=self.log_path,
        )

    def cancel(self, message: str = "起動を中止しました", detail: str = "") -> None:
        self.close_window()
        self._last_status = "cancelled"
        self._state.update(
            percent=self._last_percent,
            stage="cancelled",
            status="cancelled",
            message=message,
            detail=detail,
        )
        write_startup_progress_file(
            self.progress_path,
            percent=self._last_percent,
            stage="cancelled",
            status="cancelled",
            message=message,
            detail=detail,
            log_path=self.log_path,
        )

    def close_window(self) -> None:
        win = self._window
        self._window = None
        self._state.request_close()
        if win is not None:
            try:
                win.close()
            except Exception as exc:
                logger.debug("起動進捗ウィンドウのクローズ中に例外 (無視): %s", exc)
