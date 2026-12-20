#!/usr/bin/env bash
# Test for scripts/setup. Runs in the lint check. Runs a copy of the script as
# root on Linux, simulated with stubs on PATH, so it installs nothing.
set -uo pipefail
scripts="$(cd "$(dirname "$0")" && pwd)"

tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
fail=0

stub() { # stub <path> <body>
  printf '#!/usr/bin/env bash\n%s\n' "$2" >"$1"
  chmod +x "$1"
}

expect() { # expect <name> <exit code of uv> <want exit>
  local name=$1 uv_rc=$2 want_rc=$3
  local dir="$tmp/$uv_rc" rc playwright=no dockerd=no
  local bin="$dir/bin" repo="$dir/repo"
  mkdir -p "$bin" "$repo/scripts/lib" "$repo/e2e/node_modules/.bin"
  cp "$scripts/setup" "$repo/scripts/"
  cp "$scripts/lib/common.sh" "$repo/scripts/lib/"
  touch "$repo/e2e/package-lock.json"

  stub "$bin/uname" 'echo Linux'
  stub "$bin/id" 'echo 0'
  stub "$bin/uv" "exit $uv_rc"
  stub "$bin/npm" 'exit 0'
  stub "$bin/jq" 'exit 0'
  stub "$bin/dockerd" "touch '$dir/dockerd'"
  stub "$bin/docker" "[[ -e '$dir/dockerd' ]]"
  stub "$repo/e2e/node_modules/.bin/playwright" "touch '$dir/playwright'"

  PATH="$bin:/usr/bin:/bin" bash "$repo/scripts/setup" >/dev/null 2>&1; rc=$?
  [[ -e "$dir/playwright" ]] && playwright=yes
  [[ -e "$dir/dockerd" ]] && dockerd=yes
  if [[ $rc -eq $want_rc && $playwright == yes && $dockerd == yes ]]; then
    echo "ok   $name"
  else
    echo "FAIL $name: exit $rc (want $want_rc), playwright $playwright, dockerd $dockerd (want yes, yes)"
    fail=1
  fi
}

expect "uv sync fails, the other steps run" 1 1
expect "every step succeeds" 0 0

exit $fail
