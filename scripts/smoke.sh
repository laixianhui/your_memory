#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

home="${STEELHEAD_HOME:-$(mktemp -d)}"
echo "STEELHEAD_HOME=$home"

uv run steelhead --home "$home" init
uv run steelhead --home "$home" doctor --json
uv run steelhead --home "$home" migrate
