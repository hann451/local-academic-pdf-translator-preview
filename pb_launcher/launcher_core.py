"""Windows GUI launcher for PaperBridge Local (pythonw direct execution).

Key guarantees:
- Never writes into the installation directory; all config, DB, logs, and lock
  files reside under ``%LOCALAPPDATA%\\PaperBridgeLocal`` (or
  ``PAPERBRIDGE_RUNTIME_DIR``), while GGUF models live in a user-selectable
  directory (defaulting to ``%LOCALAPPDATA%\\PaperBridgeLocal\\models``).
- Enforces single-instance execution using ``backend.api.instance_lock.SingleInstanceLock``.
- Binds both ``llama-server`` and FastAPI strictly to ``127.0.0.1``.
- Guides first-time users to model selection/download + PLaMo license agreement
  (via ``scripts/model_setup.ps1`` or Web UI setup mode) without bundling GGUF weights.
- Waits for health checks on ``llama-server`` (with Vulkan -> CPU fallback) and
  FastAPI before opening the UI window.
- Assigns child server processes to a Windows Job Object (``KILL_ON_JOB_CLOSE``)
  so ``llama-server`` and the backend never survive an unexpected launcher exit.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from backend.api.instance_lock import SingleInstanceLock, SingleInstanceLockError  # noqa: E402
from backend.config import AppConfig, generate_llama_api_key, sanitize_no_proxy_env  # noqa: E402
from backend.models.registry import ModelRegistryManager  # noqa: E402
from backend.models.server_process import (  # noqa: E402
    LlamaServerProcessManager,
    build_llama_server_launch_args,
)
from pb_launcher.job_object import WindowsJobObject  # noqa: E402
from pb_launcher.startup_progress import (  # noqa: E402
    StartupProgressController,
    read_recent_starting_progress,
)

LOOPBACK_HOST = "127.0.0.1"
DEFAULT_BACKEND_PORT = 8080
DEFAULT_LLAMA_PORT = 8000
UNFINISHED_JOB_STATES = (
    "created",
    "preflight",
    "parsing",
    "awaiting_review",
    "translating",
    "validating",
    "typesetting",
)

_CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_CTRL_BREAK_EVENT = getattr(signal, "CTRL_BREAK_EVENT", 1)

_MB_OK = 0x00000000
_MB_YESNO = 0x00000004
_MB_ICONERROR = 0x00000010
_MB_ICONQUESTION = 0x00000020
_MB_ICONWARNING = 0x00000030
_MB_ICONINFORMATION = 0x00000040
_IDYES = 6

logger = logging.getLogger("paperbridge.launcher")


def _configure_stdio_and_logging(logs_dir: Path) -> Path:
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / "launcher.log"
    if sys.stdout is None:
        sys.stdout = open(logs_dir / "launcher.stdout.log", "a", encoding="utf-8", errors="replace", buffering=1)
    if sys.stderr is None:
        sys.stderr = open(logs_dir / "launcher.stderr.log", "a", encoding="utf-8", errors="replace", buffering=1)

    logging.basicConfig(
        level=logging.INFO,
        format="[%(asctime)s] [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[logging.FileHandler(log_path, encoding="utf-8")],
        force=True,
    )
    return log_path


def _msgbox(title: str, message: str, flags: int = _MB_OK | _MB_ICONINFORMATION) -> int:
    if os.name == "nt":
        try:
            return int(ctypes.windll.user32.MessageBoxW(0, str(message), str(title), int(flags)))
        except Exception:
            pass
    print(f"[{title}] {message}", file=sys.stderr, flush=True)
    return 0


def _show_error(title: str, message: str, *, no_browser: bool = False) -> None:
    logger.error("%s: %s", title, message)
    if not no_browser:
        _msgbox(title, message, _MB_OK | _MB_ICONERROR)


def _python_console_executable() -> Path:
    """Return python.exe sibling of pythonw.exe for hidden child uvicorn execution."""
    cur = Path(sys.executable)
    if cur.name.lower() == "pythonw.exe":
        cand = cur.with_name("python.exe")
        if cand.is_file():
            return cand
    return cur


def _is_port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((LOOPBACK_HOST, int(port))) == 0


def _http_get_status(url: str, timeout: float = 1.5) -> tuple[bool, int | None]:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            code = int(resp.status)
            return (200 <= code < 300), code
    except urllib.error.HTTPError as exc:
        return False, int(exc.code)
    except Exception:
        return False, None


def _http_get_ok(url: str, timeout: float = 1.5) -> bool:
    ok, _ = _http_get_status(url, timeout=timeout)
    return ok


def _wait_for_http_or_exit(
    proc: subprocess.Popen[Any],
    url: str,
    timeout_sec: float,
    err_log_path: Path,
    on_tick: Callable[[float, int | None], None] | None = None,
) -> tuple[bool, bool, int | None, str]:
    start = time.monotonic()
    deadline = start + timeout_sec
    last_tick = -1.0
    while time.monotonic() < deadline:
        rc = proc.poll()
        if rc is not None:
            return False, True, int(rc), _read_log_tail(err_log_path)
        ok, status_code = _http_get_status(url, timeout=1.5)
        if ok:
            return True, False, None, ""
        now = time.monotonic()
        if on_tick is not None and (last_tick < 0 or (now - last_tick) >= 0.3):
            last_tick = now
            try:
                on_tick(now - start, status_code)
            except Exception:
                pass
        time.sleep(0.3)
    return False, False, None, _read_log_tail(err_log_path)


def _read_log_tail(path: Path, max_lines: int = 15) -> str:
    if not path.is_file():
        return ""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-max_lines:])
    except Exception:
        return ""


def _find_edge_executable() -> str | None:
    if os.name != "nt":
        return None
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        / "Microsoft"
        / "Edge"
        / "Application"
        / "msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Microsoft"
        / "Edge"
        / "Application"
        / "msedge.exe",
        Path(os.environ.get("LOCALAPPDATA", ""))
        / "Microsoft"
        / "Edge"
        / "Application"
        / "msedge.exe",
    ]
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe",
        ) as key:
            val, _ = winreg.QueryValueEx(key, "")
            if isinstance(val, str) and Path(val).is_file():
                return val
    except Exception:
        pass
    return None


def _count_edge_processes_for_profile(edge_profile_dir: Path) -> int:
    if os.name != "nt":
        return 0
    env = os.environ.copy()
    env["PB_EDGE_PROFILE"] = str(edge_profile_dir)
    ps_cmd = (
        "$p = $env:PB_EDGE_PROFILE; "
        "$c = @(Get-CimInstance -ClassName Win32_Process -Filter \"Name = 'msedge.exe'\" -ErrorAction SilentlyContinue | "
        "Where-Object { $_.CommandLine -and ($_.CommandLine.IndexOf($p, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) }).Count; "
        "Write-Output $c"
    )
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", ps_cmd],
            env=env,
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
            creationflags=_CREATE_NO_WINDOW,
        )
        out = (proc.stdout or "").strip()
        return int(out) if out.isdigit() else 0
    except Exception:
        return 0


def _open_app_window_only(app_url: str, edge_profile_dir: Path) -> subprocess.Popen[Any] | None:
    edge_exe = _find_edge_executable()
    if edge_exe:
        edge_profile_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            edge_exe,
            f"--user-data-dir={edge_profile_dir}",
            f"--app={app_url}",
            "--start-maximized",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        logger.info("Edge 専用ウィンドウを起動します: %s", app_url)
        return subprocess.Popen(cmd)
    logger.warning("Microsoft Edge が見つからないため既定ブラウザで開きます: %s", app_url)
    webbrowser.open(app_url)
    return None


def _wait_app_window_close(
    app_url: str,
    edge_profile_dir: Path,
    backend_proc: subprocess.Popen[Any],
    on_window_launched: Callable[[], None] | None = None,
) -> None:
    edge_proc = _open_app_window_only(app_url, edge_profile_dir)
    if edge_proc is None:
        if on_window_launched is not None:
            try:
                on_window_launched()
            except Exception:
                pass
        _msgbox(
            "PaperBridge Local 実行中",
            f"ブラウザで PaperBridge Local を開きました ({app_url})。\n\n"
            "利用を終えてサーバーを停止するときは「OK」を押してください。",
            _MB_OK | _MB_ICONINFORMATION,
        )
        return

    time.sleep(0.9)
    if on_window_launched is not None:
        try:
            on_window_launched()
        except Exception:
            pass
    while True:
        if backend_proc.poll() is not None:
            logger.warning("バックエンドが終了したため待機を終了します。")
            return
        if edge_proc.poll() is None:
            time.sleep(0.6)
            continue
        if _count_edge_processes_for_profile(edge_profile_dir) > 0:
            time.sleep(0.7)
            continue
        logger.info("Edge アプリウィンドウが閉じられました。")
        return


def _check_unfinished_jobs(runtime_dir: Path) -> tuple[int, str]:
    """Mirror scripts/check_active_jobs.py exit codes: 0=none, 1=unfinished, 2=no DB, 3=error."""
    db_path = runtime_dir / "db" / "paperbridge.sqlite3"
    if not db_path.is_file():
        return 2, "DB 未作成"
    uri = f"file:{urllib.request.pathname2url(str(db_path))}?mode=ro"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        cur = conn.cursor()
        placeholders = ",".join("?" for _ in UNFINISHED_JOB_STATES)
        cur.execute(
            f"SELECT id, state, document_id FROM jobs WHERE state IN ({placeholders})",
            UNFINISHED_JOB_STATES,
        )
        rows = cur.fetchall()
        if rows:
            summary = "\n".join(f"  job_id={r[0]}, state={r[1]}" for r in rows[:10])
            return 1, f"未完了ジョブ数: {len(rows)}\n{summary}"
        return 0, "未完了ジョブなし"
    except Exception as exc:
        return 3, f"DB 読み取りエラー: {exc}"
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _launch_model_setup_ui(runtime_dir: Path) -> int:
    script_path = APP_ROOT / "scripts" / "model_setup.ps1"
    if not script_path.is_file():
        raise FileNotFoundError(f"モデル設定スクリプトが見つかりません: {script_path}")
    env = os.environ.copy()
    env["PAPERBRIDGE_PACKAGED"] = "1"
    env["PAPERBRIDGE_RUNTIME_DIR"] = str(runtime_dir)
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-WindowStyle",
        "Hidden",
        "-STA",
        "-File",
        str(script_path),
        "-UserDataDir",
        str(runtime_dir),
    ]
    proc = subprocess.run(
        cmd,
        cwd=str(APP_ROOT),
        env=env,
        creationflags=_CREATE_NO_WINDOW,
        check=False,
    )
    return int(proc.returncode)


def _write_llama_state_file(
    runtime_dir: Path,
    *,
    pid: int,
    port: int,
    exe_path: Path,
    model_path: Path,
    model_alias: str,
    registration_id: str,
    compute_mode: str,
) -> None:
    state_path = runtime_dir / "llama_server_state.json"
    payload = {
        "pid": int(pid),
        "port": int(port),
        "executable_path": str(exe_path),
        "model_path": str(model_path),
        "model_alias": model_alias,
        "registration_id": registration_id,
        "compute_mode": compute_mode,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    tmp = state_path.with_name(f".{state_path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, state_path)


def _stop_process_gracefully(proc: subprocess.Popen[Any] | None, label: str, timeout_sec: float = 5.0) -> None:
    if proc is None or proc.poll() is not None:
        return
    logger.info("プロセス終了を要求します [%s] (PID=%s)", label, proc.pid)
    graceful_requested = False
    try:
        if proc.stdin is not None:
            try:
                proc.stdin.close()
                graceful_requested = True
            except Exception as exc:
                logger.debug("stdin クローズ失敗 [%s]: %s", label, exc)
        if not graceful_requested:
            if os.name == "nt":
                try:
                    os.kill(proc.pid, _CTRL_BREAK_EVENT)
                    graceful_requested = True
                except Exception:
                    logger.info(
                        "CTRL_BREAK_EVENT を送信できないため強制終了 (terminate) を要求します [%s] (PID=%s)",
                        label,
                        proc.pid,
                    )
                    proc.terminate()
            else:
                proc.terminate()
                graceful_requested = True
        proc.wait(timeout=timeout_sec)
        if graceful_requested:
            logger.info("プロセス通常終了 [%s] (code=%s)", label, proc.returncode)
        else:
            logger.info("プロセス終了完了 (terminate) [%s] (code=%s)", label, proc.returncode)
        return
    except subprocess.TimeoutExpired:
        logger.warning("タイムアウトのため強制終了します [%s] (PID=%s)", label, proc.pid)
    except Exception as exc:
        logger.warning("終了待機中に例外 [%s]: %s", label, exc)
    try:
        proc.kill()
        proc.wait(timeout=3.0)
    except Exception:
        pass


def _spawn_hidden_server(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    out_log: Path,
    err_log: Path,
    job_obj: WindowsJobObject,
    use_stdin_pipe: bool = False,
) -> subprocess.Popen[Any]:
    out_log.parent.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "env": env,
        "stdin": subprocess.PIPE if use_stdin_pipe else subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = _CREATE_NEW_PROCESS_GROUP | _CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True

    with out_log.open("ab") as out_f, err_log.open("ab") as err_f:
        proc = subprocess.Popen(cmd, stdout=out_f, stderr=err_f, **kwargs)
    job_obj.assign_process(proc)
    return proc


def _run_launcher(args: argparse.Namespace) -> int:
    sys.dont_write_bytecode = True
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    os.environ["PAPERBRIDGE_PACKAGED"] = "1"
    sanitize_no_proxy_env()
    cfg = AppConfig(host=LOOPBACK_HOST, port=int(args.port))
    runtime_dir = cfg.runtime_dir
    logs_dir = runtime_dir / "logs"
    _configure_stdio_and_logging(logs_dir)

    backend_port = int(args.port)
    llama_port = int(args.llama_port)
    app_url = f"http://{LOOPBACK_HOST}:{backend_port}/"
    session_health_url = f"http://{LOOPBACK_HOST}:{backend_port}/api/auth/session"
    edge_profile_dir = runtime_dir / "edge_profile"

    # Single-instance lock (reuses backend.api.instance_lock.SingleInstanceLock)
    lock = SingleInstanceLock(runtime_dir)
    try:
        lock.acquire()
    except SingleInstanceLockError as exc:
        logger.info("既存インスタンスを検出しました: %s", exc)
        if not args.no_browser:
            for _ in range(5):
                if _http_get_ok(session_health_url, timeout=1.0):
                    _open_app_window_only(app_url, edge_profile_dir)
                    return 0
                time.sleep(0.4)
            sp = read_recent_starting_progress(runtime_dir)
            if sp is not None:
                logger.info(
                    "起動中インスタンスへの重複クリックを検知しました (%s%%: %s)。",
                    sp.get("percent"),
                    sp.get("message"),
                )
                _msgbox(
                    "PaperBridge Local - 起動中です",
                    f"PaperBridge Local は現在起動中です（{sp.get('percent')}%：{sp.get('message')}）。\n\n"
                    "起動完了までそのままお待ちください。完了すると自動的にアプリ画面が開きます。",
                    _MB_OK | _MB_ICONINFORMATION,
                )
                return 1
            _msgbox(
                "PaperBridge Local - 多重起動の防止",
                f"PaperBridge Local は既にこのデータ保存先 ({runtime_dir}) で起動中、"
                "または起動・終了処理の途中です。",
                _MB_OK | _MB_ICONINFORMATION,
            )
        return 1

    job_obj = WindowsJobObject()
    llama_proc: subprocess.Popen[Any] | None = None
    backend_proc: subprocess.Popen[Any] | None = None
    registry = ModelRegistryManager(
        runtime_dir=runtime_dir,
        catalog_path=cfg.model_catalog_path,
        managed_models_dir=cfg.effective_models_dir,
    )
    progress = StartupProgressController(
        runtime_dir=runtime_dir,
        log_path=logs_dir / "launcher.log",
        show_window=not args.no_browser,
    )

    def _fail_and_show(title: str, message: str) -> int:
        progress.fail(title, message)
        _show_error(title, message, no_browser=args.no_browser)
        return 1

    try:
        logger.info("=== PaperBridge Local パッケージ版起動開始 (AppRoot=%s, RuntimeDir=%s) ===", APP_ROOT, runtime_dir)
        cfg.ensure_directories()
        progress.start(
            percent=5,
            stage="init",
            message="起動環境を準備しています...",
            detail="初期化中（完了すると自動でアプリ画面が開きます）",
        )

        progress.update(
            percent=12,
            stage="check_env",
            message="実行環境と必須ツールを確認しています...",
            detail="frontend / llama.cpp を確認中",
        )
        frontend_index = APP_ROOT / "frontend" / "dist" / "index.html"
        if not frontend_index.is_file():
            return _fail_and_show(
                "構成エラー",
                f"ビルド済みフロントエンドが見つかりません:\n{frontend_index}",
            )

        # First-run model provisioning + license consent flow
        progress.update(
            percent=18,
            stage="verify_model",
            message="翻訳モデルを確認・検証しています...",
            detail="登録済みモデルと設定を確認中",
        )
        active_reg, active_cat = registry.get_active_model()
        need_model_setup = args.setup_model or active_reg is None or not active_reg.is_usable
        ui_only_setup_mode = False

        if need_model_setup:
            if args.no_browser and not args.setup_model:
                logger.info("NoBrowser モードかつモデル未設定のため Web UI セットアップモードで起動します。")
                ui_only_setup_mode = True
            else:
                logger.info("モデル未設定または設定指定のため model_setup.ps1 を起動します。")
                progress.close_window()
                progress.update(
                    percent=22,
                    stage="model_setup",
                    message="翻訳モデルの初期設定を待機しています...",
                    detail="モデル設定画面での操作を待機中",
                )
                rc_setup = _launch_model_setup_ui(runtime_dir)
                # Refresh config & registry after model_setup.ps1 (user may have changed models_dir)
                cfg = AppConfig(host=LOOPBACK_HOST, port=backend_port)
                registry = ModelRegistryManager(
                    runtime_dir=runtime_dir,
                    catalog_path=cfg.model_catalog_path,
                    managed_models_dir=cfg.effective_models_dir,
                )
                active_reg, active_cat = registry.get_active_model()
                if active_reg is None or not active_reg.is_usable:
                    if args.setup_model and rc_setup != 0:
                        progress.cancel("モデル設定がキャンセルされました")
                        return 0
                    ans = _msgbox(
                        "翻訳モデルが未設定です",
                        "有効な翻訳モデル (PLaMo GGUF) がまだ設定されていません。\n\n"
                        "このままアプリ画面を開き、Web UI（画面1 / 画面4）からモデルのダウンロード・"
                        "ライセンス同意・既存 GGUF 登録を行いますか？\n"
                        "（「いいえ」を選ぶと終了します）",
                        _MB_YESNO | _MB_ICONQUESTION,
                    )
                    if ans != _IDYES:
                        progress.cancel("翻訳モデル未設定のため起動を中止しました")
                        return 0
                    ui_only_setup_mode = True
                progress.reopen_window(
                    percent=34,
                    stage="model_ready",
                    message="翻訳モデルの確認が完了しました",
                    detail="起動処理を続行しています",
                )

        if ui_only_setup_mode:
            display_name = "Web UI セットアップモード"
            progress.update(
                percent=34,
                stage="model_ready",
                message="Web UI セットアップモードで起動します",
                detail="ブラウザ上で翻訳モデルを設定できます",
            )
        else:
            display_name = (
                (active_reg.display_name if active_reg else "")
                or (active_cat.display_name if active_cat else "")
                or (active_reg.catalog_model_id if active_reg else "")
                or "翻訳モデル"
            )
            progress.update(
                percent=34,
                stage="model_ready",
                message="翻訳モデルの確認が完了しました",
                detail=display_name,
            )

        # Port availability checks (127.0.0.1 fixed)
        port_detail = (
            f"アプリポート {backend_port}"
            if ui_only_setup_mode
            else f"推論ポート {llama_port} / アプリポート {backend_port}"
        )
        progress.update(
            percent=38,
            stage="check_ports",
            message="ローカルポートを確認しています...",
            detail=port_detail,
        )
        if _is_port_in_use(backend_port):
            return _fail_and_show(
                "ポート競合エラー",
                f"アプリ用ポート {LOOPBACK_HOST}:{backend_port} は既に他のプロセスが使用中です。",
            )
        if not ui_only_setup_mode and _is_port_in_use(llama_port):
            return _fail_and_show(
                "ポート競合エラー",
                f"推論サーバー用ポート {LOOPBACK_HOST}:{llama_port} は既に他のプロセスが使用中です。",
            )

        srv_mgr = LlamaServerProcessManager(
            config=cfg,
            registry=registry,
            project_root=APP_ROOT,
        )
        vulkan_exe, cpu_exe = srv_mgr._resolve_server_executables()
        launched_mode = "setup"
        llama_api_key = (
            os.environ.get("PAPERBRIDGE_LLAMA_API_KEY")
            or os.environ.get("LLAMA_API_KEY")
            or ""
        ).strip() or generate_llama_api_key()
        cfg.llama_api_key = llama_api_key

        # Start llama-server (Vulkan -> CPU fallback) when an active usable model exists
        if not ui_only_setup_mode and active_reg is not None:
            if vulkan_exe is None and cpu_exe is None:
                return _fail_and_show(
                    "推論バイナリ不足",
                    "llama-server.exe (Vulkan / CPU) が見つかりませんでした。",
                )

            llama_out = logs_dir / "llama-server.out.log"
            llama_err = logs_dir / "llama-server.err.log"
            llama_health_url = f"http://{LOOPBACK_HOST}:{llama_port}/health"
            model_path = Path(active_reg.file_path)
            launched_exe: Path | None = None
            launched_mode = "vulkan"

            if not args.cpu and vulkan_exe is not None:
                v_args = build_llama_server_launch_args(
                    model_path=model_path,
                    catalog_model=active_cat,
                    port=llama_port,
                    host=LOOPBACK_HOST,
                    use_cpu=False,
                )
                logger.info("llama-server (Vulkan) を起動します: %s", vulkan_exe)
                progress.update(
                    percent=42,
                    stage="starting_llama",
                    message="推論サーバー (Vulkan GPU) を起動しています...",
                    detail=f"{display_name} の起動を開始しています",
                )
                llama_env = os.environ.copy()
                llama_env["LLAMA_API_KEY"] = llama_api_key
                llama_proc = _spawn_hidden_server(
                    [str(vulkan_exe), *v_args],
                    cwd=vulkan_exe.parent,
                    env=llama_env,
                    out_log=llama_out,
                    err_log=llama_err,
                    job_obj=job_obj,
                )
                vulkan_loading = {"seen": False}

                def _on_vulkan_tick(elapsed_sec: float, status_code: int | None) -> None:
                    if status_code == 503:
                        vulkan_loading["seen"] = True
                    pct = min(68, 44 + int(elapsed_sec * 2.2))
                    if vulkan_loading["seen"]:
                        progress.update(
                            percent=pct,
                            stage="loading_model",
                            message="モデルを読み込んでいます...",
                            detail=f"{display_name} を読み込み中... ({elapsed_sec:.0f}秒経過)",
                        )
                    else:
                        progress.update(
                            percent=pct,
                            stage="starting_llama",
                            message="推論サーバー (Vulkan GPU) を起動しています...",
                            detail=f"{display_name} を準備中... ({elapsed_sec:.0f}秒経過)",
                        )

                ready, exited, code, err_tail = _wait_for_http_or_exit(
                    llama_proc,
                    llama_health_url,
                    timeout_sec=45.0,
                    err_log_path=llama_err,
                    on_tick=_on_vulkan_tick,
                )
                if ready:
                    launched_exe = vulkan_exe
                    launched_mode = "vulkan"
                else:
                    logger.warning("Vulkan 推論サーバー起動失敗 (exited=%s, code=%s)。CPU へフォールバックします。\n%s", exited, code, err_tail)
                    _stop_process_gracefully(llama_proc, "llama-server (Vulkan)")
                    llama_proc = None
                    if cpu_exe is not None:
                        progress.update(
                            percent=48,
                            stage="starting_llama_cpu",
                            message="CPU モードへ切り替えて再起動しています...",
                            detail="GPU 起動に非対応のため CPU 版推論サーバーを使用します",
                        )

            if llama_proc is None:
                if cpu_exe is None:
                    return _fail_and_show(
                        "推論サーバー起動エラー",
                        f"Vulkan 推論サーバーを起動できず、CPU バイナリも見つかりませんでした。\n\nログ: {llama_err}",
                    )
                c_args = build_llama_server_launch_args(
                    model_path=model_path,
                    catalog_model=active_cat,
                    port=llama_port,
                    host=LOOPBACK_HOST,
                    use_cpu=True,
                )
                logger.info("llama-server (CPU) を起動します: %s", cpu_exe)
                progress.update(
                    percent=50,
                    stage="starting_llama_cpu",
                    message="推論サーバー (CPU 専用) を起動しています...",
                    detail=f"{display_name} の起動を開始しています",
                )
                llama_env_cpu = os.environ.copy()
                llama_env_cpu["LLAMA_API_KEY"] = llama_api_key
                llama_proc = _spawn_hidden_server(
                    [str(cpu_exe), *c_args],
                    cwd=cpu_exe.parent,
                    env=llama_env_cpu,
                    out_log=llama_out,
                    err_log=llama_err,
                    job_obj=job_obj,
                )
                cpu_loading = {"seen": False}

                def _on_cpu_tick(elapsed_sec: float, status_code: int | None) -> None:
                    if status_code == 503:
                        cpu_loading["seen"] = True
                    pct = min(68, 52 + int(elapsed_sec * 1.5))
                    if cpu_loading["seen"]:
                        progress.update(
                            percent=pct,
                            stage="loading_model",
                            message="モデルを読み込んでいます...",
                            detail=f"{display_name} (CPU) を読み込み中... ({elapsed_sec:.0f}秒経過)",
                        )
                    else:
                        progress.update(
                            percent=pct,
                            stage="starting_llama_cpu",
                            message="推論サーバー (CPU 専用) を起動しています...",
                            detail=f"{display_name} を準備中... ({elapsed_sec:.0f}秒経過)",
                        )

                ready, exited, code, err_tail = _wait_for_http_or_exit(
                    llama_proc,
                    llama_health_url,
                    timeout_sec=60.0,
                    err_log_path=llama_err,
                    on_tick=_on_cpu_tick,
                )
                if not ready:
                    return _fail_and_show(
                        "推論サーバー起動エラー",
                        f"CPU 推論サーバーが起動しませんでした (exited={exited}, code={code})。\n\n"
                        f"ログ末尾:\n{err_tail}\n\n詳細: {llama_err}",
                    )
                launched_exe = cpu_exe
                launched_mode = "cpu"

            mode_label = "CPU専用" if launched_mode == "cpu" else "Vulkan GPU"
            progress.update(
                percent=72,
                stage="llama_ready",
                message="推論サーバー・モデルの準備が完了しました",
                detail=f"{display_name} ({mode_label})",
            )

            if launched_exe is not None:
                alias = (
                    active_cat.launch_settings.alias
                    if active_cat is not None
                    else "plamo-3-translate"
                )
                try:
                    _write_llama_state_file(
                        runtime_dir,
                        pid=int(llama_proc.pid),
                        port=llama_port,
                        exe_path=launched_exe,
                        model_path=model_path,
                        model_alias=alias,
                        registration_id=active_reg.registration_id,
                        compute_mode=launched_mode,
                    )
                    registry.mark_runtime_verified(
                        active_reg.registration_id,
                        launch_verified=True,
                        translation_verified=False,
                    )
                except Exception as exc:
                    logger.warning("llama_server_state.json / verified 保存に失敗 (非致命的): %s", exc)

        # Start FastAPI backend strictly on 127.0.0.1
        backend_env = os.environ.copy()
        backend_env["PAPERBRIDGE_PACKAGED"] = "1"
        backend_env["PAPERBRIDGE_STDIN_SHUTDOWN"] = "1"
        backend_env["PAPERBRIDGE_RUNTIME_DIR"] = str(runtime_dir)
        backend_env["PAPERBRIDGE_MODELS_DIR"] = str(cfg.effective_models_dir)
        backend_env["PAPERBRIDGE_HOST"] = LOOPBACK_HOST
        backend_env["PAPERBRIDGE_PORT"] = str(backend_port)
        backend_env["PAPERBRIDGE_LLAMA_BASE_URL"] = f"http://{LOOPBACK_HOST}:{llama_port}/v1"
        backend_env["PAPERBRIDGE_LLAMA_API_KEY"] = llama_api_key
        if vulkan_exe is not None:
            backend_env["PAPERBRIDGE_LLAMA_SERVER_EXE"] = str(vulkan_exe)
        if cpu_exe is not None:
            backend_env["PAPERBRIDGE_LLAMA_CPU_SERVER_EXE"] = str(cpu_exe)
        backend_env["PYTHONDONTWRITEBYTECODE"] = "1"
        backend_env["PYTHONUTF8"] = "1"
        backend_env["PYTHONIOENCODING"] = "utf-8"

        backend_out = logs_dir / "backend.out.log"
        backend_err = logs_dir / "backend.err.log"
        py_exe = _python_console_executable()
        logger.info("バックエンドを起動します (%s): %s", app_url, py_exe)
        progress.update(
            percent=76,
            stage="starting_backend",
            message="バックエンドサーバーを起動しています...",
            detail=f"FastAPI サーバーを起動中 (ポート {backend_port})",
        )
        backend_proc = _spawn_hidden_server(
            [str(py_exe), "-B", "-m", "pb_launcher._backend_runner", "--port", str(backend_port)],
            cwd=APP_ROOT,
            env=backend_env,
            out_log=backend_out,
            err_log=backend_err,
            job_obj=job_obj,
            use_stdin_pipe=True,
        )

        def _on_backend_tick(elapsed_sec: float, _status_code: int | None) -> None:
            pct = min(92, 78 + int(elapsed_sec * 3.0))
            progress.update(
                percent=pct,
                stage="waiting_backend",
                message="バックエンドを起動しています...",
                detail=f"Web UI とデータベースを初期化中... ({elapsed_sec:.0f}秒経過)",
            )

        ready, exited, code, err_tail = _wait_for_http_or_exit(
            backend_proc,
            session_health_url,
            timeout_sec=45.0,
            err_log_path=backend_err,
            on_tick=_on_backend_tick,
        )
        if not ready:
            return _fail_and_show(
                "バックエンド起動エラー",
                f"バックエンドサーバーが起動しませんでした (exited={exited}, code={code})。\n\n"
                f"ログ末尾:\n{err_tail}\n\n詳細: {backend_err}",
            )

        logger.info("バックエンド準備完了: %s", app_url)

        if args.no_browser:
            progress.complete(
                message="起動が完了しました (NoBrowser)",
                detail=f"{display_name} ({launched_mode})",
            )
            print(f"READY_BACKEND_URL={app_url}", flush=True)
            print(f"READY_LLAMA_URL=http://{LOOPBACK_HOST}:{llama_port}", flush=True)
            try:
                while backend_proc.poll() is None:
                    time.sleep(0.5)
            except KeyboardInterrupt:
                pass
            return 0

        progress.update(
            percent=95,
            stage="opening_window",
            message="アプリ画面を開いています...",
            detail="専用ブラウザウィンドウを起動しています",
        )

        def _on_first_window_launched() -> None:
            progress.complete(
                message="起動が完了しました！",
                detail=f"{display_name} ({launched_mode})",
            )
            time.sleep(0.4)
            progress.close_window()

        # Open Edge app window and guard against closing while jobs are unfinished
        first_window = True
        while True:
            _wait_app_window_close(
                app_url,
                edge_profile_dir,
                backend_proc,
                on_window_launched=_on_first_window_launched if first_window else None,
            )
            first_window = False
            if backend_proc.poll() is not None:
                break
            job_rc, job_msg = _check_unfinished_jobs(runtime_dir)
            logger.info("未完了ジョブ確認 (rc=%s): %s", job_rc, job_msg)
            if job_rc in (0, 2):
                break
            title = "進行中ジョブの確認" if job_rc == 1 else "ジョブ確認エラー"
            ans = _msgbox(
                title,
                f"{job_msg}\n\nウィンドウを再表示して作業を続けますか？\n"
                "（「いいえ」を選ぶとサーバーを停止して終了します）",
                _MB_YESNO | _MB_ICONWARNING,
            )
            if ans != _IDYES:
                break
        return 0

    finally:
        exc_val = sys.exc_info()[1]
        if exc_val is not None and progress.last_status == "starting":
            progress.fail("PaperBridge Local 起動エラー", str(exc_val))
        else:
            progress.close_window()
        logger.info("終了処理を開始します...")
        _stop_process_gracefully(backend_proc, "backend (uvicorn)", timeout_sec=6.0)
        _stop_process_gracefully(llama_proc, "llama-server", timeout_sec=6.0)
        try:
            # Also stop any llama-server that Web UI may have restarted via LlamaServerProcessManager
            LlamaServerProcessManager(
                config=cfg,
                registry=registry,
                project_root=APP_ROOT,
            ).stop_running_server()
        except Exception as exc:
            logger.warning("再起動済み llama-server の停止確認中に例外: %s", exc)
        job_obj.close()
        lock.release()
        logger.info("=== PaperBridge Local 終了 ===")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="paperbridge-launcher")
    parser.add_argument("--cpu", action="store_true", help="Force CPU-only llama-server (-ngl 0)")
    parser.add_argument("--port", type=int, default=DEFAULT_BACKEND_PORT, help="Backend loopback port")
    parser.add_argument("--llama-port", type=int, default=DEFAULT_LLAMA_PORT, help="llama-server loopback port")
    parser.add_argument("--no-browser", action="store_true", help="Do not launch browser UI")
    parser.add_argument("--setup-model", action="store_true", help="Open model setup UI before launching")
    args = parser.parse_args(argv)

    try:
        return _run_launcher(args)
    except Exception as exc:
        logger.exception("ランチャーで予期しないエラーが発生しました")
        _show_error(
            "PaperBridge Local 起動エラー",
            f"予期しないエラーが発生しました:\n{exc}",
            no_browser=args.no_browser,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
