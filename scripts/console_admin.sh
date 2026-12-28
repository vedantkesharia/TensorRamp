#!/bin/sh
# Accounts and execution targets of the console. Reads the database address from .env and never prints it.
#   sh scripts/console_admin.sh create-administrator --username NAME
#   sh scripts/console_admin.sh reset-password --username NAME
#   sh scripts/console_admin.sh list
#   sh scripts/console_admin.sh approve-target --group-id ID --name NAME
cd "$(dirname "$0")/.." || exit 1
set -a; . ./.env; set +a
PYTHONPATH=backend:ml PYTHONDONTWRITEBYTECODE=1 exec .venv/bin/python -m tensorramp.console_admin "$@"
