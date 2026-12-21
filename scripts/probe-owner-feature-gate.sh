#!/usr/bin/env bash
set -euo pipefail
bash scripts/build-master.sh
python3 -u tests/probe_owner_hosting.py "$1" "$PWD/target/master/release/phrunner-master" "$3/hosting"
