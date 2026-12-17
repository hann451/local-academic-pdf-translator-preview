#!/usr/bin/env bash
# PaperBridge Local — POSIX (Linux / macOS) first-time setup.
#
# Mirrors scripts/setup_wizard.ps1 with the same pinned tool versions:
#   uv 0.11.15 / Python 3.13 (uv-managed) / Node.js v22.20.0 / llama.cpp b12167
# Everything is installed project-locally (.runtime_tools, .venv, tools);
# nothing is installed system-wide.
#
# Usage:
#   scripts/setup_wizard.sh [--model 0.8b|2b|8b] [--accept-license]
#                           [--skip-model] [--force-tools]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${PROJECT_ROOT}"

RUNTIME_TOOLS="${PROJECT_ROOT}/.runtime_tools"
DOWNLOADS="${RUNTIME_TOOLS}/downloads"
FRONTEND_DIR="${PROJECT_ROOT}/frontend"
TOOLS_LLAMA_DIR="${PROJECT_ROOT}/tools/llama.cpp"

UV_VERSION="0.11.15"
NODE_VERSION="v22.20.0"
LLAMA_BUILD="b12167"

MODEL_SIZE="0.8b"
ACCEPT_LICENSE=0
SKIP_MODEL=0
FORCE_TOOLS=0

while [ $# -gt 0 ]; do
  case "$1" in
    --model)
      if [ $# -lt 2 ]; then
        echo "[setup] ERROR: --model にはサイズ (0.8b|2b|8b) を指定してください。" >&2
        exit 2
      fi
      MODEL_SIZE="$2"
      shift 2
      ;;
    --accept-license) ACCEPT_LICENSE=1; shift ;;
    --skip-model) SKIP_MODEL=1; shift ;;
    --force-tools) FORCE_TOOLS=1; shift ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

case "${MODEL_SIZE}" in
  0.8b|2b|8b) ;;
  *)
    echo "[setup] ERROR: 不正なモデルサイズです: ${MODEL_SIZE} (0.8b|2b|8b のいずれかを指定してください)" >&2
    exit 2
    ;;
esac

log() { echo "[setup] $*"; }
die() { echo "[setup] ERROR: $*" >&2; exit 1; }

LLAMA_TMPDIR=""
cleanup_tmp() {
  if [ -n "${LLAMA_TMPDIR:-}" ] && [ -d "${LLAMA_TMPDIR}" ]; then
    rm -rf "${LLAMA_TMPDIR}"
  fi
}
trap cleanup_tmp EXIT

command -v curl >/dev/null 2>&1 || die "curl が必要です。インストールしてから再実行してください。"
command -v tar >/dev/null 2>&1 || die "tar が必要です。"
if ! command -v sha256sum >/dev/null 2>&1 && ! command -v shasum >/dev/null 2>&1; then
  die "sha256sum または shasum が必要です。"
fi

# ---------------------------------------------------------------- platform ---
OS_NAME="$(uname -s)"
ARCH_NAME="$(uname -m)"
case "${OS_NAME}" in
  Linux) PLATFORM="linux" ;;
  Darwin) PLATFORM="darwin" ;;
  *) die "未対応の OS です: ${OS_NAME}（Linux / macOS のみ対応）" ;;
esac
case "${ARCH_NAME}" in
  x86_64|amd64) ARCH="x64" ;;
  arm64|aarch64) ARCH="arm64" ;;
  *) die "未対応のアーキテクチャです: ${ARCH_NAME}" ;;
esac
# A Rosetta-translated terminal on Apple Silicon reports x86_64 via uname -m;
# prefer the native arm64 builds there (Metal acceleration depends on it).
if [ "${PLATFORM}" = "darwin" ] && [ "${ARCH}" = "x64" ]; then
  if [ "$(sysctl -n sysctl.proc_translated 2>/dev/null || echo 0)" = "1" ]; then
    ARCH="arm64"
    log "Rosetta 経由のターミナルを検出したため、Apple Silicon (arm64) 向けビルドを使用します。"
  fi
fi

if [ "${PLATFORM}" = "linux" ] && [ "${ARCH}" = "x64" ]; then
  UV_TRIPLE="x86_64-unknown-linux-gnu"
  NODE_ASSET="node-${NODE_VERSION}-linux-x64.tar.xz"
  LLAMA_GPU_ASSET="llama-${LLAMA_BUILD}-bin-ubuntu-vulkan-x64.tar.gz"
  LLAMA_GPU_DIR="b12167-ubuntu-vulkan-x64"
  LLAMA_CPU_ASSET="llama-${LLAMA_BUILD}-bin-ubuntu-x64.tar.gz"
  LLAMA_CPU_DIR="b12167-ubuntu-x64"
elif [ "${PLATFORM}" = "linux" ]; then
  UV_TRIPLE="aarch64-unknown-linux-gnu"
  NODE_ASSET="node-${NODE_VERSION}-linux-arm64.tar.xz"
  LLAMA_GPU_ASSET="llama-${LLAMA_BUILD}-bin-ubuntu-vulkan-arm64.tar.gz"
  LLAMA_GPU_DIR="b12167-ubuntu-vulkan-arm64"
  LLAMA_CPU_ASSET="llama-${LLAMA_BUILD}-bin-ubuntu-arm64.tar.gz"
  LLAMA_CPU_DIR="b12167-ubuntu-arm64"
elif [ "${ARCH}" = "arm64" ]; then
  UV_TRIPLE="aarch64-apple-darwin"
  NODE_ASSET="node-${NODE_VERSION}-darwin-arm64.tar.gz"
  LLAMA_GPU_ASSET="llama-${LLAMA_BUILD}-bin-macos-arm64.tar.gz"
  LLAMA_GPU_DIR="b12167-macos-arm64"
  LLAMA_CPU_ASSET=""
  LLAMA_CPU_DIR=""
else
  UV_TRIPLE="x86_64-apple-darwin"
  NODE_ASSET="node-${NODE_VERSION}-darwin-x64.tar.gz"
  LLAMA_GPU_ASSET="llama-${LLAMA_BUILD}-bin-macos-x64.tar.gz"
  LLAMA_GPU_DIR="b12167-macos-x64"
  LLAMA_CPU_ASSET=""
  LLAMA_CPU_DIR=""
fi

case "${NODE_ASSET}" in
  *.tar.xz)
    command -v xz >/dev/null 2>&1 || die "xz が必要です（${NODE_ASSET} の展開に使用します）。インストールしてから再実行してください。"
    ;;
esac

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  else
    shasum -a 256 "$1" | awk '{print $1}'
  fi
}

# Pinned SHA-256 checksums for llama.cpp b12167 official release assets.
llama_expected_sha256() {
  case "$1" in
    llama-b12167-bin-ubuntu-x64.tar.gz)
      echo "b9fcdc51ca6e747085070ae01c7c8acaecdfeb4b6c8386166e2d4b067b36186f" ;;
    llama-b12167-bin-ubuntu-vulkan-x64.tar.gz)
      echo "0a27da2be4ea383e18eb7558f7e5b05f1a3b5876ec141415e8f6d3c192932931" ;;
    llama-b12167-bin-ubuntu-arm64.tar.gz)
      echo "17fda66c2c358d32dc7d3b15089b4ba01de207e7ac78832fefe54bb9f3390dd5" ;;
    llama-b12167-bin-ubuntu-vulkan-arm64.tar.gz)
      echo "295aabea5de552f0c9786c8c56bb8104c38eb752131643fe4688e36a95d2adc8" ;;
    llama-b12167-bin-macos-arm64.tar.gz)
      echo "2b7324ea05035e2cd7ba4ca54b695575c65752e2cef15291a4531b8a1fafbe12" ;;
    llama-b12167-bin-macos-x64.tar.gz)
      echo "db6df599cf86fc5329a5e2f46f3081a5befa3e665936538cf8093e5b16658560" ;;
    *)
      echo "" ;;
  esac
}

download() { # url dest
  local url="$1" dest="$2"
  if [ "${FORCE_TOOLS}" -eq 0 ] && [ -s "${dest}" ]; then
    log "ダウンロード済み: $(basename "${dest}")"
    return 0
  fi
  log "ダウンロード中: ${url}"
  curl -fL --retry 3 --progress-bar -o "${dest}.tmp" "${url}"
  mv "${dest}.tmp" "${dest}"
}

mkdir -p "${DOWNLOADS}" "${TOOLS_LLAMA_DIR}"

# --------------------------------------------------------------------- uv ---
UV_DIR="${RUNTIME_TOOLS}/uv-${UV_VERSION}"
UV_EXE="${UV_DIR}/uv-${UV_TRIPLE}/uv"
if [ "${FORCE_TOOLS}" -eq 1 ] || [ ! -x "${UV_EXE}" ]; then
  UV_TARBALL="${DOWNLOADS}/uv-${UV_VERSION}-${UV_TRIPLE}.tar.gz"
  download "https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-${UV_TRIPLE}.tar.gz" "${UV_TARBALL}"
  download "https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-${UV_TRIPLE}.tar.gz.sha256" "${UV_TARBALL}.sha256"
  EXPECTED="$(awk '{print $1; exit}' "${UV_TARBALL}.sha256")"
  ACTUAL="$(sha256_of "${UV_TARBALL}")"
  if [ -z "${EXPECTED}" ] || [ "${EXPECTED}" != "${ACTUAL}" ]; then
    rm -f "${UV_TARBALL}" "${UV_TARBALL}.sha256"
    die "uv のチェックサムが一致しません。"
  fi
  rm -rf "${UV_DIR}"
  mkdir -p "${UV_DIR}"
  tar --no-same-owner -xzf "${UV_TARBALL}" -C "${UV_DIR}"
  if [ "${PLATFORM}" = "darwin" ]; then
    xattr -dr com.apple.quarantine "${UV_DIR}" 2>/dev/null || true
  fi
fi
log "uv: $("${UV_EXE}" --version)"

# ------------------------------------------------------- Python + .venv -----
export UV_CACHE_DIR="${RUNTIME_TOOLS}/uv-cache"
export UV_PYTHON_INSTALL_DIR="${RUNTIME_TOOLS}/python"
export UV_PROJECT_ENVIRONMENT="${PROJECT_ROOT}/.venv"
log "Python 3.13 を準備中..."
"${UV_EXE}" python install 3.13 --no-bin --no-registry >/dev/null
log "バックエンド依存関係を構築中 (uv sync)..."
"${UV_EXE}" sync --python 3.13 --locked --no-dev
VENV_PY="${PROJECT_ROOT}/.venv/bin/python"
[ -x "${VENV_PY}" ] || die ".venv/bin/python が見つかりません。Python 環境構築に失敗しました。"

# -------------------------------------------------------------------- Node ---
NODE_DIR="${RUNTIME_TOOLS}/node22"
NODE_EXE="${NODE_DIR}/bin/node"
NPM_CLI="${NODE_DIR}/lib/node_modules/npm/bin/npm-cli.js"
if [ "${FORCE_TOOLS}" -eq 1 ] || [ ! -x "${NODE_EXE}" ]; then
  NODE_TARBALL="${DOWNLOADS}/${NODE_ASSET}"
  NODE_SHASUMS="${DOWNLOADS}/SHASUMS256-${NODE_VERSION}.txt"
  download "https://nodejs.org/dist/${NODE_VERSION}/${NODE_ASSET}" "${NODE_TARBALL}"
  download "https://nodejs.org/dist/${NODE_VERSION}/SHASUMS256.txt" "${NODE_SHASUMS}"
  EXPECTED="$(awk -v f="${NODE_ASSET}" '$2 == f {print $1; exit}' "${NODE_SHASUMS}")"
  ACTUAL="$(sha256_of "${NODE_TARBALL}")"
  if [ -z "${EXPECTED}" ] || [ "${EXPECTED}" != "${ACTUAL}" ]; then
    rm -f "${NODE_TARBALL}" "${NODE_SHASUMS}"
    die "Node.js のチェックサムが一致しません。"
  fi
  rm -rf "${NODE_DIR}"
  mkdir -p "${NODE_DIR}"
  case "${NODE_ASSET}" in
    *.tar.xz) tar --no-same-owner -xJf "${NODE_TARBALL}" -C "${NODE_DIR}" --strip-components=1 ;;
    *) tar --no-same-owner -xzf "${NODE_TARBALL}" -C "${NODE_DIR}" --strip-components=1 ;;
  esac
  if [ "${PLATFORM}" = "darwin" ]; then
    xattr -dr com.apple.quarantine "${NODE_DIR}" 2>/dev/null || true
  fi
fi
log "Node: $("${NODE_EXE}" --version)"

# npm lifecycle scripts (esbuild postinstall etc.) invoke bare `node`,
# so the bundled Node must be on PATH, not only referenced by absolute path.
export PATH="${NODE_DIR}/bin:${PATH}"

# ---------------------------------------------------------------- frontend ---
export npm_config_cache="${RUNTIME_TOOLS}/npm-cache"
LOCK_HASH="$(sha256_of "${FRONTEND_DIR}/package-lock.json")"
STAMP_FILE="${RUNTIME_TOOLS}/frontend-install.stamp"
if [ "${FORCE_TOOLS}" -eq 0 ] \
   && [ -d "${FRONTEND_DIR}/node_modules" ] \
   && [ -f "${FRONTEND_DIR}/dist/index.html" ] \
   && [ -f "${STAMP_FILE}" ] \
   && [ "$(cat "${STAMP_FILE}")" = "${LOCK_HASH}" ]; then
  log "フロントエンドは構築済みのため省略します。"
else
  log "フロントエンド依存関係を導入中 (npm ci)..."
  if ! (cd "${FRONTEND_DIR}" && "${NODE_EXE}" "${NPM_CLI}" ci); then
    log "npm ci に失敗したため npm install を試行します..."
    (cd "${FRONTEND_DIR}" && "${NODE_EXE}" "${NPM_CLI}" install)
  fi
  log "フロントエンドをビルド中 (npm run build)..."
  (cd "${FRONTEND_DIR}" && "${NODE_EXE}" "${NPM_CLI}" run build)
  echo "${LOCK_HASH}" > "${STAMP_FILE}"
fi

# --------------------------------------------------------------- llama.cpp ---
install_llama() { # asset dirname
  local asset="$1" dirname="$2"
  local dest="${TOOLS_LLAMA_DIR}/${dirname}"
  if [ "${FORCE_TOOLS}" -eq 0 ] && [ -x "${dest}/llama-server" ]; then
    log "llama.cpp 導入済み: ${dirname}"
    return 0
  fi
  local tarball="${DOWNLOADS}/${asset}"
  download "https://github.com/ggml-org/llama.cpp/releases/download/${LLAMA_BUILD}/${asset}" "${tarball}"

  local expected actual
  expected="$(llama_expected_sha256 "${asset}")"
  [ -n "${expected}" ] || die "llama.cpp (${asset}) の既知チェックサムが定義されていません。"
  actual="$(sha256_of "${tarball}")"
  if [ "${expected}" != "${actual}" ]; then
    rm -f "${tarball}"
    die "llama.cpp (${asset}) のチェックサムが一致しません。"
  fi

  LLAMA_TMPDIR="$(mktemp -d)"
  tar --no-same-owner -xzf "${tarball}" -C "${LLAMA_TMPDIR}"
  local found
  found="$({ find "${LLAMA_TMPDIR}" -name "llama-server" -type f || true; } | head -n 1)"
  [ -n "${found}" ] || die "${asset} の中に llama-server が見つかりません。"
  rm -rf "${dest}"
  mkdir -p "${dest}"
  cp -Rp "$(dirname "${found}")/." "${dest}/"
  chmod +x "${dest}/llama-server" 2>/dev/null || true
  if [ "${PLATFORM}" = "darwin" ]; then
    xattr -dr com.apple.quarantine "${dest}" 2>/dev/null || true
    # Apple Silicon refuses to execute downloaded binaries whose signature
    # is broken or missing; ad-hoc re-sign the shipped Mach-O files on a
    # best-effort basis so first launch does not die in Gatekeeper.
    if command -v codesign >/dev/null 2>&1; then
      find "${dest}" -type f \( -name "*.dylib" -o -name "llama-*" \) -print0 2>/dev/null \
        | while IFS= read -r -d '' f; do
            codesign --force --sign - "${f}" >/dev/null 2>&1 || true
          done
    fi
  fi
  rm -rf "${LLAMA_TMPDIR}"
  LLAMA_TMPDIR=""
  log "llama.cpp 導入完了: ${dirname}"
}

install_llama "${LLAMA_GPU_ASSET}" "${LLAMA_GPU_DIR}"
if [ -n "${LLAMA_CPU_ASSET}" ]; then
  install_llama "${LLAMA_CPU_ASSET}" "${LLAMA_CPU_DIR}"
fi

if [ "${PLATFORM}" = "darwin" ]; then
  # Files extracted from a browser-downloaded ZIP carry the quarantine
  # attribute; clear it from the double-click entry points and scripts so
  # the first Finder launch is not blocked by Gatekeeper.
  xattr -dr com.apple.quarantine \
    "${PROJECT_ROOT}/Linux・macOS用"/*.command "${PROJECT_ROOT}/Linux・macOS用"/*.sh "${SCRIPT_DIR}"/*.sh \
    2>/dev/null || true
fi

# -------------------------------------------------------------------- model ---
if [ "${SKIP_MODEL}" -eq 0 ]; then
  if "${VENV_PY}" "${SCRIPT_DIR}/paperbridge_cli.py" active-model >/dev/null 2>&1; then
    log "利用可能なモデルが既に登録されているため、モデルのダウンロードを省略します。"
  else
    log "翻訳モデル (${MODEL_SIZE}) をダウンロードします..."
    DL_ARGS=(--size "${MODEL_SIZE}")
    if [ "${ACCEPT_LICENSE}" -eq 1 ]; then
      DL_ARGS+=(--accept-license)
    fi
    "${VENV_PY}" "${SCRIPT_DIR}/paperbridge_cli.py" download-model "${DL_ARGS[@]}"
  fi
fi

# -------------------------------------------------------------------- fonts ---
FONT_JSON="$("${VENV_PY}" "${SCRIPT_DIR}/paperbridge_cli.py" font-check 2>/dev/null || echo '{}')"
echo "[setup] フォント検出: ${FONT_JSON}"
case "${FONT_JSON}" in
  ""|"{}"|*'"serif": null'*|*'"sans": null'*)
    echo "[setup] 注意: 日本語フォントの検出に失敗したか、日本語フォントが見つかりませんでした。PDF 組版で文字化けする可能性があります。"
    if [ "${PLATFORM}" = "linux" ]; then
      echo "[setup]   例: sudo apt install fonts-noto-cjk fonts-noto-cjk-extra"
    else
      echo "[setup]   Noto Sans JP / Noto Serif JP を ~/Library/Fonts へ入れてください。"
    fi
    ;;
esac

log "セットアップが完了しました。起動は ./Linux・macOS用/起動する.sh （または scripts/launcher.sh）です。"
