"""Unit & ASGI security tests for P1 hardening items."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse
from starlette.websockets import WebSocket, WebSocketDisconnect

from backend.api.app import LocalhostHostValidationMiddleware, create_app
from backend.config import AppConfig
from backend.models.catalog import load_model_catalog
from backend.models.registry import ModelRegistryManager
from backend.models.server_process import (
    LlamaServerProcessManager,
    build_llama_server_launch_args,
)
from backend.translation.adapters.llama_cpp_adapter import LlamaCppPlamoAdapter


def test_allowed_origins_built_from_configured_port(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_default = AppConfig(runtime_dir=tmp_path / "rt1")
    assert cfg_default.allowed_origins == [
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:8080",
        "http://localhost:8080",
    ]

    cfg_custom = AppConfig(runtime_dir=tmp_path / "rt2", port=18080)
    assert cfg_custom.allowed_origins == [
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:18080",
        "http://localhost:18080",
    ]

    monkeypatch.setenv("PAPERBRIDGE_PORT", "19090")
    cfg_env = AppConfig(runtime_dir=tmp_path / "rt3")
    assert "http://127.0.0.1:19090" in cfg_env.allowed_origins
    assert "http://localhost:19090" in cfg_env.allowed_origins
    assert "http://127.0.0.1:8080" not in cfg_env.allowed_origins

    cfg_explicit = AppConfig(runtime_dir=tmp_path / "rt4", port=18080, allowed_origins=["http://localhost:3000"])
    assert cfg_explicit.allowed_origins == ["http://localhost:3000"]


def test_llama_adapter_bearer_auth_and_unauthenticated_compat(tmp_path: Path) -> None:
    seen_auth_headers: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth_headers.append(request.headers.get("authorization"))
        if request.url.path.endswith("/v1/models"):
            return httpx.Response(200, json={"data": [{"id": "plamo-3-translate"}]})
        if request.url.path.endswith("/props"):
            return httpx.Response(200, json={"model_alias": "plamo-3-translate"})
        if request.url.path.endswith("/v1/completions"):
            return httpx.Response(
                200,
                json={"choices": [{"text": "テスト翻訳", "finish_reason": "stop"}], "usage": {"prompt_tokens": 5, "completion_tokens": 3}},
            )
        return httpx.Response(404)

    # 1. With API key configured -> Authorization: Bearer <key> sent on /models, /props, /completions
    cfg_auth = AppConfig(runtime_dir=tmp_path / "rt_auth", llama_api_key="secret-llama-key-123")
    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        adapter = LlamaCppPlamoAdapter(config=cfg_auth, http_client=http_client)
        health = adapter.check_health()
        assert health["status"] == "connected"
        res = adapter.translate_segment("Hello world.")
        assert res.translated_text == "テスト翻訳"

    assert seen_auth_headers == [
        "Bearer secret-llama-key-123",
        "Bearer secret-llama-key-123",
        "Bearer secret-llama-key-123",
    ]

    # 2. Without API key configured -> no Authorization header (backward compatibility)
    seen_auth_headers.clear()
    cfg_no_auth = AppConfig(runtime_dir=tmp_path / "rt_noauth", llama_api_key="")
    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        adapter2 = LlamaCppPlamoAdapter(config=cfg_no_auth, http_client=http_client)
        assert adapter2.check_health()["status"] == "connected"
        adapter2.translate_segment("Hello world.")

    assert seen_auth_headers == [None, None, None]

    # 3. 401 Unauthorized from llama-server surfaces clear diagnostic message
    def unauth_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "Invalid API Key"}})

    with httpx.Client(transport=httpx.MockTransport(unauth_handler)) as http_client:
        adapter3 = LlamaCppPlamoAdapter(config=cfg_auth, http_client=http_client)
        health3 = adapter3.check_health()
        assert health3["status"] == "model_load_failed"
        assert "API キー" in str(health3["detail"])


def test_server_process_passes_llama_api_key_via_env_not_cli_args(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cat = load_model_catalog()
    m08 = cat.get_model("plamo-3-translate-0.8b-q4_k_m")
    assert m08 is not None
    default_args = build_llama_server_launch_args(
        model_path=tmp_path / "m.gguf",
        catalog_model=m08,
        port=8000,
    )
    assert "--api-key" not in default_args


    # _spawn_llama_process injects LLAMA_API_KEY via env and drops stale env when empty
    cfg = AppConfig(runtime_dir=tmp_path / "rt_spawn", llama_api_key="env-secret-key")
    cfg.ensure_directories()
    mgr = ModelRegistryManager(runtime_dir=cfg.runtime_dir)
    pm = LlamaServerProcessManager(config=cfg, registry=mgr)

    captured_popen: list[dict[str, Any]] = []

    class _DummyPopen:
        pid = 54321

    def fake_popen(cmd, **kwargs):
        captured_popen.append({"cmd": cmd, "env": kwargs.get("env")})
        return _DummyPopen()

    monkeypatch.setattr("backend.models.server_process.subprocess.Popen", fake_popen)
    exe = tmp_path / "llama-server"
    exe.write_bytes(b"")
    pm._spawn_llama_process(
        exe_path=exe,
        args=default_args,
        out_log=tmp_path / "out.log",
        err_log=tmp_path / "err.log",
    )
    assert len(captured_popen) == 1
    assert "--api-key" not in captured_popen[0]["cmd"]
    assert captured_popen[0]["env"]["LLAMA_API_KEY"] == "env-secret-key"

    monkeypatch.setenv("LLAMA_API_KEY", "stale-inherited-key")
    cfg_empty = AppConfig(runtime_dir=tmp_path / "rt_spawn_empty")
    cfg_empty.llama_api_key = ""
    pm_empty = LlamaServerProcessManager(config=cfg_empty, registry=mgr)
    pm_empty._spawn_llama_process(
        exe_path=exe,
        args=default_args,
        out_log=tmp_path / "out2.log",
        err_log=tmp_path / "err2.log",
    )
    assert "LLAMA_API_KEY" not in captured_popen[1]["env"]


def test_host_validation_middleware_dns_rebinding_http_websocket_and_cors_order(
    tmp_path: Path,
) -> None:
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir(parents=True)
    (dist_dir / "index.html").write_text("<html>ok</html>", encoding="utf-8")

    cfg = AppConfig(runtime_dir=tmp_path / "rt_sec", port=18080)
    cfg.ensure_directories()
    app = create_app(config=cfg, session_token="tok-sec", frontend_dist_dir=dist_dir)

    @app.websocket("/_test_ws")
    async def _test_ws(ws: WebSocket) -> None:
        await ws.accept()
        await ws.send_text("pong")
        await ws.close()

    # Valid loopback host:port (including uppercase LOCALHOST) passes
    with TestClient(app, base_url="http://127.0.0.1:18080") as client:
        assert client.get("/").status_code == 200
        assert client.get("/api/auth/session").status_code == 200
        assert client.get("/api/auth/session", headers={"Host": "LOCALHOST:18080"}).status_code == 200

        # DNS rebinding / invalid Host headers rejected with 403 immediately
        bad_hosts = [
            "evil.example.com",
            "evil.example.com:18080",
            "127.0.0.1",
            "localhost",
            "127.0.0.1:8080",
            "localhost:8080",
            "localhost.:18080",
            "127.0.0.1.:18080",
            "localhost:18080.",
            "testserver",
            "127.0.0.1:18080 ",
        ]
        for bad_host in bad_hosts:
            r = client.get(
                "/api/auth/session",
                headers={"Host": bad_host, "Origin": "http://127.0.0.1:18080"},
            )
            assert r.status_code == 403, f"Expected 403 for Host={bad_host!r}, got {r.status_code}"
            # Must execute OUTSIDE CORS so CORS headers are never emitted on rejected Host
            assert "access-control-allow-origin" not in {k.lower() for k in r.headers.keys()}

        # WebSocket rejects disallowed Host (403 denial) and allows exact loopback Host
        with pytest.raises(WebSocketDenialResponse) as ws_bad:
            with client.websocket_connect("/_test_ws", headers={"Host": "evil.example.com:18080"}):
                pass
        assert ws_bad.value.status_code == 403

        with client.websocket_connect("/_test_ws", headers={"Host": "127.0.0.1:18080"}) as ws:
            assert ws.receive_text() == "pong"


@pytest.mark.asyncio
async def test_host_validation_asgi_multiple_missing_and_ws_close() -> None:
    reached = False

    async def dummy_app(scope, receive, send):
        nonlocal reached
        reached = True
        if scope["type"] == "http":
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok", "more_body": False})

    mw = LocalhostHostValidationMiddleware(dummy_app, port=8080)

    async def run_http(headers: list[tuple[bytes, bytes]]) -> tuple[int, bool]:
        nonlocal reached
        reached = False
        sent: list[dict[str, Any]] = []
        scope = {"type": "http", "headers": headers}
        await mw(scope, lambda: None, lambda msg: _append(sent, msg))
        return sent[0]["status"], reached

    async def _append(lst: list[dict[str, Any]], msg: dict[str, Any]) -> None:
        lst.append(msg)

    # Missing Host -> 403
    assert await run_http([]) == (403, False)
    # Multiple Host headers -> 403
    assert await run_http([(b"host", b"127.0.0.1:8080"), (b"host", b"evil.com:8080")]) == (403, False)
    assert await run_http([(b"host", b"127.0.0.1:8080"), (b"host", b"127.0.0.1:8080")]) == (403, False)
    # Valid Host -> reaches app
    assert await run_http([(b"host", b"127.0.0.1:8080")]) == (200, True)

    # WebSocket without http.response extension -> websocket.close(1008)
    ws_sent: list[dict[str, Any]] = []
    await mw(
        {"type": "websocket", "headers": [(b"host", b"evil.com:8080")]},
        lambda: None,
        lambda msg: _append(ws_sent, msg),
    )
    assert ws_sent == [{"type": "websocket.close", "code": 1008}]


def test_auth_session_hardening_and_non_browser_compat(tmp_path: Path) -> None:
    cfg = AppConfig(runtime_dir=tmp_path / "rt_sess", port=18080)
    cfg.ensure_directories()
    app = create_app(config=cfg, session_token="sess-secret")

    with TestClient(app, base_url="http://127.0.0.1:18080") as client:
        # 1. Non-browser CLI / launcher health check (no Origin, no Sec-Fetch-Site) succeeds with Cache-Control: no-store
        r_cli = client.get("/api/auth/session")
        assert r_cli.status_code == 200
        assert r_cli.headers.get("cache-control") == "no-store"
        assert r_cli.json()["token"] == "sess-secret"

        # 2. Same-origin browser fetch succeeds
        r_same = client.get(
            "/api/auth/session",
            headers={"Origin": "http://127.0.0.1:18080", "Sec-Fetch-Site": "same-origin"},
        )
        assert r_same.status_code == 200
        assert r_same.headers.get("cache-control") == "no-store"

        # 3. Null / empty / disallowed Origin rejected with 403
        for bad_origin in ("null", "NULL", "", "http://evil.example.com", "http://127.0.0.1:9999"):
            r_bad = client.get("/api/auth/session", headers={"Origin": bad_origin})
            assert r_bad.status_code == 403, f"Expected 403 for Origin={bad_origin!r}"
            assert r_bad.headers.get("cache-control") == "no-store"

        # 4. Non-same-origin Sec-Fetch-Site rejected with 403
        for bad_sfs in ("cross-site", "same-site", "none", ""):
            r_sfs = client.get("/api/auth/session", headers={"Sec-Fetch-Site": bad_sfs})
            assert r_sfs.status_code == 403, f"Expected 403 for Sec-Fetch-Site={bad_sfs!r}"
            assert r_sfs.headers.get("cache-control") == "no-store"


def test_delete_runtime_temp_data_returns_409_when_job_active(tmp_path: Path) -> None:
    cfg = AppConfig(runtime_dir=tmp_path / "rt_purge")
    cfg.ensure_directories()
    app = create_app(config=cfg, session_token="purge-tok")
    mgr = app.state.job_manager

    work_file = cfg.runtime_dir / "working" / "artifact.tmp"
    work_file.write_text("keep-while-running", encoding="utf-8")

    with TestClient(app, base_url="http://127.0.0.1:8080") as client:
        headers = {"X-PaperBridge-Token": "purge-tok"}

        with mgr._active_lock:
            mgr._active_jobs.add("job-active-purge")
        try:
            r_conflict = client.delete("/api/runtime/temp-data", headers=headers)
            assert r_conflict.status_code == 409
            assert work_file.is_file()
        finally:
            with mgr._active_lock:
                mgr._active_jobs.discard("job-active-purge")

        r_ok = client.delete("/api/runtime/temp-data", headers=headers)
        assert r_ok.status_code == 200
        assert r_ok.json()["status"] == "purged"
        assert not work_file.exists()
        assert (cfg.runtime_dir / "working").is_dir()


def test_apply_update_ps1_uses_sha_pinned_archive_url() -> None:
    ps1 = (Path(__file__).resolve().parent.parent.parent / "scripts" / "apply_update.ps1").read_text(
        encoding="utf-8"
    )
    assert "https://github.com/$Slug/archive/$resolvedSha.zip" in ps1


def test_single_instance_lock_test_module_collects_without_fcntl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "fcntl", None)  # type: ignore[arg-type]
    test_path = Path(__file__).resolve().parent / "test_single_instance_lock.py"
    spec = importlib.util.spec_from_file_location("_test_lock_win_sim", test_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.fcntl is None
