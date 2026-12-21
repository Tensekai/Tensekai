#!/usr/bin/env bash
set -euo pipefail
bash scripts/build-master.sh
sudo timeout 480s python3 -u tests/probe_owner_hot_deploy.py "$1" "$PWD/target/master/release/phrunner-master" | tee "$3/hot-deploy.log"
