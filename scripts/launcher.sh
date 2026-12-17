#!/usr/bin/env bash
# PaperBridge Local — POSIX (Linux / macOS) launcher.
#
# Mirrors scripts/launcher.ps1: starts llama-server with the active model
# (GPU build first, CPU fallback), then the FastAPI backend, and opens the
# browser. Ctrl+C (or closing this terminal) stops both processes.
#
# Usage:
#   scripts/launcher.sh [--cpu] [--no-browser] [--port 8080] [--llama-port 8000]
set -euo pipefail

# macOS GUI-spawned shells default to a 256 file-descriptor soft limit,
# which llama-server + the backend can hit. Raise ONLY the soft limit and
# only when it is below 4096 (never lower an existing higher limit).
_soft_nofile="$(ulimit -Sn 2>/dev/null || echo 0)"
case "${_soft_nofile}" in ''|*[!0-9]*) _soft_nofile=0 ;; esac
if [ "${_soft_nofile}" -lt 4096 ]; then
  ulimit -Sn 4096 2>/dev/null || true
fi
unset _soft_nofile

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${PROJECT_ROOT}"

VENV_PY="${PROJECT_ROOT}/.venv/bin/python"
FORCE_CPU=0
NO_BROWSER=0
BACKEND_PORT="${PAPERBRIDGE_PORT:-8080}"
LLAMA_PORT="8000"

log() { echo "[launcher] $*"; }
die() { echo "[launcher] ERROR: $*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --cpu) FORCE_CPU=1; shift ;;
    --no-browser) NO_BROWSER=1; shift ;;
    --port)
      if [ $# -lt 2 ]; then
        echo "[launcher] ERROR: --port にはポート番号を指定してください。" >&2
        exit 2
      fi
      BACKEND_PORT="$2"
      shift 2
      ;;
    --llama-port)
      if [ $# -lt 2 ]; then
        echo "[launcher] ERROR: --llama-port にはポート番号を指定してください。" >&2
        exit 2
      fi
      LLAMA_PORT="$2"
      shift 2
      ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

validate_port() { # label value
  local label="$1" val="$2"
  case "${val}" in
    ""|*[!0-9]*) die "${label} には 1〜65535 の数値を指定してください: ${val}" ;;
  esac
  if [ "${val}" -lt 1 ] || [ "${val}" -gt 65535 ]; then
    die "${label} は 1〜65535 の範囲で指定してください: ${val}"
  fi
}

validate_port "--port" "${BACKEND_PORT}"
validate_port "--llama-port" "${LLAMA_PORT}"

command -v curl >/dev/null 2>&1 || die "curl が必要です。インストールしてから再実行してください。"

# Sanitize inherited NO_PROXY/no_proxy (strip bracketed IPv6 that crashes httpx,
# drop IPv6 CIDRs, convert [ipv6]:port) while preserving existing entries, and
# append loopback entries (localhost, 127.0.0.1, ::1) if missing.
normalize_no_proxy() {
  local raw="${1:-}"
  local result=""
  local item trimmed stripped
  local has_localhost=0 has_ipv4=0 has_ipv6=0
  local old_ifs="${IFS}"
  # Disable pathname expansion while splitting: entries such as "*" or
  # "[::1]" are glob patterns and must never expand to file names.
  local noglob_restore=0
  case "$-" in
    *f*) ;;
    *) set -f; noglob_restore=1 ;;
  esac
  IFS=','
  for item in ${raw}; do
    trimmed="${item#"${item%%[![:space:]]*}"}"
    trimmed="${trimmed%"${trimmed##*[![:space:]]}"}"
    [ -z "${trimmed}" ] && continue
    [ "${trimmed}" = "[]" ] && continue
    case "${trimmed}" in
      \[*\]:*)
        trimmed="all://${trimmed}"
        ;;
      \[*\]/*)
        continue
        ;;
      \[*\])
        stripped="${trimmed#\[}"
        trimmed="${stripped%\]}"
        [ -z "${trimmed}" ] && continue
        ;;
      *:*/*)
        case "${trimmed}" in
          *://*) ;;
          *) continue ;;
        esac
        ;;
    esac
    case "${trimmed}" in
      localhost) has_localhost=1 ;;
      127.0.0.1) has_ipv4=1 ;;
      ::1) has_ipv6=1 ;;
    esac
    if [ -z "${result}" ]; then
      result="${trimmed}"
    else
      result="${result},${trimmed}"
    fi
  done
  IFS="${old_ifs}"
  if [ "${noglob_restore}" -eq 1 ]; then set +f; fi
  [ "${has_localhost}" -eq 0 ] && result="${result:+${result},}localhost"
  [ "${has_ipv4}" -eq 0 ] && result="${result:+${result},}127.0.0.1"
  [ "${has_ipv6}" -eq 0 ] && result="${result:+${result},}::1"
  printf '%s' "${result}"
}

export NO_PROXY="$(normalize_no_proxy "${NO_PROXY:-}")"
export no_proxy="$(normalize_no_proxy "${no_proxy:-${NO_PROXY}}")"

# ------------------------------------------------------------- preflight -----
if [ ! -x "${VENV_PY}" ] || [ ! -f "${PROJECT_ROOT}/frontend/dist/index.html" ]; then
  log "初回セットアップが完了していないため、setup_wizard.sh を実行します..."
  bash "${SCRIPT_DIR}/setup_wizard.sh"
fi

ENV_SCRIPT="$("${VENV_PY}" "${SCRIPT_DIR}/paperbridge_cli.py" launcher-env)" || die "launcher-env の取得に失敗しました。"
eval "${ENV_SCRIPT}"
: "${RUNTIME_DIR:?}" "${MODEL_PATH:-}" "${VULKAN_EXE:-}" "${CPU_EXE:-}"

if [ -z "${MODEL_PATH}" ]; then
  log "翻訳モデルが未登録のため、モデルセットアップを実行します..."
  "${VENV_PY}" "${SCRIPT_DIR}/paperbridge_cli.py" download-model --size 0.8b
  ENV_SCRIPT="$("${VENV_PY}" "${SCRIPT_DIR}/paperbridge_cli.py" launcher-env)" || die "launcher-env の再取得に失敗しました。"
  eval "${ENV_SCRIPT}"
  [ -n "${MODEL_PATH}" ] || die "モデルの登録に失敗しました。"
fi

LOG_DIR="${RUNTIME_DIR}/logs"
mkdir -p "${LOG_DIR}"

# Double-launch guard: if the backend port already serves the app, another
# instance is running. Show it in the browser and exit WITHOUT touching the
# running llama-server (this check runs before any trap is installed).
if curl -fsS --max-time 2 "http://127.0.0.1:${BACKEND_PORT}/" >/dev/null 2>&1; then
  log "PaperBridge Local は既に起動しています: http://127.0.0.1:${BACKEND_PORT}/"
  if [ "${NO_BROWSER}" -eq 0 ]; then
    if [ "$(uname -s)" = "Darwin" ]; then
      open "http://127.0.0.1:${BACKEND_PORT}/" >/dev/null 2>&1 || true
    elif command -v xdg-open >/dev/null 2>&1; then
      xdg-open "http://127.0.0.1:${BACKEND_PORT}/" >/dev/null 2>&1 || true
    fi
  fi
  exit 0
fi

LLAMA_PID=""
LLAMA_BOOTING_PID=""
LLAMA_OWNED=0
BACKEND_PID=""
CLEANED=0

cleanup() {
  [ "${CLEANED}" -eq 1 ] && return 0
  CLEANED=1
  if [ -n "${BACKEND_PID}" ]; then
    kill "${BACKEND_PID}" 2>/dev/null || true
  fi
  if [ -n "${LLAMA_BOOTING_PID}" ]; then
    kill "${LLAMA_BOOTING_PID}" 2>/dev/null || true
  fi
  # stop-llama stops whoever currently serves the port (which also covers a
  # server restarted by an in-app model switch), so it must run ONLY for a
  # server this launcher started itself, and never while a self-update is
  # in progress (the updater owns process management then).
  if [ "${LLAMA_OWNED}" -eq 1 ] && [ ! -f "${RUNTIME_DIR}/.update_in_progress" ] && [ -x "${VENV_PY}" ]; then
    PAPERBRIDGE_RUNTIME_DIR="${RUNTIME_DIR}" \
      "${VENV_PY}" "${SCRIPT_DIR}/paperbridge_cli.py" stop-llama --port "${LLAMA_PORT}" >/dev/null 2>&1 || true
  fi
}
trap 'cleanup; exit 130' INT
trap 'cleanup; exit 143' TERM
trap 'cleanup; exit 129' HUP
trap cleanup EXIT

llama_healthy() {
  curl -fsS --max-time 2 "http://127.0.0.1:${LLAMA_PORT}/health" >/dev/null 2>&1
}

start_llama() { # exe use_cpu(0/1)
  local exe="$1" use_cpu="$2"
  local -a cli_args=(--port "${LLAMA_PORT}")
  if [ "${use_cpu}" = "1" ]; then cli_args+=(--cpu); fi

  local raw_args
  raw_args="$("${VENV_PY}" "${SCRIPT_DIR}/paperbridge_cli.py" llama-args "${cli_args[@]}")" || {
    echo "[launcher] llama-args の取得に失敗しました。" >&2
    return 1
  }
  if [ -z "${raw_args}" ]; then
    echo "[launcher] llama-args の出力が空です。" >&2
    return 1
  fi

  # NOTE: no mapfile here — macOS ships bash 3.2, which lacks it.
  local -a args=()
  local line
  while IFS= read -r line; do
    if [ -n "${line}" ]; then
      args+=("${line}")
    fi
  done <<EOF
${raw_args}
EOF
  if [ "${#args[@]}" -eq 0 ]; then
    echo "[launcher] llama-server の起動引数を構築できませんでした。" >&2
    return 1
  fi

  log "llama-server を起動中: ${exe}"
  # exec inside the subshell so $! is the llama-server PID itself (a plain
  # `cd && cmd &` would leave $! pointing at a wrapper subshell and the
  # cleanup trap would miss the real server process).
  # Pass LLAMA_API_KEY via environment so the secret is not exposed in process args.
  (
    if [ -n "${LLAMA_API_KEY_VALUE:-}" ]; then
      export LLAMA_API_KEY="${LLAMA_API_KEY_VALUE}"
    fi
    cd "$(dirname "${exe}")" && exec nohup "${exe}" "${args[@]}"
  ) >> "${LOG_DIR}/llama-server.out.log" 2>> "${LOG_DIR}/llama-server.err.log" &
  LLAMA_PID=$!
  LLAMA_BOOTING_PID="${LLAMA_PID}"
  local waited=0
  while [ "${waited}" -lt 90 ]; do
    if llama_healthy; then
      LLAMA_BOOTING_PID=""
      LLAMA_OWNED=1
      log "llama-server が起動しました (PID=${LLAMA_PID})"
      return 0
    fi
    if ! kill -0 "${LLAMA_PID}" 2>/dev/null; then
      LLAMA_BOOTING_PID=""
      echo "[launcher] llama-server が異常終了しました。ログ: ${LOG_DIR}/llama-server.err.log" >&2
      tail -n 20 "${LOG_DIR}/llama-server.err.log" >&2 || true
      return 1
    fi
    sleep 2
    waited=$((waited + 2))
  done
  echo "[launcher] llama-server の起動がタイムアウトしました。ログ: ${LOG_DIR}/llama-server.err.log" >&2
  return 1
}

# ------------------------------------------------------------ llama-server ---
LLAMA_API_KEY_VALUE="${PAPERBRIDGE_LLAMA_API_KEY:-${LLAMA_API_KEY:-}}"
if llama_healthy; then
  log "既に起動している llama-server (port ${LLAMA_PORT}) を利用します。"
else
  if [ -z "${LLAMA_API_KEY_VALUE}" ]; then
    LLAMA_API_KEY_VALUE="$("${VENV_PY}" -c 'import secrets; print(secrets.token_urlsafe(32))')"
  fi
  CHOSEN_EXE=""
  USE_CPU=0
  if [ "${FORCE_CPU}" -eq 1 ]; then
    CHOSEN_EXE="${CPU_EXE}"
    USE_CPU=1
  elif [ -n "${VULKAN_EXE}" ]; then
    CHOSEN_EXE="${VULKAN_EXE}"
  else
    CHOSEN_EXE="${CPU_EXE}"
    USE_CPU=1
  fi
  [ -n "${CHOSEN_EXE}" ] || die "llama-server が見つかりません。scripts/setup_wizard.sh を実行してください。"
  if ! start_llama "${CHOSEN_EXE}" "${USE_CPU}"; then
    if [ "${USE_CPU}" -eq 0 ] && [ -n "${CPU_EXE}" ]; then
      log "GPU 版で起動できなかったため、CPU モード (-ngl 0) で再試行します..."
      if [ -n "${LLAMA_PID}" ]; then
        kill "${LLAMA_PID}" 2>/dev/null || true
      fi
      wait_free=0
      while [ "${wait_free}" -lt 15 ]; do
        if ! llama_healthy && { [ -z "${LLAMA_PID}" ] || ! kill -0 "${LLAMA_PID}" 2>/dev/null; }; then
          break
        fi
        sleep 1
        wait_free=$((wait_free + 1))
      done
      LLAMA_PID=""
      LLAMA_BOOTING_PID=""
      start_llama "${CPU_EXE}" 1 || die "llama-server を起動できませんでした。"
    else
      die "llama-server を起動できませんでした。"
    fi
  fi
fi

# ---------------------------------------------------------------- backend ----
log "バックエンドを起動中 (port ${BACKEND_PORT})..."
PAPERBRIDGE_PORT="${BACKEND_PORT}" \
PAPERBRIDGE_RUNTIME_DIR="${RUNTIME_DIR}" \
PAPERBRIDGE_LLAMA_BASE_URL="http://127.0.0.1:${LLAMA_PORT}/v1" \
PAPERBRIDGE_LLAMA_API_KEY="${LLAMA_API_KEY_VALUE}" \
PAPERBRIDGE_LLAMA_SERVER_EXE="${VULKAN_EXE}" \
PAPERBRIDGE_LLAMA_CPU_SERVER_EXE="${CPU_EXE}" \
nohup "${VENV_PY}" -m uvicorn backend.api.app:app \
  --host 127.0.0.1 --port "${BACKEND_PORT}" \
  >> "${LOG_DIR}/backend.out.log" 2>> "${LOG_DIR}/backend.err.log" &
BACKEND_PID=$!

BACKEND_READY=0
waited=0
while [ "${waited}" -lt 60 ]; do
  if ! kill -0 "${BACKEND_PID}" 2>/dev/null; then
    echo "[launcher] バックエンドが異常終了しました。ログ: ${LOG_DIR}/backend.err.log" >&2
    tail -n 20 "${LOG_DIR}/backend.err.log" >&2 || true
    exit 1
  fi
  if curl -fsS --max-time 2 "http://127.0.0.1:${BACKEND_PORT}/" >/dev/null 2>&1; then
    if kill -0 "${BACKEND_PID}" 2>/dev/null; then
      BACKEND_READY=1
      break
    fi
  fi
  sleep 1
  waited=$((waited + 1))
done

if [ "${BACKEND_READY}" -ne 1 ]; then
  echo "[launcher] バックエンドの起動がタイムアウトしました。ログ: ${LOG_DIR}/backend.err.log" >&2
  tail -n 20 "${LOG_DIR}/backend.err.log" >&2 || true
  exit 1
fi

APP_URL="http://127.0.0.1:${BACKEND_PORT}/"
log "PaperBridge Local が起動しました: ${APP_URL}"
log "終了するには Ctrl+C を押してください。"

if [ "${NO_BROWSER}" -eq 0 ]; then
  if [ "$(uname -s)" = "Darwin" ]; then
    open "${APP_URL}" >/dev/null 2>&1 || true
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "${APP_URL}" >/dev/null 2>&1 || true
  fi
fi

wait "${BACKEND_PID}"
