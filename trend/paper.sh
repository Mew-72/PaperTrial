#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
source .venv/bin/activate
exec freqtrade trade --userdir . -c config.json --strategy SmallChannel --db-url sqlite:///small.sqlite
