#!/bin/sh
# The whole check: format, lint, types, tests. Run after every milestone.
#   scripts/check.sh           everything (the real-bd contract tests included)
#   scripts/check.sh --fast    skip the tests that run the real bd
set -e
cd "$(dirname "$0")/.."
uv run ruff format --check src tests
uv run ruff check src tests
uv run mypy
if [ "$1" = "--fast" ]; then
    uv run pytest -n 6 -m "not realbd"
else
    uv run pytest -n 6
fi
