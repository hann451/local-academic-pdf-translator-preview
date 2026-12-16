"""POSIX helper CLI for the shell setup/launcher scripts.

Reuses the backend's own registry, download manager, and llama-server
launch-argument builder so the shell scripts never re-implement app logic.

Run with the project virtualenv Python from anywhere:

    .venv/bin/python scripts/paperbridge_cli.py <subcommand> ...

Subcommands:
    active-model            Print the active model as JSON (exit 3 if none).
    llama-exes              Print resolved llama-server executables as JSON.
    llama-args              Print llama-server launch args, one per line.
    launcher-env            Print shell assignments for launcher.sh.
    download-model          Download + register a catalog model (with the
                            same license gate as the Windows wizard).
    stop-llama              Safely stop the currently running local llama-server.
    font-check              Print detected Japanese/math font paths as JSON.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.config import AppConfig, sanitize_no_proxy_env  # noqa: E402
from backend.models.registry import (  # noqa: E402
    ModelDownloadManager,
    ModelRegistryManager,
)


def _registry() -> tuple[AppConfig, ModelRegistryManager]:
    cfg = AppConfig()
    cfg.ensure_directories()
    return cfg, ModelRegistryManager(
        cfg.runtime_dir,
        cfg.model_catalog_path,
        managed_models_dir=cfg.effective_models_dir,
    )


def _active(registry: ModelRegistryManager):
    reg, cat = registry.get_active_model()
    return reg, cat


def cmd_active_model(_args: argparse.Namespace) -> int:
    _cfg, registry = _registry()
    reg, cat = _active(registry)
    if reg is None or not reg.is_usable:
        print("{}", flush=True)
        return 3
    payload = {
        "registration_id": reg.registration_id,
        "catalog_model_id": reg.catalog_model_id,
        "display_name": reg.display_name,
        "model_path": reg.file_path,
        "source_type": reg.source_type,
    }
    if cat is not None:
        payload["alias"] = cat.launch_settings.alias
        payload["parameter_size"] = cat.parameter_size
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def cmd_llama_exes(_args: argparse.Namespace) -> int:
    from backend.models.server_process import LlamaServerProcessManager

    cfg, registry = _registry()
    manager = LlamaServerProcessManager(cfg, registry, project_root=PROJECT_ROOT)
    vulkan_exe, cpu_exe = manager._resolve_server_executables()
    print(
        json.dumps(
            {
                "vulkan": str(vulkan_exe) if vulkan_exe else None,
                "cpu": str(cpu_exe) if cpu_exe else None,
            },
            ensure_ascii=False,
        )
    )
    return 0


def cmd_llama_args(args: argparse.Namespace) -> int:
    from backend.models.server_process import build_llama_server_launch_args

    _cfg, registry = _registry()
    reg, cat = _active(registry)
    if reg is None or cat is None or not reg.is_usable:
        print("no active usable model", file=sys.stderr)
        return 3
    launch_args = build_llama_server_launch_args(
        model_path=Path(reg.file_path),
        catalog_model=cat,
        port=args.port,
        use_cpu=args.cpu,
    )
    for a in launch_args:
        print(a)
    return 0


def cmd_launcher_env(_args: argparse.Namespace) -> int:
    from backend.models.server_process import LlamaServerProcessManager

    cfg, registry = _registry()
    reg, _cat = _active(registry)
    manager = LlamaServerProcessManager(cfg, registry, project_root=PROJECT_ROOT)
    vulkan_exe, cpu_exe = manager._resolve_server_executables()

    def q(value: str | None) -> str:
        if value is None:
            return "''"
        return "'" + value.replace("'", "'\\''") + "'"

    usable_model_path = reg.file_path if (reg is not None and reg.is_usable) else None
    print(f"RUNTIME_DIR={q(str(cfg.runtime_dir))}")
    print(f"MODEL_PATH={q(usable_model_path)}")
    print(f"VULKAN_EXE={q(str(vulkan_exe) if vulkan_exe else None)}")
    print(f"CPU_EXE={q(str(cpu_exe) if cpu_exe else None)}")
    return 0


def cmd_stop_llama(args: argparse.Namespace) -> int:
    from backend.models.server_process import LlamaServerProcessManager

    cfg, registry = _registry()
    if args.port is not None:
        cfg.llama_base_url = f"http://127.0.0.1:{args.port}/v1"
    manager = LlamaServerProcessManager(cfg, registry, project_root=PROJECT_ROOT)
    stopped = manager.stop_running_server()
    print(json.dumps({"stopped_pids": stopped}, ensure_ascii=False))
    return 0


_SIZE_ALIASES = {
    "0.8b": "0.8B",
    "2b": "2B",
    "8b": "8B",
}


def cmd_download_model(args: argparse.Namespace) -> int:
    _cfg, registry = _registry()
    catalog = registry.get_catalog()
    target_size = _SIZE_ALIASES[args.size]
    cat = next(
        (m for m in catalog.models if m.parameter_size == target_size), None
    )
    if cat is None:
        print(f"catalog model not found for size {args.size}", file=sys.stderr)
        return 2

    _catalog, snapshot = registry.get_registry_snapshot()
    for entry in snapshot.models:
        if entry.catalog_model_id == cat.model_id and entry.is_usable:
            if snapshot.active_model_id != entry.registration_id:
                registry.select_active_model(entry.registration_id)
            print(
                json.dumps(
                    {
                        "status": "already_registered",
                        "catalog_model_id": cat.model_id,
                        "model_path": entry.file_path,
                    },
                    ensure_ascii=False,
                )
            )
            return 0

    if cat.license.requires_agreement:
        print("=" * 60, file=sys.stderr)
        print(f"モデル: {cat.display_name}", file=sys.stderr)
        print(f"ライセンス: {cat.license.name}", file=sys.stderr)
        if cat.license.summary_ja:
            print(cat.license.summary_ja, file=sys.stderr)
        license_url = cat.license.url_ja or cat.license.model_card_url
        if license_url:
            print(f"原文: {license_url}", file=sys.stderr)
        print("=" * 60, file=sys.stderr)
        if not args.accept_license:
            if not sys.stdin.isatty():
                print(
                    "ライセンスへの同意が必要です。内容を確認のうえ "
                    "--accept-license を付けて再実行してください。",
                    file=sys.stderr,
                )
                return 4
            print(
                "上記の利用条件に同意しますか？ [y/N]: ",
                end="",
                file=sys.stderr,
                flush=True,
            )
            try:
                raw_answer = sys.stdin.readline()
            except EOFError:
                print("\n同意が得られなかったため中止しました。", file=sys.stderr)
                return 4
            except KeyboardInterrupt:
                print("\n中断しました。", file=sys.stderr)
                return 130
            if raw_answer == "":
                print("\n同意が得られなかったため中止しました。", file=sys.stderr)
                return 4
            answer = raw_answer.strip().lower()
            if answer not in ("y", "yes"):
                print("同意が得られなかったため中止しました。", file=sys.stderr)
                return 4

    manager = ModelDownloadManager(registry)
    job = manager.start_download(
        catalog_model_id=cat.model_id,
        license_accepted=True,
        set_active=True,
        background=True,
    )
    last_percent = -1.0
    try:
        while True:
            current = manager.get_download(job.download_id) or job
            if current.percent != last_percent:
                print(
                    f"\rダウンロード中: {current.percent:.0f}% "
                    f"({current.bytes_downloaded / 1e6:.0f} / "
                    f"{(current.total_bytes or 0) / 1e6:.0f} MB)",
                    end="",
                    file=sys.stderr,
                    flush=True,
                )
                last_percent = current.percent
            if current.status in ("completed", "failed", "canceled"):
                print("", file=sys.stderr)
                print(
                    json.dumps(
                        {
                            "status": current.status,
                            "catalog_model_id": cat.model_id,
                            "model_path": current.destination_path,
                            "error": current.error,
                        },
                        ensure_ascii=False,
                    )
                )
                return 0 if current.status == "completed" else 1
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("\nダウンロードを中断しています...", file=sys.stderr)
        try:
            manager.cancel_download(job.download_id)
        except Exception:
            pass
        return 130


def cmd_font_check(_args: argparse.Namespace) -> int:
    cfg = AppConfig()
    print(
        json.dumps(
            {
                "serif": str(cfg.font_serif_path) if cfg.font_serif_path else None,
                "sans": str(cfg.font_sans_path) if cfg.font_sans_path else None,
                "math": str(cfg.font_math_path) if cfg.font_math_path else None,
                "symbol": str(cfg.font_symbol_path) if cfg.font_symbol_path else None,
                "runtime_dir": str(cfg.runtime_dir),
            },
            ensure_ascii=False,
        )
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    sanitize_no_proxy_env()
    parser = argparse.ArgumentParser(prog="paperbridge_cli")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("active-model").set_defaults(fn=cmd_active_model)
    sub.add_parser("llama-exes").set_defaults(fn=cmd_llama_exes)

    p_args = sub.add_parser("llama-args")
    p_args.add_argument("--port", type=int, default=8000)
    p_args.add_argument("--cpu", action="store_true")
    p_args.set_defaults(fn=cmd_llama_args)

    sub.add_parser("launcher-env").set_defaults(fn=cmd_launcher_env)

    p_stop = sub.add_parser("stop-llama")
    p_stop.add_argument("--port", type=int, default=None)
    p_stop.set_defaults(fn=cmd_stop_llama)

    p_dl = sub.add_parser("download-model")
    p_dl.add_argument("--size", choices=sorted(_SIZE_ALIASES), default="0.8b")
    p_dl.add_argument("--accept-license", action="store_true")
    p_dl.set_defaults(fn=cmd_download_model)

    sub.add_parser("font-check").set_defaults(fn=cmd_font_check)

    args = parser.parse_args(argv)
    return int(args.fn(args))


if __name__ == "__main__":
    raise SystemExit(main())
