#!/bin/bash
# macOS: double-click entry point (Finder opens .command in Terminal).
exec bash "$(dirname "$0")/初回セットアップ.sh" "$@"
