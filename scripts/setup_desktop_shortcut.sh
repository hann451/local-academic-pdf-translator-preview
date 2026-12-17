#!/usr/bin/env bash
# PaperBridge Local — create a Linux desktop shortcut (.desktop file).
# macOS is not supported by this script; start the app via Linux・macOS用/起動する.sh.
set -euo pipefail

if [ "$(uname -s)" != "Linux" ]; then
  echo "このスクリプトは Linux 専用です。macOS では Linux・macOS用/起動する.sh から起動してください。" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
LAUNCHER="${PROJECT_ROOT}/Linux・macOS用/起動する.sh"
chmod +x "${LAUNCHER}" 2>/dev/null || true

DESKTOP_DIR=""
if command -v xdg-user-dir >/dev/null 2>&1; then
  DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
fi
DESKTOP_DIR="${DESKTOP_DIR:-${XDG_DESKTOP_DIR:-${HOME}/Desktop}}"
APPS_DIR="${HOME}/.local/share/applications"
mkdir -p "${DESKTOP_DIR}" "${APPS_DIR}"

# Escape path for freedesktop Desktop Entry Exec="..." (backslash-escape \, ", `, $ and double %).
escape_desktop_exec() {
  local s="$1"
  s="${s//\\/\\\\}"
  s="${s//\"/\\\"}"
  s="${s//\`/\\\`}"
  s="${s//\$/\\\$}"
  s="${s//%/%%}"
  printf '%s' "${s}"
}

EXEC_ESCAPED="$(escape_desktop_exec "${LAUNCHER}")"

write_entry() {
  local dest="$1"
  cat > "${dest}" <<EOF
[Desktop Entry]
Type=Application
Name=PaperBridge Local
Comment=学術 PDF をローカルで翻訳する
Exec="${EXEC_ESCAPED}"
Path=${PROJECT_ROOT}
Terminal=true
Categories=Office;Education;
EOF
  chmod +x "${dest}"
  echo "作成しました: ${dest}"
}

write_entry "${DESKTOP_DIR}/PaperBridge Local.desktop"
write_entry "${APPS_DIR}/paperbridge-local.desktop"
