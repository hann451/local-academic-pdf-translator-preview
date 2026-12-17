"""Configuration management for PaperBridge Local.

Handles Windows paths containing Japanese characters and spaces safely using pathlib.Path.
Enforces local loopback defaults and security limits.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import math
import os
import re
import secrets
import sys
import unicodedata
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

_BRACKETED_IPV6_RE = re.compile(r"^\[([^\]]+)\]$")
_BRACKETED_IPV6_PORT_RE = re.compile(r"^\[([^\]]+)\]:(\d+)$")
_logger = logging.getLogger(__name__)
DEFAULT_INFERENCE_TIMEOUT_SEC: float = 1800.0
_DEFAULT_ALLOWED_ORIGINS_MARKER = "__PAPERBRIDGE_DEFAULT_ALLOWED_ORIGINS__"


def generate_llama_api_key() -> str:
    """Generate a high-entropy random API key for local llama-server isolation."""
    return secrets.token_urlsafe(32)


def build_default_allowed_origins(port: int) -> list[str]:
    """Build loopback-only CORS / Origin allowlist from the configured backend port."""
    origins = [
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        f"http://127.0.0.1:{int(port)}",
        f"http://localhost:{int(port)}",
    ]
    return list(dict.fromkeys(origins))


def load_inference_timeout_sec(raw: str | None = None) -> float:
    """Parse inference timeout seconds from raw string or PAPERBRIDGE_INFERENCE_TIMEOUT_SEC."""
    value_str = os.environ.get("PAPERBRIDGE_INFERENCE_TIMEOUT_SEC") if raw is None else raw
    if value_str is None:
        return DEFAULT_INFERENCE_TIMEOUT_SEC
    if not isinstance(value_str, str):
        _logger.warning(
            "Invalid PAPERBRIDGE_INFERENCE_TIMEOUT_SEC=%r; falling back to %.1f",
            value_str,
            DEFAULT_INFERENCE_TIMEOUT_SEC,
        )
        return DEFAULT_INFERENCE_TIMEOUT_SEC
    stripped = value_str.strip()
    if not stripped:
        return DEFAULT_INFERENCE_TIMEOUT_SEC
    try:
        parsed = float(stripped)
    except ValueError:
        _logger.warning(
            "Invalid PAPERBRIDGE_INFERENCE_TIMEOUT_SEC=%r; falling back to %.1f",
            value_str,
            DEFAULT_INFERENCE_TIMEOUT_SEC,
        )
        return DEFAULT_INFERENCE_TIMEOUT_SEC
    if not math.isfinite(parsed) or parsed <= 0.0:
        _logger.warning(
            "Non-positive or non-finite PAPERBRIDGE_INFERENCE_TIMEOUT_SEC=%r; falling back to %.1f",
            value_str,
            DEFAULT_INFERENCE_TIMEOUT_SEC,
        )
        return DEFAULT_INFERENCE_TIMEOUT_SEC
    return parsed


def _is_ipv6_address(value: str) -> bool:
    try:
        ipaddress.IPv6Address(value)
        return True
    except ValueError:
        return False


def sanitize_no_proxy_env() -> None:
    """Sanitize NO_PROXY / no_proxy entries so httpx can parse IPv6 values safely.

    Rules:
    - ``[ipv6]`` -> ``ipv6``
    - ``[ipv6]:port`` -> ``all://[ipv6]:port``
    - IPv6 CIDR entries (containing ``/`` with an IPv6 host, e.g. ``[::1]/128`` or
      ``::1/128``) are dropped because httpx rejects them.
    - Any other bracketed form httpx cannot parse (``[ipv6]:<non-numeric port>``,
      ``[ipv6]:<port>/<cidr>``, unbalanced brackets) is dropped as well.
    - Empty / malformed empty-bracket entries are dropped.
    - Plain hostnames, IPv4 addresses/CIDRs, unbracketed IPv6 addresses, and
      already-prefixed URL patterns pass through unchanged.
    """
    for var in ("NO_PROXY", "no_proxy"):
        raw = os.environ.get(var)
        if raw is None:
            continue
        cleaned: list[str] = []
        for raw_entry in raw.split(","):
            entry = raw_entry.strip()
            if not entry or entry == "[]":
                continue

            m_bare = _BRACKETED_IPV6_RE.match(entry)
            if m_bare:
                host = m_bare.group(1).strip()
                if _is_ipv6_address(host):
                    cleaned.append(host)
                continue

            m_port = _BRACKETED_IPV6_PORT_RE.match(entry)
            if m_port:
                host, port_str = m_port.group(1).strip(), m_port.group(2)
                if _is_ipv6_address(host):
                    cleaned.append(f"all://[{host}]:{port_str}")
                continue

            if entry.startswith("["):
                # Remaining bracketed forms ([ipv6]:abc, [ipv6]:8000/128,
                # unbalanced brackets, ...) are not parseable by httpx.
                continue

            if "/" in entry and "://" not in entry:
                host_part, _, _prefix = entry.partition("/")
                bracket = re.match(r"^\[([^\]]+)\]", host_part)
                host_candidate = bracket.group(1) if bracket else host_part
                if _is_ipv6_address(host_candidate):
                    continue

            cleaned.append(entry)

        new_val = ",".join(cleaned)
        if new_val != raw:
            os.environ[var] = new_val


def _default_runtime_dir() -> Path:
    env_dir = os.environ.get("PAPERBRIDGE_RUNTIME_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        if local_app_data:
            return (Path(local_app_data) / "PaperBridgeLocal").resolve()
    return (Path.home() / ".paperbridge_local").resolve()


def user_settings_path(runtime_dir: Path) -> Path:
    return Path(runtime_dir) / "app_settings.json"


def load_user_settings(runtime_dir: Path) -> dict[str, Any]:
    """Load persisted user settings from ``runtime_dir/app_settings.json`` safely."""
    path = user_settings_path(runtime_dir)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_user_settings(runtime_dir: Path, updates: dict[str, Any]) -> dict[str, Any]:
    """Atomically update ``runtime_dir/app_settings.json`` without touching install dir."""
    rt = Path(runtime_dir)
    rt.mkdir(parents=True, exist_ok=True)
    current = load_user_settings(rt)
    for key, val in updates.items():
        if val is None or (isinstance(val, str) and not val.strip()):
            current.pop(key, None)
        else:
            current[key] = val
    target = user_settings_path(rt)
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)
    return current


def _font_search_dirs() -> list[Path]:
    if os.name == "nt":
        return [Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts"]
    if sys.platform == "darwin":
        return [
            Path("/System/Library/Fonts"),
            Path("/System/Library/Fonts/Supplemental"),
            Path("/Library/Fonts"),
            Path.home() / "Library" / "Fonts",
        ]
    return [
        Path("/usr/share/fonts"),
        Path("/usr/local/share/fonts"),
        Path.home() / ".fonts",
        Path.home() / ".local" / "share" / "fonts",
    ]


def _search_font(candidates: list[str]) -> Path | None:
    dirs = [d for d in _font_search_dirs() if d.is_dir()]
    if os.name == "nt":
        for name in candidates:
            for d in dirs:
                p = d / name
                if p.exists():
                    return p
        return None

    # POSIX: single os.walk pass per search directory building an NFC-normalized
    # filename -> path map so candidate priority is strictly respected without
    # repeated recursive scans or macOS NFD filename mismatches.
    font_map: dict[str, Path] = {}
    visited_dirs: set[Path] = set()
    for d in dirs:
        for dirpath, dirnames, filenames in os.walk(d):
            cur = Path(dirpath)
            try:
                resolved_cur = cur.resolve()
            except OSError:
                resolved_cur = cur
            if resolved_cur in visited_dirs:
                dirnames[:] = []
                continue
            visited_dirs.add(resolved_cur)
            dirnames.sort()
            for fname in sorted(filenames):
                nfc_name = unicodedata.normalize("NFC", fname)
                if nfc_name not in font_map:
                    candidate_path = cur / fname
                    if candidate_path.is_file():
                        font_map[nfc_name] = candidate_path

    for name in candidates:
        nfc_target = unicodedata.normalize("NFC", name)
        if nfc_target in font_map:
            return font_map[nfc_target]
    return None


def _find_default_japanese_font(prefer_serif: bool = True) -> Path | None:
    if os.name == "nt":
        candidates = (
            [
                "NotoSerifJP-VF.ttf",
                "NotoSansJP-VF.ttf",
                "BIZ-UDMinchoM.ttc",
                "YuGothR.ttc",
                "msmincho.ttc",
                "msgothic.ttc",
            ]
            if prefer_serif
            else [
                "NotoSansJP-VF.ttf",
                "BIZ-UDGothicR.ttc",
                "YuGothR.ttc",
                "meiryo.ttc",
                "msgothic.ttc",
            ]
        )
    elif sys.platform == "darwin":
        candidates = (
            [
                "ヒラギノ明朝 ProN.ttc",
                "Hiragino Mincho ProN.ttc",
                "NotoSerifCJK-Regular.ttc",
                "NotoSerifJP-Regular.otf",
            ]
            if prefer_serif
            else [
                "ヒラギノ角ゴシック W3.ttc",
                "Hiragino Sans W3.ttc",
                "NotoSansCJK-Regular.ttc",
                "NotoSansJP-Regular.otf",
            ]
        )
    else:
        candidates = (
            [
                "NotoSerifCJK-Regular.ttc",
                "NotoSerifCJKjp-Regular.otf",
                "NotoSerifCJK-VF.otf.ttc",
                "NotoSerifJP-Regular.otf",
                "NotoSerifJP-VF.ttf",
                "ipaexm.ttf",
                "ipam.ttf",
                "TakaoMincho.ttf",
                "NotoSerifCJK-Bold.ttc",
            ]
            if prefer_serif
            else [
                "NotoSansCJK-Regular.ttc",
                "NotoSansCJKjp-Regular.otf",
                "NotoSansCJK-VF.otf.ttc",
                "NotoSansJP-Regular.otf",
                "NotoSansJP-VF.ttf",
                "ipaexg.ttf",
                "ipag.ttf",
                "TakaoGothic.ttf",
                "NotoSansCJK-Bold.ttc",
            ]
        )
    return _search_font(candidates)


def _find_default_math_font() -> Path | None:
    env_font = os.environ.get("PAPERBRIDGE_MATH_FONT_PATH", "").strip()
    if env_font:
        p = Path(env_font).expanduser().resolve()
        if p.exists():
            return p
    if os.name == "nt":
        candidates = ["cambria.ttc", "seguisym.ttf"]
    elif sys.platform == "darwin":
        candidates = [
            "STIXTwoMath-Regular.otf",
            "STIXTwoMath.otf",
            "STIXGeneral.otf",
            "NotoSansMath-Regular.otf",
            "Apple Symbols.ttf",
            "DejaVuSerif.ttf",
        ]
    else:
        candidates = [
            "NotoSansMath-Regular.otf",
            "NotoSansMath-Regular.ttf",
            "STIXTwoMath-Regular.otf",
            "STIXTwoMath.otf",
            "STIXGeneral.otf",
            "DejaVuSerif.ttf",
            "DejaVuSans.ttf",
            "LiberationSerif-Regular.ttf",
        ]
    return _search_font(candidates)


def _find_default_symbol_font() -> Path | None:
    env_font = os.environ.get("PAPERBRIDGE_SYMBOL_FONT_PATH", "").strip()
    if env_font:
        p = Path(env_font).expanduser().resolve()
        if p.is_file():
            return p
    candidates = [
        "DejaVuSerif.ttf",
        "DejaVuSans.ttf",
        "LiberationSerif-Regular.ttf",
        "LiberationSans-Regular.ttf",
        "NotoSansSymbols2-Regular.ttf",
        "seguisym.ttf",
        "Apple Symbols.ttf",
    ]
    return _search_font(candidates)


@dataclass
class AppConfig:

    host: str = field(
        default_factory=lambda: os.environ.get("PAPERBRIDGE_HOST", "127.0.0.1")
    )
    port: int = field(
        default_factory=lambda: int(os.environ.get("PAPERBRIDGE_PORT", "8080"))
    )
    runtime_dir: Path = field(default_factory=_default_runtime_dir)
    models_dir: Path | None = field(
        default_factory=lambda: (
            Path(p).expanduser().resolve()
            if (p := os.environ.get("PAPERBRIDGE_MODELS_DIR", "").strip())
            else None
        )
    )
    model_catalog_path: Path | None = field(
        default_factory=lambda: (
            Path(p) if (p := os.environ.get("PAPERBRIDGE_MODEL_CATALOG_PATH", "").strip()) else None
        )
    )

    # Translation / llama.cpp settings
    llama_base_url: str = field(
        default_factory=lambda: os.environ.get(
            "PAPERBRIDGE_LLAMA_BASE_URL", "http://127.0.0.1:8000/v1"
        )
    )
    llama_model_alias: str = field(
        default_factory=lambda: os.environ.get(
            "PAPERBRIDGE_LLAMA_MODEL_ALIAS", "plamo-3-translate"
        )
    )
    llama_api_key: str = field(
        default_factory=lambda: (
            os.environ.get("PAPERBRIDGE_LLAMA_API_KEY")
            or os.environ.get("LLAMA_API_KEY")
            or ""
        ).strip()
    )
    llama_server_exe: Path | None = field(
        default_factory=lambda: (
            Path(p)
            if (p := os.environ.get("PAPERBRIDGE_LLAMA_SERVER_EXE", "").strip())
            else None
        )
    )
    llama_cpu_server_exe: Path | None = field(
        default_factory=lambda: (
            Path(p)
            if (p := os.environ.get("PAPERBRIDGE_LLAMA_CPU_SERVER_EXE", "").strip())
            else None
        )
    )
    allow_external_translation_host: bool = field(
        default_factory=lambda: os.environ.get(
            "PAPERBRIDGE_ALLOW_EXTERNAL_TRANSLATION_HOST", "false"
        ).lower()
        == "true"
    )

    # Context & budget defaults (Section 10)
    context_length: int = field(
        default_factory=lambda: int(
            os.environ.get("PAPERBRIDGE_CONTEXT_LENGTH", "8192")
        )
    )
    model_max_length: int = field(
        default_factory=lambda: int(
            os.environ.get("PAPERBRIDGE_MODEL_MAX_LENGTH", "32768")
        )
    )
    concurrency: int = field(
        default_factory=lambda: int(os.environ.get("PAPERBRIDGE_CONCURRENCY", "1"))
    )
    default_form: str = field(
        default_factory=lambda: os.environ.get("PAPERBRIDGE_DEFAULT_FORM", "plain")
    )

    # Typesetting defaults (Section 12)
    min_font_size_pt: float = field(
        default_factory=lambda: float(
            os.environ.get("PAPERBRIDGE_MIN_FONT_SIZE_PT", "8.0")
        )
    )
    font_serif_path: Path | None = field(
        default_factory=lambda: _find_default_japanese_font(prefer_serif=True)
    )
    font_sans_path: Path | None = field(
        default_factory=lambda: _find_default_japanese_font(prefer_serif=False)
    )
    font_math_path: Path | None = field(default_factory=_find_default_math_font)
    font_symbol_path: Path | None = field(default_factory=_find_default_symbol_font)

    # Security & download gates (Section 16 & 17)
    allow_auto_asset_download: bool = field(
        default_factory=lambda: os.environ.get(
            "PAPERBRIDGE_ALLOW_AUTO_ASSET_DOWNLOAD", "false"
        ).lower()
        == "true"
    )
    telemetry_enabled: bool = field(
        default_factory=lambda: os.environ.get(
            "PAPERBRIDGE_TELEMETRY_ENABLED", "false"
        ).lower()
        == "true"
    )
    max_upload_mb: int = field(
        default_factory=lambda: int(os.environ.get("PAPERBRIDGE_MAX_UPLOAD_MB", "100"))
    )
    max_pages: int = field(
        default_factory=lambda: int(os.environ.get("PAPERBRIDGE_MAX_PAGES", "300"))
    )
    job_timeout_sec: int = field(
        default_factory=lambda: int(
            os.environ.get("PAPERBRIDGE_JOB_TIMEOUT_SEC", "3600")
        )
    )
    inference_timeout_sec: float = field(default_factory=load_inference_timeout_sec)
    allowed_origins: list[str] = field(
        default_factory=lambda: [_DEFAULT_ALLOWED_ORIGINS_MARKER]
    )

    def __post_init__(self) -> None:
        if self.allowed_origins == [_DEFAULT_ALLOWED_ORIGINS_MARKER]:
            self.allowed_origins = build_default_allowed_origins(self.port)
        if os.name == "nt":
            parts = list(self.runtime_dir.parts)
            cleaned_parts = [parts[0]] + [p.rstrip(" .") or "_" for p in parts[1:]]
            self.runtime_dir = Path(*cleaned_parts)

    def ensure_directories(self) -> None:
        for sub in ("uploads", "working", "outputs", "cache", "db"):
            (self.runtime_dir / sub).mkdir(parents=True, exist_ok=True)

    @property
    def effective_models_dir(self) -> Path:
        """Resolve model storage directory (explicit > env > app_settings.json > runtime_dir/models)."""
        if self.models_dir is not None:
            return Path(self.models_dir).expanduser().resolve()
        env_dir = os.environ.get("PAPERBRIDGE_MODELS_DIR", "").strip()
        if env_dir:
            return Path(env_dir).expanduser().resolve()
        settings = load_user_settings(self.runtime_dir)
        saved_dir = settings.get("models_dir")
        if isinstance(saved_dir, str) and saved_dir.strip():
            return Path(saved_dir.strip()).expanduser().resolve()
        return (self.runtime_dir / "models").resolve()

    @property
    def db_path(self) -> Path:
        self.ensure_directories()
        return self.runtime_dir / "db" / "paperbridge.sqlite3"

    def validate_translation_url(self, url: str | None = None) -> bool:
        target = url or self.llama_base_url
        parsed = urlparse(target)
        if parsed.scheme not in ("http", "https"):
            return False
        hostname = (parsed.hostname or "").lower()
        if hostname in ("127.0.0.1", "localhost", "::1"):
            return True
        return self.allow_external_translation_host
