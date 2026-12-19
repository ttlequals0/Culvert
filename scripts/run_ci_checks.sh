#!/usr/bin/env bash
# The one list of CI checks: .github/workflows/main.yml runs this script.
set -euo pipefail
cd "$(dirname "$0")/.."

uv sync --quiet
echo "== ruff"
uv run ruff check backend tests scripts
echo "== black"
uv run black --check backend tests scripts
echo "== mypy"
uv run mypy
echo "== pytest"
uv run pytest
