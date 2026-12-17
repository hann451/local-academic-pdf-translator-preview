#!/usr/bin/env bash
# PaperBridge Local — CPU モードで起動 (Linux / macOS)
set -euo pipefail
SRC="${BASH_SOURCE[0]}"
while [ -L "${SRC}" ]; do
  DIR="$(cd -P "$(dirname "${SRC}")" && pwd)"
  SRC="$(readlink "${SRC}")"
  [[ "${SRC}" != /* ]] && SRC="${DIR}/${SRC}"
done
ROOT_DIR="$(cd -P "$(dirname "${SRC}")/.." && pwd)"
exec bash "${ROOT_DIR}/scripts/launcher.sh" --cpu "$@"
