"""The MCP server, and the one way a tool gets onto it.

Every tool goes through `tool`, so every failure reaches Claude as a readable message. Every tool that
changes a document goes through `change`, so a version of that document is kept first."""
from __future__ import annotations

import contextlib
import functools
import inspect
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mcp.types import ToolAnnotations

try:  # mcp 2.x
    from mcp.server.mcpserver import MCPServer
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer

from ..connectors import registry
from ..connectors.base import AppConnector, Toolbox
from ..core.errors import BridgeError
from ..versions import sync

try:  # MCP Apps: tools that show an interactive screen in the chat (Claude, ChatGPT, ...)
    from mcp.server.apps import Apps
    apps: Apps | None = Apps()
except ImportError:  # older SDK: the same tools still work, as plain data
    apps = None

PACKAGE = Path(__file__).resolve().parents[1]
GUIDES = PACKAGE / "guides"
TIMELINE_UI = "ui://arch-apps/timeline.html"


def _create_server() -> MCPServer:
    """The server, with the core rules every session starts with, and the timeline screen."""
    instructions = (GUIDES / "core.md").read_text(encoding="utf-8")
    if apps is None:
        return MCPServer("arch-apps", instructions=instructions)
    screen = (PACKAGE / "apps" / "timeline.html").read_text(encoding="utf-8")
    apps.add_html_resource(TIMELINE_UI, screen, title="Project timeline")
    return MCPServer("arch-apps", instructions=instructions, extensions=[apps])


mcp = _create_server()


def tool(fn: Callable | None = None, *, read_only: bool = False, title: str | None = None,
         ui: str | None = None, visibility: list[str] | None = None) -> Callable:
    """Register a tool and make sure every failure reaches Claude as a readable message.
    read_only tools only look; Claude's permission settings can let those run freely.
    ui: a ui:// screen the host shows with the result (MCP Apps); visibility: who may call it
    ("model" = the AI, "app" = the screen)."""

    def register(f: Callable) -> Callable:
        hints = ToolAnnotations(
            title=title or f.__name__.replace("_", " ").capitalize(),
            readOnlyHint=read_only,
            destructiveHint=False if read_only else None,
            openWorldHint=False,
        )
        return mcp.tool(annotations=hints, **_meta(ui, visibility))(_readable(f))

    return register(fn) if fn is not None else register


def _readable(f: Callable) -> Callable:
    """The tool as Claude calls it: inside every app's one_call(), with readable errors."""

    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        try:
            with contextlib.ExitStack() as calls:
                for connector in registry.CONNECTORS:
                    calls.enter_context(connector.one_call())
                return f(*args, **kwargs)
        except BridgeError:
            raise
        except Exception as e:
            raise BridgeError(f"{type(e).__name__}: {e}") from e

    wrapper.__doc__ = inspect.cleandoc(f.__doc__ or "")  # the same text on every Python version
    return wrapper


def _meta(ui: str | None, visibility: list[str] | None) -> dict[str, Any]:
    """The MCP Apps part of a registration; nothing for tools without it, or on an older SDK."""
    if apps is None:
        return {}
    meta: dict[str, Any] = {}
    if ui:
        meta["resourceUri"] = ui
    if visibility:
        meta["visibility"] = list(visibility)
    return {"meta": {"ui": meta}} if meta else {}


def change(connector: AppConnector, run: Callable[[], Any]) -> Any:
    """Run a tool's change to the active document. Before Claude's first change to it, a version is
    saved if it's in a project; a problem with that never stops the change. An app that can't be
    worked in now does stop it: before_change() says why."""
    connector.before_change()
    auto = sync.version_before_change(connector.name)
    result = run()
    if auto and isinstance(result, dict):
        return {**result, "auto_version": auto}
    return result


TOOLBOX = Toolbox(tool=tool, change=change)
