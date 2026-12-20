#!/usr/bin/env bash
# PostToolUse hook for Edit/Write/MultiEdit: ruff on a changed Python file.
# Formatting is applied; a lint finding ends with exit 2 and goes to stderr,
# which makes Claude fix it before it goes on.
#
# F401 is left to scripts/lint: an import is often written one edit before its
# first use.
set -uo pipefail
cd "${CLAUDE_PROJECT_DIR:-$(dirname "$0")/../..}" || exit 0

file=$(jq -r '.tool_input.file_path // empty')
[[ "$file" == *.py && -f "$file" ]] || exit 0
[[ -x .venv/bin/ruff ]] || exit 0

if ! out=$(.venv/bin/ruff format --quiet "$file" 2>&1 && .venv/bin/ruff check --quiet --ignore F401 "$file" 2>&1); then
  printf 'ruff: %s\n%s\n' "$file" "$out" >&2
  exit 2
fi
exit 0
