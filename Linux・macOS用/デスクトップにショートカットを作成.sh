#!/usr/bin/env bash
# PaperBridge Local — デスクトップにショートカットを作成 (Linux)
set -euo pipefail
SRC="${BASH_SOURCE[0]}"
while [ -L "${SRC}" ]; do
  DIR="$(cd -P "$(dirname "${SRC}")" && pwd)"
  SRC="$(readlink "${SRC}")"
  [[ "${SRC}" != /* ]] && SRC="${DIR}/${SRC}"
done
ROOT_DIR="$(cd -P "$(dirname "${SRC}")/.." && pwd)"
exec bash "${ROOT_DIR}/scripts/setup_desktop_shortcut.sh" "$@"
