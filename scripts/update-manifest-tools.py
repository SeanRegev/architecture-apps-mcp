"""Refresh the tool list and version in extension/manifest.json from the server code."""
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))
os.environ["ARCH_APPS_NO_AUTO_INSTALL"] = "1"
from arch_apps_mcp import __version__  # noqa: E402
from arch_apps_mcp.server import mcp  # noqa: E402

path = ROOT / "extension" / "manifest.json"
m = json.loads(path.read_text(encoding="utf-8"))
tools = asyncio.run(mcp.list_tools())
m["tools"] = [{"name": t.name, "description": (t.description or "").strip().split("\n")[0]} for t in tools]
m["version"] = __version__
path.write_text(json.dumps(m, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(f"{len(tools)} tools, version {__version__}")
