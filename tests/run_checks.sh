#!/usr/bin/env bash
# Module: tests/run_checks.sh
# Purpose: the one entry point for this module's checks, named by `checks:` in module.yaml.
# Usage:   bash tests/run_checks.sh quick|full
#          Both levels run every tests/test_*.py through unittest discovery, then the
#          prose check of the Markdown files (tests/test_house_rules.py): the whole
#          suite takes about one minute, so there is nothing slower to hold back for full.
# Inputs:  VICARIUS_MODULE_PYTHON overrides the interpreter (default /usr/bin/python3).
#          TMPDIR says where the temporary registry folder is made (default /tmp).
# Outputs: unittest's own report; exit 0 when every test passes, 1 when any fails,
#          64 on bad usage, 69 when the interpreter is missing.
# No card, no network, no real registry: CUDA_VISIBLE_DEVICES is emptied, the catalog
# tests use a fake ssh runner, and VICARIUS_3D_REGISTRY_ROOT points at a temporary
# folder that is removed on exit. ffmpeg makes 64-pixel clips on the processor.
set -euo pipefail

EXIT_USAGE=64
EXIT_UNAVAILABLE=69
DEFAULT_PYTHON=/usr/bin/python3

LEVEL="${1:-}"
case "$LEVEL" in
    quick|full) ;;
    *) echo "usage: bash tests/run_checks.sh quick|full" >&2; exit "$EXIT_USAGE" ;;
esac

PY="${VICARIUS_MODULE_PYTHON:-$DEFAULT_PYTHON}"
if ! command -v "$PY" >/dev/null 2>&1; then
    echo "run_checks.sh: no Python interpreter at $PY; set VICARIUS_MODULE_PYTHON to one." >&2
    exit "$EXIT_UNAVAILABLE"
fi

cd "$(dirname "$0")/.."

REGISTRY_ROOT="$(mktemp -d)"
trap 'rm -rf "$REGISTRY_ROOT"' EXIT
export VICARIUS_3D_REGISTRY_ROOT="$REGISTRY_ROOT"
export CUDA_VISIBLE_DEVICES=""

failed=0
echo "== run_checks $LEVEL: $PY -B -m unittest discover -s tests -q"
"$PY" -B -m unittest discover -s tests -q || failed=1
echo "== run_checks $LEVEL: $PY -B tests/test_house_rules.py"
"$PY" -B tests/test_house_rules.py || failed=1

if [ "$failed" -eq 0 ]; then
    echo "== run_checks $LEVEL: all tests passed"
    exit 0
fi
echo "== run_checks $LEVEL: failed"
exit 1
