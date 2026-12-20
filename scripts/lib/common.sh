# shellcheck shell=bash
# Sourced by scripts/setup, scripts/test, scripts/lint and scripts/e2e. Not
# executable.

cd "$(dirname "${BASH_SOURCE[0]}")/../.." || exit 1

# Docker Desktop on macOS installs its CLI here without adding it to PATH.
if ! command -v docker >/dev/null 2>&1 && [[ -x /Applications/Docker.app/Contents/Resources/bin/docker ]]; then
  PATH="/Applications/Docker.app/Contents/Resources/bin:$PATH"
fi

is_ci() { [[ "${CI:-}" == "true" ]]; }

step() { printf '\n==> %s\n' "$*"; }

# The locked environment in .venv, with the interpreter of .python-version.
# Does nothing when it is current.
ensure_venv() { uv sync --extra dev --frozen --quiet; }

# playwright <args>: the Playwright CLI of e2e/, with browsers in Playwright's
# default cache. A cloud session presets PLAYWRIGHT_BROWSERS_PATH to a browser
# build that need not match e2e/'s Playwright version, and
# PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD, which would keep the matching one out.
playwright() {
  (cd e2e && env -u PLAYWRIGHT_BROWSERS_PATH -u PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD \
    ./node_modules/.bin/playwright "$@")
}

# ensure_playwright: e2e/'s npm dependencies and the Chromium build of its
# Playwright version. --with-deps installs Chromium's system libraries with
# apt-get; it runs only as root (a cloud session) and in CI.
ensure_playwright() {
  if [[ ! -f e2e/node_modules/.package-lock.json || e2e/package-lock.json -nt e2e/node_modules/.package-lock.json ]]; then
    (cd e2e && npm ci --no-audit --no-fund --loglevel=error)
  fi
  if [[ "$(uname -s)" == Linux ]] && { [[ "$(id -u)" == 0 ]] || is_ci; }; then
    playwright install --with-deps chromium
  else
    playwright install chromium
  fi
}

# wait_db <docker compose command...>: up to 60 s for service db to
# answer a query. pg_isready already succeeds before POSTGRES_DB exists.
wait_db() {
  for _ in $(seq 1 60); do
    "$@" exec -T db psql -U cast2md -d cast2md -c 'select 1' >/dev/null 2>&1 && return 0
    sleep 1
  done
  echo "the database did not answer within 60 s" >&2
  return 1
}
