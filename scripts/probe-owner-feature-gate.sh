#!/usr/bin/env bash
set -euo pipefail
"$2" adapters/runtime/tests/smoke.php
python3 -u tests/probe_owner_generic.py "$1" "$3/generic"
