#!/usr/bin/env bash
# Run the checks the CI test job runs, in CI order, plus a local hygiene scan.
# CI's test job calls this script, so the step list lives here only. Run from anywhere: ./scripts/verify.sh
set -euo pipefail
cd "$(dirname "$0")/.."

PY="${PYTHON:-python3}"

step() { printf '\n==> %s\n' "$*"; }

step "Lint"
ruff check src tests scripts examples
step "Run tests"
"$PY" -m pytest -q
step "Compile sources"
"$PY" -m compileall -q src tests scripts examples
step "Check version sync"
"$PY" scripts/check_version_sync.py
step "Check the demo page's chat actually answers"
node scripts/check_demo_page.mjs
step "Scan tracked files for company info"
"$PY" scripts/check_hygiene.py --mode tree --redact

printf '\nAll checks passed.\n'
