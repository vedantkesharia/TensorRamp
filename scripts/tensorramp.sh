#!/bin/sh
# The local platform: setup, start, stop, status and more. Guide: docs/LOCAL_DEVELOPMENT.md
cd "$(dirname "$0")/.." || exit 1
[ -x .venv/bin/python ] || { echo "The Python environment is missing: python3 -m venv .venv && .venv/bin/python -m pip install -e '.[test]'" >&2; exit 1; }
exec .venv/bin/python scripts/local_platform.py "$@"
