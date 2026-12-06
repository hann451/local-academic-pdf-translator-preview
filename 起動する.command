#!/bin/bash
# macOS: double-click entry point (Finder opens .command in Terminal).
exec bash "$(dirname "$0")/起動する.sh" "$@"
