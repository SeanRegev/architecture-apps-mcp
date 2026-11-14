#!/bin/bash
# Builds dist/architecture-apps.plugin: the skills (how Claude works in each app).
# The connection itself comes from the extension (architecture-apps.mcpb), so the
# plugin file leaves out .mcp.json; otherwise Claude would start the connection twice.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
mkdir -p "$ROOT/dist"
rm -f "$ROOT/dist/architecture-apps.plugin"
cd "$ROOT"
zip -qr dist/architecture-apps.plugin .claude-plugin skills README.md
echo "Built $ROOT/dist/architecture-apps.plugin"
