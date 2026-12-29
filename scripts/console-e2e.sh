#!/usr/bin/env bash
# The S3 pages in the real console, in a real browser, offline (tests/test_console_e2e.py): every page, tab, form and button of the sample, in a throwaway console. Nothing
# reaches AWS and nothing is installed; getting the console and the browser the first time needs the network.
#   scripts/console-e2e.sh                        the console at the commit below, kept in the cache folder
#   TW_S3_TEST_CONSOLE=DIR scripts/console-e2e.sh  a console folder of your own (its pages built: web/dist)
#   scripts/console-e2e.sh -k settings            anything after the name goes to pytest
#   scripts/console-e2e.sh --page-shots           no test: makes the pictures for S3's page before the install (scripts/page_shots.py)
set -euo pipefail
cd "$(dirname "$0")/.."

# The console these tests are known to pass with. Move it on when the console changes how it draws a tool's pages.
CONSOLE_REF=34487e59f2c922ba92e1016e1eb77c62ca2d24ed
# The console the pictures are made with: the look people get. At a release, name the one it goes out with.
SHOTS_REF="${SHOTS_REF:-ab6de2e680f01407146f5f8196f4badf916ae9e3}"
CONSOLE_REPO="${CONSOLE_REPO:-$(git remote get-url origin | sed -E 's#/tidewater-s3(\.git)?/?$#/tidewater-console.git#')}"   # beside this one
PLAYWRIGHT=1.66.0

run() { env -u VIRTUAL_ENV uv run --locked --group dev --with "playwright==$PLAYWRIGHT" "$@"; }
case "${1:-}" in
  --ref) echo "$CONSOLE_REF"; exit 0 ;;                                              # for CI, which gets the console itself
  --page-shots) CONSOLE_REF="$SHOTS_REF" ;;
  --install-browser) run playwright install --with-deps chromium; exit 0 ;;     # for CI: needs root
esac
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/tidewater-s3/console-$CONSOLE_REF"
CONSOLE="${TW_S3_TEST_CONSOLE:-$CACHE}"
if [ ! -d "$CONSOLE/tidewater_console" ]; then
  mkdir -p "$(dirname "$CONSOLE")"
  PART="$(mktemp -d "$CONSOLE.XXXXXX")"     # whole or not at all: a clone cut short is never taken for a console
  git clone -q "$CONSOLE_REPO" "$PART"
  git -C "$PART" checkout -q "$CONSOLE_REF"
  mv -T "$PART" "$CONSOLE"
fi
if [ ! -f "$CONSOLE/web/dist/index.html" ]; then
  (cd "$CONSOLE/web" && npm ci --silent --no-audit --no-fund && npm run build --silent)
fi
# Its Python packages, so that the test can start it with no network.
(cd "$CONSOLE" && env -u VIRTUAL_ENV uv run --no-project --with-requirements requirements-dev.txt python -c "import tidewater_console.app")

BOX=""
# "|| true": tidying at the end; a container that stopped by itself is no failure of the test.
stop() { if [ -n "$BOX" ]; then docker stop -t 2 "$BOX" >/dev/null 2>&1 || true; fi; }
trap stop EXIT
if [ -z "${TW_S3_TEST_BROWSER:-}" ] && ! run python - <<'PY' 2>/dev/null
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    p.chromium.launch().close()
PY
then
  # No browser that starts on this machine (not fetched, or a system library is missing): the one in Playwright's own
  # image, reached on this machine only, its names resolving nowhere else.
  PORT="$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')"
  BOX="$(docker run -d --rm --init --network host --memory 2g "mcr.microsoft.com/playwright/python:v$PLAYWRIGHT-noble" sh -c '
    exec $(ls -d /ms-playwright/chromium-*/chrome-linux*/chrome | head -1) --headless=new --no-sandbox --no-first-run \
      --disable-dev-shm-usage --disable-background-networking --remote-debugging-address=127.0.0.1 \
      --remote-debugging-port='"$PORT"' --host-resolver-rules="MAP * ~NOTFOUND , EXCLUDE 127.0.0.1" about:blank')"
  export TW_S3_TEST_BROWSER="http://127.0.0.1:$PORT"
  for _ in $(seq 1 60); do curl -fs "$TW_S3_TEST_BROWSER/json/version" >/dev/null 2>&1 && break; sleep 0.5; done
fi
if [ "${1:-}" = --page-shots ]; then
  run python scripts/page_shots.py --console "$CONSOLE" --browser "${TW_S3_TEST_BROWSER:-}"
  exit
fi
TW_S3_TEST_CONSOLE="$(cd "$CONSOLE" && pwd)" run pytest -q tests/test_console_e2e.py "$@"
