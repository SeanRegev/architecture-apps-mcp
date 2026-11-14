#!/bin/bash
# Builds dist/architecture-apps.mcpb, the one-click Claude extension.
# Needs Node (for the mcpb packing tool). Run from anywhere.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

cp "$ROOT"/extension/manifest.json "$ROOT"/extension/run_server.py "$ROOT"/extension/icon.png "$ROOT"/extension/.mcpbignore "$ROOT"/extension/.python-version "$STAGE"/
cp "$ROOT"/server/pyproject.toml "$STAGE"/
cp -R "$ROOT"/server/src "$STAGE"/src
find "$STAGE" -name "__pycache__" -type d -prune -exec rm -rf {} +

# Make sure the dependencies resolve for every platform and Python the extension accepts,
# exactly as Claude's installer will do (this is what failed in 0.7.0).
if command -v uv >/dev/null 2>&1; then
  (cd "$STAGE" && uv lock -q) || { echo "Dependencies don't resolve for all platforms"; exit 1; }
  rm -f "$STAGE/uv.lock"
fi

mkdir -p "$ROOT/dist"
python3 "$ROOT/scripts/update-manifest-tools.py" 2>/dev/null && cp "$ROOT"/extension/manifest.json "$STAGE"/ || true
npx -y @anthropic-ai/mcpb validate "$STAGE/manifest.json"
npx -y @anthropic-ai/mcpb pack "$STAGE" "$ROOT/dist/architecture-apps.mcpb"
echo "Built $ROOT/dist/architecture-apps.mcpb"
