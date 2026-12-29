#!/bin/sh
# The local platform: setup, start, stop, status and more. Guide: docs/LOCAL_DEVELOPMENT.md
cd "$(dirname "$0")/.." || exit 1
if [ ! -x .venv/bin/python ]; then
  if [ "$(uname -s)" = Linux ]; then
    echo "The Python environment is missing: sh scripts/linux_install.sh packages" >&2
  else
    echo "The Python environment is missing: python3 -m venv .venv && .venv/bin/python -m pip install -e '.[test]'" >&2
  fi
  exit 1
fi
[ ! -x .local/node/bin/node ] || export PATH="$PWD/.local/node/bin:$PATH"  # from scripts/linux_install.sh
exec .venv/bin/python scripts/local_platform.py "$@"
