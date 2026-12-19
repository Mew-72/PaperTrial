#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

python3.12 -m venv trend/.venv
source trend/.venv/bin/activate
if ! command -v uv >/dev/null; then
    python -m pip install uv
fi
uv pip install -r requirements.txt -r trend/requirements.txt
uv pip check
python -m unittest
cd trend
python -m unittest test_trend test_paper
echo 'PaperTrial tests passed. From the repository root, run bash trend/paper.sh to start QuietBreakout.'
