#!/bin/bash
# Builds dist/architecture-apps.mcpb, the one-click Claude extension.
# Needs Node (for the mcpb packing tool). Run from anywhere.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

cp "$ROOT"/extension/manifest.json "$ROOT"/extension/run_server.py "$ROOT"/extension/icon.png "$ROOT"/extension/.mcpbignore "$STAGE"/
cp "$ROOT"/server/pyproject.toml "$STAGE"/
cp -R "$ROOT"/server/src "$STAGE"/src
find "$STAGE" -name "__pycache__" -type d -prune -exec rm -rf {} +

mkdir -p "$ROOT/dist"
python3 "$ROOT/scripts/update-manifest-tools.py" 2>/dev/null && cp "$ROOT"/extension/manifest.json "$STAGE"/ || true
npx -y @anthropic-ai/mcpb validate "$STAGE/manifest.json"
npx -y @anthropic-ai/mcpb pack "$STAGE" "$ROOT/dist/architecture-apps.mcpb"
echo "Built $ROOT/dist/architecture-apps.mcpb"
