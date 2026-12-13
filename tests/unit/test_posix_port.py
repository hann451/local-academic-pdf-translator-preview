"""Hermetic unit tests for POSIX portability fixes (process manager, config, CLI)."""

from __future__ import annotations

import json
import os
import socket
import struct
import subprocess
import sys
import unicodedata
from pathlib import Path
from typing import Any

import httpx
import pytest

import backend.config as config_mod
from backend.config import AppConfig, _search_font, sanitize_no_proxy_env
from backend.diagnostics import _allowed_listen_addresses_for_host
from backend.models.registry import ModelRegistryManager
from backend.models.server_process import (
    LlamaServerProcessManager,
    LlamaServerSafetyError,
    _command_line_is_cpu,
    _extract_model_path_from_command_line,
)
from tests.unit.test_model_registry_and_catalog import build_synthetic_gguf, build_temp_catalog


def _host_ipv4_hex(ip: str) -> str:
    return f"{struct.unpack('=I', socket.inet_pton(socket.AF_INET, ip))[0]:08X}"


def _host_ipv6_hex(ip: str) -> str:
    return "".join(f"{w:08X}" for w in struct.unpack("=4I", socket.inet_pton(socket.AF_INET6, ip)))


def test_proc_net_hex_addrs_maps_loopback_ipv4_ipv6_and_dual_stack() -> None:
    v4_addrs = _allowed_listen_addresses_for_host("127.0.0.1")
    v4_hex = LlamaServerProcessManager._proc_net_hex_addrs(v4_addrs)
    assert _host_ipv4_hex("127.0.0.1") in v4_hex
    assert _host_ipv4_hex("0.0.0.0") in v4_hex
    assert _host_ipv6_hex("::ffff:127.0.0.1") in v4_hex
    # Dual-stack [::] listener must be caught for host 127.0.0.1
    assert _host_ipv6_hex("::") in v4_hex

    v6_addrs = _allowed_listen_addresses_for_host("::1")
    v6_hex = LlamaServerProcessManager._proc_net_hex_addrs(v6_addrs)
    assert _host_ipv6_hex("::1") in v6_hex
    assert _host_ipv6_hex("::") in v6_hex

    both_addrs = _allowed_listen_addresses_for_host("localhost")
    both_hex = LlamaServerProcessManager._proc_net_hex_addrs(both_addrs)
    assert _host_ipv4_hex("127.0.0.1") in both_hex
    assert _host_ipv6_hex("::1") in both_hex
    assert _host_ipv6_hex("::ffff:127.0.0.1") in both_hex
    assert _host_ipv6_hex("::") in both_hex


def test_listening_pids_from_lsof_parses_machine_readable_ptn_output(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    mgr = ModelRegistryManager(runtime_dir=cfg.runtime_dir)
    pm = LlamaServerProcessManager(config=cfg, registry=mgr)

    lsof_stdout = "\n".join(
        [
            "p101",
            "tIPv4",
            "n*:8000",
            "p202",
            "tIPv6",
            "n[::1]:8000",
            "p303",
            "tIPv4",
            "n127.0.0.1:8000",
            "p404",
            "tIPv6",
            "n*:8000",
            "p505",
            "tIPv4",
            "n127.0.0.1:9000",
            "p606",
            "tIPv4",
            "n192.168.1.10:8000",
        ]
    )

    captured_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured_cmds.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, lsof_stdout, "")

    monkeypatch.setattr("backend.models.server_process.subprocess.run", fake_run)

    # IPv4 host 127.0.0.1 matches *:8000 (IPv4 -> 0.0.0.0) and 127.0.0.1:8000
    pids_v4 = pm._listening_pids_from_lsof(_allowed_listen_addresses_for_host("127.0.0.1"), 8000)
    assert pids_v4 == [101, 303]
    assert "-F" in captured_cmds[0] and "ptn" in captured_cmds[0]

    # IPv6 host ::1 matches [::1]:8000 and *:8000 (IPv6 -> ::)
    pids_v6 = pm._listening_pids_from_lsof(_allowed_listen_addresses_for_host("::1"), 8000)
    assert pids_v6 == [202, 404]

    # localhost matches all four loopback/wildcard listeners on port 8000
    pids_all = pm._listening_pids_from_lsof(_allowed_listen_addresses_for_host("localhost"), 8000)
    assert pids_all == [101, 202, 303, 404]


def test_terminate_pid_posix_rejects_invalid_and_self_pids(tmp_path: Path) -> None:
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    mgr = ModelRegistryManager(runtime_dir=cfg.runtime_dir)
    pm = LlamaServerProcessManager(config=cfg, registry=mgr)

    for bad_pid in (0, -1, -42, True, False, os.getpid()):
        with pytest.raises(LlamaServerSafetyError):
            pm._terminate_pid_posix(bad_pid)  # type: ignore[arg-type]

    assert pm._is_pid_running_posix(0) is False
    assert pm._is_pid_running_posix(-1) is False
    assert pm._is_pid_running_posix(True) is False  # type: ignore[arg-type]
    assert pm._inspect_process_posix(0) is None
    assert pm._inspect_process_posix(-5) is None
    assert pm._inspect_process_posix(False) is None  # type: ignore[arg-type]


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable classification and X_OK check")
def test_resolve_server_executables_posix_classification_and_x_ok(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("backend.models.server_process.shutil.which", lambda _name: None)

    proj = tmp_path / "proj"
    rt = tmp_path / "rt"
    tools = proj / "tools" / "llama.cpp"

    vk_dir = tools / "b12167-ubuntu-vulkan-x64"
    cpu_dir = tools / "b12167-ubuntu-x64"
    vk_dir.mkdir(parents=True)
    cpu_dir.mkdir(parents=True)

    vk_exe = vk_dir / "llama-server"
    cpu_exe = cpu_dir / "llama-server"
    vk_exe.write_bytes(b"#!/bin/sh\n")
    cpu_exe.write_bytes(b"#!/bin/sh\n")
    vk_exe.chmod(0o755)
    cpu_exe.chmod(0o755)

    cfg = AppConfig(runtime_dir=rt, llama_server_exe=None, llama_cpu_server_exe=None)
    mgr = ModelRegistryManager(runtime_dir=rt)
    pm = LlamaServerProcessManager(config=cfg, registry=mgr, project_root=proj)

    # Passing CPU ubuntu-x64 as preferred_exe/state_exe must NOT classify it as GPU
    resolved_vk, resolved_cpu = pm._resolve_server_executables_posix(
        preferred_exe=cpu_exe,
        state_exe=cpu_exe,
    )
    assert resolved_vk == vk_exe.resolve()
    assert resolved_cpu == cpu_exe.resolve()
    assert _command_line_is_cpu(None, str(cpu_exe)) is True
    assert _command_line_is_cpu(None, str(vk_exe)) is False

    # Non-executable file (0o644) must be skipped
    vk_exe.chmod(0o644)
    resolved_vk2, resolved_cpu2 = pm._resolve_server_executables_posix(
        preferred_exe=None,
        state_exe=None,
    )
    assert resolved_vk2 is None
    assert resolved_cpu2 == cpu_exe.resolve()

    # macOS build classifies into BOTH GPU and CPU lists
    mac_proj = tmp_path / "mac_proj"
    mac_dir = mac_proj / "tools" / "llama.cpp" / "b12167-macos-arm64"
    mac_dir.mkdir(parents=True)
    mac_exe = mac_dir / "llama-server"
    mac_exe.write_bytes(b"#!/bin/sh\n")
    mac_exe.chmod(0o755)
    pm_mac = LlamaServerProcessManager(config=cfg, registry=mgr, project_root=mac_proj)
    mac_vk, mac_cpu = pm_mac._resolve_server_executables_posix(
        preferred_exe=None,
        state_exe=None,
    )
    assert mac_vk == mac_exe.resolve()
    assert mac_cpu == mac_exe.resolve()


@pytest.mark.skipif(os.name == "nt", reason="POSIX inspect_process fallback check")
def test_inspect_process_posix_macos_ps_and_unreadable_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    mgr = ModelRegistryManager(runtime_dir=cfg.runtime_dir)
    pm = LlamaServerProcessManager(config=cfg, registry=mgr)

    # Simulate macOS (no /proc) with spaces in executable path and model path
    orig_is_dir = Path.is_dir

    def fake_is_dir(self: Path) -> bool:
        if str(self) == "/proc":
            return False
        return orig_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", fake_is_dir)
    monkeypatch.setattr(pm, "_is_pid_running_posix", lambda _pid: True)

    def fake_ps(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert "-ww" in cmd
        if "comm=" in cmd:
            return subprocess.CompletedProcess(
                cmd, 0, "/Users/alice/My Drive/PaperBridgeLocal/tools/llama.cpp/b12167-macos-arm64/llama-server\n", ""
            )
        if "args=" in cmd:
            return subprocess.CompletedProcess(
                cmd,
                0,
                "'/Users/alice/My Drive/PaperBridgeLocal/tools/llama.cpp/b12167-macos-arm64/llama-server' "
                "--model '/Users/alice/My Models/plamo.gguf' --port 8000\n",
                "",
            )
        return subprocess.CompletedProcess(cmd, 1, "", "")

    monkeypatch.setattr("backend.models.server_process.subprocess.run", fake_ps)
    info = pm._inspect_process_posix(12345)
    assert info is not None
    assert info.name == "llama-server"
    assert info.executable_path is not None and "My Drive" in info.executable_path
    assert _extract_model_path_from_command_line(info.command_line) == "/Users/alice/My Models/plamo.gguf"

    # Alive process whose metadata cannot be read must return unknown (not None)
    monkeypatch.setattr(
        "backend.models.server_process.subprocess.run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", ""),
    )
    unknown_info = pm._inspect_process_posix(12346)
    assert unknown_info is not None
    assert unknown_info.name == "unknown"


def test_sanitize_no_proxy_env_handles_ipv6_brackets_ports_cidrs_and_httpx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Windows env vars are case-insensitive: NO_PROXY and no_proxy are the
    # same variable there, so the two cases must run sequentially with only
    # one of them set at a time (setting both would overwrite on Windows).
    cases = [
        (
            "NO_PROXY",
            "localhost, [::1], [::1]:8000, [::1]/128, ::1/128, 127.0.0.1, 10.0.0.0/8, [], , .corp.local",
            "localhost,::1,all://[::1]:8000,127.0.0.1,10.0.0.0/8,.corp.local",
        ),
        (
            "no_proxy",
            "[fe80::1],[::1]:9000,[fc00::]/7,[::1]:abc,[::1]:8000/128",
            # Malformed bracketed forms ([ipv6]:<bad port>, [ipv6]:<port>/<cidr>)
            # must be dropped, not passed through to httpx.
            "fe80::1,all://[::1]:9000",
        ),
    ]
    for var, raw, expected in cases:
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)
        monkeypatch.setenv(var, raw)

        sanitize_no_proxy_env()

        assert os.environ[var] == expected

        # Confirm httpx accepts the sanitized value without raising InvalidURL
        with httpx.Client() as client:
            assert client is not None


@pytest.mark.skipif(os.name == "nt", reason="POSIX recursive font search priority check")
def test_config_font_search_priority_and_nfc_normalization(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    dir_sys = tmp_path / "usr_share_fonts"
    dir_user = tmp_path / "home_fonts"
    nested = dir_sys / "opentype" / "noto"
    nested.mkdir(parents=True)
    dir_user.mkdir(parents=True)

    # Low-priority font in flat user dir; high-priority font nested in system dir
    (dir_user / "TakaoMincho.ttf").write_bytes(b"low")
    high_font = nested / "NotoSerifCJK-Regular.ttc"
    high_font.write_bytes(b"high")

    monkeypatch.setattr(config_mod, "_font_search_dirs", lambda: [dir_sys, dir_user])
    found = _search_font(["NotoSerifCJK-Regular.ttc", "TakaoMincho.ttf"])
    assert found == high_font

    # NFD filename on disk matches NFC candidate name
    nfd_name = unicodedata.normalize("NFD", "ヒラギノ明朝 ProN.ttc")
    nfd_path = dir_user / nfd_name
    nfd_path.write_bytes(b"hiragino")
    found_jp = _search_font(["ヒラギノ明朝 ProN.ttc"])
    assert found_jp == nfd_path

    # Regular candidate (ipaexm.ttf) beats Bold TTC
    dir_ipa = tmp_path / "ipa_fonts"
    dir_ipa.mkdir()
    (dir_ipa / "NotoSerifCJK-Bold.ttc").write_bytes(b"bold")
    ipa_font = dir_ipa / "ipaexm.ttf"
    ipa_font.write_bytes(b"ipa")
    monkeypatch.setattr(config_mod, "_font_search_dirs", lambda: [dir_ipa])
    monkeypatch.setattr(sys, "platform", "linux")
    assert config_mod._find_default_japanese_font(prefer_serif=True) == ipa_font


def test_paperbridge_cli_download_already_registered_activates_and_handles_unusable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import scripts.paperbridge_cli as cli

    b08 = build_synthetic_gguf(architecture="plamo3", model_name="plamo-3-translate-0.8b", extra_padding=b"CLI08B")
    b2 = build_synthetic_gguf(architecture="plamo3", model_name="plamo-3-translate-2b", extra_padding=b"CLI2B")
    cat_path = build_temp_catalog(
        tmp_path,
        [
            {"model_id": "plamo-3-translate-0.8b-q4_k_m", "primary_bytes": b08},
            {"model_id": "plamo-3-translate-2b-q4_k_m", "primary_bytes": b2},
        ],
    )
    rt = tmp_path / "runtime"
    rt.mkdir(parents=True)

    f08 = tmp_path / "models" / "plamo-3-translate-0.8b-Q4_K_M.gguf"
    f2 = tmp_path / "models" / "plamo-3-translate-2b-Q4_K_M.gguf"
    f08.parent.mkdir(parents=True, exist_ok=True)
    f08.write_bytes(b08)
    f2.write_bytes(b2)

    mgr = ModelRegistryManager(runtime_dir=rt, catalog_path=cat_path)
    r08 = mgr.register_local_model(file_path=f08, license_accepted=True, set_active=False)
    _r2 = mgr.register_local_model(file_path=f2, license_accepted=True, set_active=True)

    monkeypatch.setenv("PAPERBRIDGE_RUNTIME_DIR", str(rt))
    monkeypatch.setenv("PAPERBRIDGE_MODEL_CATALOG_PATH", str(cat_path))

    # 1. download-model --size 0.8b hits already_registered without TypeError AND activates r08
    rc = cli.main(["download-model", "--size", "0.8b", "--accept-license"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "already_registered"
    assert Path(out["model_path"]) == f08.resolve()

    active_reg, _ = mgr.get_active_model()
    assert active_reg is not None and active_reg.registration_id == r08.registration_id

    # 2. If active model file is deleted (not is_usable), active-model and llama-args exit 3,
    #    and launcher-env emits empty MODEL_PATH.
    f08.unlink()

    assert cli.main(["active-model"]) == 3
    capsys.readouterr()

    assert cli.main(["llama-args", "--port", "8000"]) == 3
    capsys.readouterr()

    assert cli.main(["launcher-env"]) == 0
    env_out = capsys.readouterr().out
    assert "MODEL_PATH=''" in env_out

    # 3. stop-llama succeeds as a no-op when no server is listening on a high unused port
    assert cli.main(["stop-llama", "--port", "59991"]) == 0
    stop_out = json.loads(capsys.readouterr().out)
    assert stop_out == {"stopped_pids": []}
