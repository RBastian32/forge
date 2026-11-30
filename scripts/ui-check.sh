#!/bin/sh
# Click every button of the app's page in headless Chrome, against a made-up
# project. See scripts/ui_check.py. Needs Chrome, so it is not in check.sh.
set -eu
cd "$(dirname "$0")/.."
exec uv run python scripts/ui_check.py "$@"
