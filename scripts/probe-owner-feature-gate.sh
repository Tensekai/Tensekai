#!/usr/bin/env bash
set -euo pipefail
python3 experiments/isekai-memory/plain-php-db.py pgsql "$3"
python3 -u tests/probe_scheduler.py "$1" "$3/scheduler"
