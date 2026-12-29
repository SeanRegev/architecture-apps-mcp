"""Checks a connector's own tools against the golden list of tools Claude sees.

    tools = registered(connector)          # name -> tool, from a small fresh MCP server
    assert tools == golden("rhino_")       # exactly as tests/snapshots/tool_surface.json has them
    calls = Tools(connector)               # the plain functions: calls["rhino_info"]()
"""
import asyncio
import inspect
import json
from pathlib import Path

from mcp.types import ToolAnnotations

try:  # mcp 2.x
    from mcp.server.mcpserver import MCPServer
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer

from arch_apps_mcp.connectors.base import AppConnector, Toolbox

GOLDEN = Path(__file__).resolve().parents[1] / "snapshots" / "tool_surface.json"
COMPARED = ("name", "title", "description", "inputSchema", "outputSchema", "annotations")


def _toolbox(server: MCPServer, functions: dict, changes: list) -> Toolbox:
    """A toolbox that registers on `server` the way the real one does, and remembers what it was given."""

    def tool(fn=None, *, read_only: bool = False, title: str | None = None):
        def register(f):
            functions[f.__name__] = f
            f.__doc__ = inspect.cleandoc(f.__doc__)  # like the real one
            hints = ToolAnnotations(title=title or f.__name__.replace("_", " ").capitalize(),
                                    readOnlyHint=read_only, destructiveHint=False if read_only else None,
                                    openWorldHint=False)
            server.tool(annotations=hints)(f)
            return f

        return register(fn) if fn is not None else register

    def change(connector: AppConnector, run):
        changes.append(connector.name)
        return {**run(), "auto_version": "v1"}

    return Toolbox(tool, change)


class Tools(dict):
    """name -> plain function of every tool the connector registers. `changes` has one entry for each
    call that went through toolbox.change."""

    def __init__(self, connector: AppConnector):
        super().__init__()
        self.changes: list[str] = []
        self.server = MCPServer("toolcheck")
        connector.register_tools(_toolbox(self.server, self, self.changes))


def registered(connector: AppConnector) -> dict[str, dict]:
    """The connector's tools as an MCP client sees them."""
    listed = asyncio.run(Tools(connector).server.list_tools())
    dumped = [t.model_dump(by_alias=True, mode="json", exclude_none=False) for t in listed]
    return {t["name"]: {k: t.get(k) for k in COMPARED} for t in dumped}


def golden(prefix: str) -> dict[str, dict]:
    """The tools in the golden file whose name starts with `prefix`."""
    tools = json.loads(GOLDEN.read_text(encoding="utf-8"))["tools"]
    return {t["name"]: {k: t[k] for k in COMPARED} for t in tools if t["name"].startswith(prefix)}
