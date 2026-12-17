#!/usr/bin/env bash
# PaperBridge Local — POSIX external updater (counterpart of apply_update.ps1).
#
# Spawned detached by backend/updater/manager.py on Linux / macOS. Waits for
# the backend and llama-server to exit, applies the update (git fast-forward
# merge or branch ZIP overwrite with the same protected paths as the PowerShell
# version), records the new version atomically, rebuilds dependencies/frontend
# when possible, and relaunches the app via Python start_new_session=True.
set -uo pipefail

PROJECT_ROOT=""
USER_DATA_DIR=""
BACKEND_PORT="8080"
LLAMA_PORT="8000"
BACKEND_PID=""
REPO_SLUG="hann451/local-academic-pdf-translator-preview"
BRANCH="main"
TARGET_SHA=""

require_opt_arg() {
  if [ "$2" -lt 2 ]; then
    echo "apply_update.sh: $1 requires a value" >&2
    exit 2
  fi
}

while [ $# -gt 0 ]; do
  case "$1" in
    --project-root) require_opt_arg "$1" "$#"; PROJECT_ROOT="$2"; shift 2 ;;
    --user-data-dir) require_opt_arg "$1" "$#"; USER_DATA_DIR="$2"; shift 2 ;;
    --backend-port) require_opt_arg "$1" "$#"; BACKEND_PORT="$2"; shift 2 ;;
    --llama-port) require_opt_arg "$1" "$#"; LLAMA_PORT="$2"; shift 2 ;;
    --backend-pid) require_opt_arg "$1" "$#"; BACKEND_PID="$2"; shift 2 ;;
    --repo-slug) require_opt_arg "$1" "$#"; REPO_SLUG="$2"; shift 2 ;;
    --branch) require_opt_arg "$1" "$#"; BRANCH="$2"; shift 2 ;;
    --target-commit-sha) require_opt_arg "$1" "$#"; TARGET_SHA="$2"; shift 2 ;;
    *) shift ;;
  esac
done

[ -n "${PROJECT_ROOT}" ] && [ -n "${USER_DATA_DIR}" ] || {
  echo "apply_update.sh: --project-root and --user-data-dir are required" >&2
  exit 2
}

TMP_DIR=""
cleanup_tmp() {
  if [ -n "${TMP_DIR:-}" ] && [ -d "${TMP_DIR}" ]; then
    rm -rf "${TMP_DIR}"
  fi
}
trap cleanup_tmp EXIT

LOG_DIR="${USER_DATA_DIR}/logs"
mkdir -p "${LOG_DIR}"
LOG_FILE="${LOG_DIR}/updater.log"
exec >>"${LOG_FILE}" 2>&1
echo "=== apply_update.sh started $(date -u +%FT%TZ) ==="

PY="python3"
if [ -x "${PROJECT_ROOT}/.venv/bin/python" ]; then
  PY="${PROJECT_ROOT}/.venv/bin/python"
fi

LAST_PERCENT=0
export PB_USER_DATA_DIR="${USER_DATA_DIR}"

write_progress() { # percent stage status message [error]
  LAST_PERCENT="$1"
  local err_msg="${5:-}"
  "${PY}" - "$1" "$2" "$3" "$4" "${err_msg}" <<'PYEOF' || true
import json, os, sys
from datetime import datetime, timezone

percent = int(sys.argv[1])
stage = sys.argv[2]
status = sys.argv[3]
message = sys.argv[4]
error = sys.argv[5]
user_data = os.environ["PB_USER_DATA_DIR"]
payload = {
    "percent": max(0, min(100, percent)),
    "stage": stage,
    "status": status,
    "message": message,
    "detail": "",
    "error": error,
    "log_path": os.path.join(user_data, "logs", "updater.log"),
    "updated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
}
tmp = os.path.join(user_data, ".update_progress.tmp")
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(payload, f, ensure_ascii=False, indent=2)
os.replace(tmp, os.path.join(user_data, "update_progress.json"))
PYEOF
}

fail() {
  echo "ERROR: $1"
  write_progress "${LAST_PERCENT}" "failed" "failed" "アップデートに失敗しました: $1" "$1"
  rm -f "${USER_DATA_DIR}/.update_in_progress"
  exit 1
}

port_in_use() { # port -> 0 if something accepts a connection on 127.0.0.1 or ::1
  "${PY}" - "$1" <<'PYEOF'
import socket, sys

port = int(sys.argv[1])
for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.settimeout(0.5)
    try:
        if sock.connect_ex((host, port)) == 0:
            sys.exit(0)
    except OSError:
        pass
    finally:
        sock.close()
sys.exit(1)
PYEOF
}

# ---------------------------------------------------------- wait for exit ---
write_progress 5 "waiting_backend_exit" "running" "バックエンドの終了を待っています..."
if [ -n "${BACKEND_PID}" ]; then
  waited=0
  while kill -0 "${BACKEND_PID}" 2>/dev/null && [ "${waited}" -lt 60 ]; do
    sleep 1; waited=$((waited + 1))
  done
  kill -0 "${BACKEND_PID}" 2>/dev/null && fail "バックエンド (PID=${BACKEND_PID}) が終了しませんでした。"
fi
waited=0
while port_in_use "${BACKEND_PORT}" && [ "${waited}" -lt 30 ]; do
  sleep 1; waited=$((waited + 1))
done
port_in_use "${BACKEND_PORT}" && fail "バックエンドのポート ${BACKEND_PORT} が解放されませんでした。"

if [ -n "${LLAMA_PORT}" ]; then
  waited=0
  while port_in_use "${LLAMA_PORT}" && [ "${waited}" -lt 30 ]; do
    sleep 1; waited=$((waited + 1))
  done
  port_in_use "${LLAMA_PORT}" && fail "推論サーバーのポート ${LLAMA_PORT} が解放されませんでした。"
fi

# -------------------------------------------------------------- apply -------
write_progress 25 "applying" "running" "新しいバージョンを適用しています..."
NEW_SHA=""
if [ -d "${PROJECT_ROOT}/.git" ]; then
  echo "git update: fetch origin ${BRANCH}"
  git -C "${PROJECT_ROOT}" fetch origin "${BRANCH}" || fail "git fetch に失敗しました。"
  git -C "${PROJECT_ROOT}" checkout -q "${BRANCH}" || fail "git checkout に失敗しました。"
  MERGE_TARGET="${TARGET_SHA:-origin/${BRANCH}}"
  git -C "${PROJECT_ROOT}" merge --ff-only "${MERGE_TARGET}" || fail "git merge --ff-only に失敗しました。"
  NEW_SHA="$(git -C "${PROJECT_ROOT}" rev-parse HEAD 2>/dev/null || echo "")"
else
  echo "zip update: ${REPO_SLUG}@${BRANCH}"
  TMP_DIR="$(mktemp -d)"
  REF="${TARGET_SHA:-${BRANCH}}"
  curl -fL --retry 3 -o "${TMP_DIR}/update.zip" \
    "https://codeload.github.com/${REPO_SLUG}/zip/${REF}" || fail "更新 ZIP のダウンロードに失敗しました。"

  # Extract ZIP and overwrite project root in Python, mirroring
  # Test-IsProtectedRelativePath in scripts/apply_update.ps1 exactly and
  # safely restoring POSIX exec bits from ZipInfo.external_attr.
  "${PY}" - "${TMP_DIR}/update.zip" "${PROJECT_ROOT}" <<'PYEOF' || fail "更新 ZIP の展開・上書きに失敗しました。"
import os
import posixpath
import shutil
import stat
import sys
import tempfile
import zipfile
from pathlib import Path

zip_path = Path(sys.argv[1])
project_root = Path(sys.argv[2]).resolve()

PROTECTED_TOP_DIRS = {
    ".git",
    ".venv",
    ".runtime_tools",
    "tools",
    "models",
    "uat-artifacts",
    "runtime_data",
    "uploads",
    "outputs",
    "cache",
    "working",
    "temp",
}

PROTECTED_NESTED_DIRS = {
    "frontend/node_modules",
    "frontend/dist",
}

PROTECTED_ENV_EXACT = {
    ".env",
    ".env.local",
    ".env.development",
    ".env.production",
}

PROTECTED_SUFFIXES = (
    ".gguf",
    ".sqlite",
    ".sqlite3",
    ".db",
    ".key",
    ".pem",
)


def is_protected_relative_path(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/").lstrip("/")
    if not norm or not norm.strip():
        return True
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return True
    top = parts[0].lower()
    if top in PROTECTED_TOP_DIRS:
        return True
    if len(parts) >= 2:
        sub2 = f"{parts[0]}/{parts[1]}".lower()
        if sub2 in PROTECTED_NESTED_DIRS:
            return True
    leaf = parts[-1].lower()
    if len(parts) == 1 and leaf.startswith("paperbridgelocal-setup-") and (
        leaf.endswith("-win-x64.exe") or leaf.endswith("-win-x64.exe.sha256")
    ):
        return True
    if leaf in PROTECTED_ENV_EXACT:
        return True
    if leaf.startswith(".env.") and leaf != ".env.example":
        return True
    if leaf.endswith(PROTECTED_SUFFIXES):
        return True
    return False


with zipfile.ZipFile(zip_path, "r") as zf:
    infos = zf.infolist()
    if not infos:
        raise RuntimeError("ZIP archive is empty")

    # GitHub codeload archives wrap all files in a single top-level directory.
    top_levels = set()
    for info in infos:
        cleaned = info.filename.replace("\\", "/").lstrip("/")
        if cleaned:
            top_levels.add(cleaned.split("/", 1)[0])
    strip_prefix = f"{next(iter(top_levels))}/" if len(top_levels) == 1 else ""

    copied = 0
    for info in infos:
        if info.is_dir():
            continue
        raw_name = info.filename.replace("\\", "/").lstrip("/")
        if strip_prefix:
            if not raw_name.startswith(strip_prefix):
                continue
            rel = raw_name[len(strip_prefix):]
        else:
            rel = raw_name
        rel = posixpath.normpath(rel)
        if rel in ("", ".") or rel.startswith("../") or rel.startswith("/"):
            continue
        # Skip symlinks inside ZIP archives for safety.
        unix_full_mode = info.external_attr >> 16
        if stat.S_ISLNK(unix_full_mode):
            continue
        if is_protected_relative_path(rel):
            continue

        dest = (project_root / rel).resolve()
        try:
            resolved_rel = dest.relative_to(project_root).as_posix()
        except ValueError as exc:
            raise RuntimeError(f"Unsafe path in ZIP archive: {rel}") from exc
        # A pre-existing symlink inside the project can redirect the write
        # onto a protected file (e.g. a model GGUF); check the RESOLVED
        # path against the protection policy as well.
        if resolved_rel != rel and is_protected_relative_path(resolved_rel):
            continue

        dest.parent.mkdir(parents=True, exist_ok=True)
        exec_bits = unix_full_mode & 0o111
        target_mode = (0o644 | exec_bits) if exec_bits else 0o644
        # Archives produced without UNIX attributes must not strip the
        # entry points of their exec bit.
        if rel.endswith((".sh", ".command")):
            target_mode |= 0o111

        fd, tmp_name = tempfile.mkstemp(prefix=".pb_upd_", dir=str(dest.parent))
        try:
            with os.fdopen(fd, "wb") as dst_f, zf.open(info, "r") as src_f:
                shutil.copyfileobj(src_f, dst_f)
            os.chmod(tmp_name, target_mode)
            os.replace(tmp_name, dest)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        copied += 1

    if copied == 0:
        raise RuntimeError("No files extracted from update ZIP")
PYEOF

  NEW_SHA="${TARGET_SHA}"
  if [ -z "${NEW_SHA}" ]; then
    NEW_SHA="$("${PY}" - "${REPO_SLUG}" "${BRANCH}" <<'PYEOF' || echo ""
import json, sys, urllib.request

slug, branch = sys.argv[1], sys.argv[2]
url = f"https://api.github.com/repos/{slug}/commits/{branch}"
req = urllib.request.Request(
    url,
    headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "PaperBridgeLocal-Updater",
    },
)
with urllib.request.urlopen(req, timeout=15) as resp:
    data = json.loads(resp.read().decode("utf-8"))
sha = data.get("sha")
if isinstance(sha, str) and sha.strip():
    print(sha.strip())
PYEOF
)"
  fi
  rm -rf "${TMP_DIR}"
  TMP_DIR=""
fi

# ------------------------------------------------------- version marker -----
export PB_PROJECT_ROOT="${PROJECT_ROOT}"
if [ -n "${NEW_SHA}" ]; then
  "${PY}" - "${NEW_SHA}" "${BRANCH}" <<'PYEOF' || true
import json, os, sys
from datetime import datetime, timezone

sha, branch = sys.argv[1], sys.argv[2]
root = os.environ["PB_PROJECT_ROOT"]
payload = {
    "commit_sha": sha,
    "short_sha": sha[:7],
    "branch": branch,
    "updated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
}
target = os.path.join(root, ".paperbridge_version.json")
tmp = os.path.join(root, ".paperbridge_version.json.tmp")
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(payload, f, ensure_ascii=False, indent=2)
os.replace(tmp, target)
PYEOF
fi

# ------------------------------------------------------------- rebuild ------
write_progress 70 "rebuilding" "running" "依存関係とフロントエンドを再構築しています..."
UV_EXE="$({ find "${PROJECT_ROOT}/.runtime_tools" -maxdepth 3 -name uv -type f 2>/dev/null || true; } | head -n 1)"
if [ -n "${UV_EXE}" ] && [ -x "${UV_EXE}" ]; then
  UV_CACHE_DIR="${PROJECT_ROOT}/.runtime_tools/uv-cache" \
  UV_PYTHON_INSTALL_DIR="${PROJECT_ROOT}/.runtime_tools/python" \
  UV_PROJECT_ENVIRONMENT="${PROJECT_ROOT}/.venv" \
    "${UV_EXE}" sync --locked --no-dev || echo "uv sync failed (continuing)"
fi

NODE_EXE="${PROJECT_ROOT}/.runtime_tools/node22/bin/node"
NPM_CLI="${PROJECT_ROOT}/.runtime_tools/node22/lib/node_modules/npm/bin/npm-cli.js"
if [ -x "${NODE_EXE}" ] && [ -f "${NPM_CLI}" ] && [ -d "${PROJECT_ROOT}/frontend" ]; then
  export npm_config_cache="${PROJECT_ROOT}/.runtime_tools/npm-cache"
  STAMP_FILE="${PROJECT_ROOT}/.runtime_tools/frontend-install.stamp"
  LOCK_FILE="${PROJECT_ROOT}/frontend/package-lock.json"
  LOCK_HASH=""
  if [ -f "${LOCK_FILE}" ]; then
    LOCK_HASH="$("${PY}" - "${LOCK_FILE}" <<'PYEOF' || echo ""
import hashlib, sys
h = hashlib.sha256()
with open(sys.argv[1], "rb") as f:
    for chunk in iter(lambda: f.read(65536), b""):
        h.update(chunk)
print(h.hexdigest())
PYEOF
)"
  fi
  CURRENT_STAMP=""
  if [ -f "${STAMP_FILE}" ]; then
    CURRENT_STAMP="$(cat "${STAMP_FILE}" 2>/dev/null || echo "")"
  fi
  NEED_NPM_CI=0
  if [ ! -d "${PROJECT_ROOT}/frontend/node_modules" ]; then
    NEED_NPM_CI=1
  elif [ -n "${LOCK_HASH}" ] && [ "${CURRENT_STAMP}" != "${LOCK_HASH}" ]; then
    NEED_NPM_CI=1
  fi
  FRONTEND_OK=1
  if [ "${NEED_NPM_CI}" -eq 1 ]; then
    echo "running npm ci (package-lock.json changed or node_modules missing)"
    if ! ( cd "${PROJECT_ROOT}/frontend" && "${NODE_EXE}" "${NPM_CLI}" ci ); then
      echo "npm ci failed (continuing)"
      FRONTEND_OK=0
    fi
  fi
  if [ "${FRONTEND_OK}" -eq 1 ] && [ -d "${PROJECT_ROOT}/frontend/node_modules" ]; then
    if ( cd "${PROJECT_ROOT}/frontend" && "${NODE_EXE}" "${NPM_CLI}" run build ); then
      if [ -n "${LOCK_HASH}" ]; then
        mkdir -p "${PROJECT_ROOT}/.runtime_tools"
        printf '%s\n' "${LOCK_HASH}" > "${STAMP_FILE}"
      fi
    else
      echo "frontend rebuild failed (continuing)"
    fi
  fi
fi

# ------------------------------------------- entry-point migration (2026-12) --
# Linux/macOS entry points moved into "Linux・macOS用/". Remove stale root
# copies left by ZIP updates and repoint .desktop shortcuts (git updates
# delete the old files, which would otherwise break existing shortcuts).
if [ -f "${PROJECT_ROOT}/Linux・macOS用/起動する.sh" ]; then
  for _old in "起動する.sh" "初回セットアップ.sh" "CPUモードで起動.sh" \
      "デスクトップにショートカットを作成.sh" "起動する.command" "初回セットアップ.command"; do
    rm -f "${PROJECT_ROOT}/${_old}"
  done
  for _desk in "${HOME}/Desktop"/*.desktop \
      "${HOME}/.local/share/applications/paperbridge-local.desktop"; do
    [ -f "${_desk}" ] || continue
    if grep -q "Exec=\"${PROJECT_ROOT}/起動する.sh\"" "${_desk}" 2>/dev/null; then
      sed -i.bak "s|Exec=\"${PROJECT_ROOT}/起動する.sh\"|Exec=\"${PROJECT_ROOT}/Linux・macOS用/起動する.sh\"|" "${_desk}" && rm -f "${_desk}.bak"
    fi
  done
fi

# ------------------------------------------------------------- relaunch -----
write_progress 90 "relaunching" "running" "アプリを再起動しています..."
rm -f "${USER_DATA_DIR}/.update_in_progress"
chmod +x "${PROJECT_ROOT}/scripts/launcher.sh" 2>/dev/null || true

"${PY}" - "${PROJECT_ROOT}/scripts/launcher.sh" "${BACKEND_PORT}" "${LLAMA_PORT}" "${USER_DATA_DIR}" "${LOG_DIR}/relaunch.log" <<'PYEOF' || fail "アプリの再起動に失敗しました。"
import os
import subprocess
import sys

launcher, bport, lport, user_data, log_file = sys.argv[1:6]
env = os.environ.copy()
env["PAPERBRIDGE_RUNTIME_DIR"] = user_data
with open(log_file, "ab") as logf:
    subprocess.Popen(
        ["bash", launcher, "--port", bport, "--llama-port", lport],
        cwd=os.path.dirname(os.path.dirname(launcher)),
        stdin=subprocess.DEVNULL,
        stdout=logf,
        stderr=logf,
        start_new_session=True,
        close_fds=True,
        env=env,
    )
PYEOF

write_progress 100 "completed" "completed" "アップデートが完了しました。"
echo "=== apply_update.sh finished $(date -u +%FT%TZ) ==="
exit 0
