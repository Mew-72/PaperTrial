#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
source .venv/bin/activate
exec flock --no-fork --nonblock --conflict-exit-code 75 .paper.lock python paper.py "$@"
