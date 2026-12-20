#!/usr/bin/env bash
# Stop hook: runs scripts/test before a Claude session ends. Exit 2 on
# failure, because only exit 2 sends Claude back to work; the output goes to
# stderr, which Claude reads.
#
# It blocks once per stop: with stop_hook_active in the hook input and the
# tests still failing, the session may end, and CI reports the failure.
#
# A tree without changes to code, tests, scripts or dependencies relative to
# its upstream has nothing to test.
set -uo pipefail
cd "${CLAUDE_PROJECT_DIR:-$(dirname "$0")/..}" || exit 0

input=""
[[ -t 0 ]] || input=$(cat)
retry=$(jq -r '.stop_hook_active // false' <<<"${input:-{\}}" 2>/dev/null || echo false)

paths=(src tests scripts pyproject.toml uv.lock .python-version compose.test.yaml)
if upstream=$(git rev-parse --verify -q '@{upstream}' || git rev-parse --verify -q origin/main) &&
  git diff --quiet "$upstream" -- "${paths[@]}" &&
  [[ -z "$(git ls-files --others --exclude-standard -- "${paths[@]}")" ]]; then
  exit 0
fi

if ! command -v uv >/dev/null 2>&1; then
  echo "verify.sh: uv not installed, skipping (CI still runs the checks)" >&2
  exit 0
fi

if ! out=$(scripts/test 2>&1); then
  printf 'scripts/test failed:\n%s\n' "$(tail -n 80 <<<"$out")" >&2
  if [[ "$retry" == "true" ]]; then
    echo "verify.sh: still failing after one round; not blocking again. CI will report it." >&2
    exit 0
  fi
  exit 2
fi
exit 0
