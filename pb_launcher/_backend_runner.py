"""Internal FastAPI/Uvicorn entry point invoked by ``pb_launcher/launcher.pyw``.

Runs strictly bound to ``127.0.0.1`` with ``enforce_single_instance=False``
because the parent launcher process already holds ``SingleInstanceLock``.
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
from pathlib import Path

import uvicorn

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from backend.api.app import create_app  # noqa: E402
from backend.config import AppConfig, sanitize_no_proxy_env  # noqa: E402


def _start_stdin_shutdown_watcher(server: uvicorn.Server) -> None:
    """Trigger graceful uvicorn shutdown when the launcher closes stdin pipe."""
    if os.environ.get("PAPERBRIDGE_STDIN_SHUTDOWN", "").strip() != "1":
        return
    if sys.stdin is None:
        return

    def _watch() -> None:
        try:
            # Blocks until parent writes/closes the pipe (or parent process exits).
            sys.stdin.read()
        except Exception:
            pass
        server.should_exit = True

    threading.Thread(target=_watch, name="pb-stdin-shutdown", daemon=True).start()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="paperbridge-backend-runner")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args(argv)

    sanitize_no_proxy_env()
    cfg = AppConfig(host="127.0.0.1", port=int(args.port))
    app = create_app(
        config=cfg,
        frontend_dist_dir=APP_ROOT / "frontend" / "dist",
        enforce_single_instance=False,
    )
    uvicorn_cfg = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=int(args.port),
        log_level="info",
        access_log=True,
    )
    server = uvicorn.Server(uvicorn_cfg)
    _start_stdin_shutdown_watcher(server)
    server.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
