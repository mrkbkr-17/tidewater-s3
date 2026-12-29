#!/usr/bin/env bash
# The check for Tidewater S3. Exit 0 when all is well.
#   scripts/check.sh --quick   before each save (the save hook runs it), in seconds: the package compiles and its command
#                              and pages load, then 2. No tests.
#   scripts/check.sh           before a release, on a release line, and in CI: everything, 1 and 2.
# 1. the offline tests (they include the standalone check: none of the concepts left out of the open tools, no Tidewater imports);
# 2. private details and secrets in every file git would save (prints where, never the value). Never skipped.
# Before both, always: private names and details in every file a public copy would hold (the toolkit's search;
# prints where, never what).
set -euo pipefail
cd "$(dirname "$0")/.."
uv run python -m tidewater_toolkit.private_names
case "$#:${1:-}" in
  0:) uv run --group dev pytest -q ;;
  1:--quick)
    uv run python -m compileall -q src scripts tests
    uv run python -c "import tidewater_s3.start, tidewater_s3.cli, tidewater_s3.image, tidewater_s3.web" ;;
  *) echo "usage: scripts/check.sh [--quick]" >&2; exit 2 ;;
esac
uv run python -m tidewater_toolkit.precheck .
