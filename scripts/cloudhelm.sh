#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

UV="$(command -v uv || echo "$HOME/.local/bin/uv")"
exec "$UV" run --locked --offline --no-sync python -B -m scripts.cloudhelm_stack "$@"
