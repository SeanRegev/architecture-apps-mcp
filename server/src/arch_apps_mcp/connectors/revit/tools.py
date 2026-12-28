"""Revit's MCP tools: thin wrappers over the connector."""
from __future__ import annotations

import functools
import inspect
from collections.abc import Callable
from typing import TYPE_CHECKING

try:  # mcp 2.x
    from mcp.server.mcpserver import Image
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import Image

from ...core.activity import log
from ..base import Toolbox

if TYPE_CHECKING:
    from .connector import RevitConnector


# shared with rhino: the lead merges this
def _png(data: bytes) -> Image:
    """A PNG as the picture Claude can look at."""
    return Image(data=data, format="png")


def _bind(fn: Callable, *bound: object) -> Callable:
    """`fn` with its first arguments filled in and gone from its signature. The tools stay module
    functions because Claude sees their docstrings exactly as written, indentation included."""

    @functools.wraps(fn)
    def tool(*args, **kwargs):
        return fn(*bound, *args, **kwargs)

    # Only what Claude fills in is evaluated: the bound arguments' types exist for type checkers only.
    signature = inspect.signature(fn)
    shown = list(signature.parameters.values())[len(bound):]
    tool.__signature__ = signature.replace(
        parameters=[p.replace(annotation=eval(p.annotation, fn.__globals__)) for p in shown],
        return_annotation=eval(signature.return_annotation, fn.__globals__),
    )
    return tool


def revit_info(connector: RevitConnector) -> dict:
    """Active Revit project: title, path, Revit version, levels, and element counts for common categories."""
    return connector.call("info")


def revit_query(
    connector: RevitConnector, category: str, parameters: list[str] | None = None, limit: int = 500
) -> dict:
    """List elements of one category (e.g. "Doors", "Walls", "Rooms", "Sheets", "Windows", "Views")
    with id, name, type, level, and any extra parameter names you ask for."""
    return connector.call("query", {"category": category, "parameters": parameters or [], "limit": limit})


def revit_set_parameters(
    connector: RevitConnector, toolbox: Toolbox, changes: list[dict], dry_run: bool = True
) -> dict:
    """Set parameter values in one undoable transaction.
    changes: [{"id": 12345, "parameter": "Fire Rating", "value": "60"}, ...].
    dry_run=true (default) only returns the preview (old -> new). Show the user the first 10
    and the count, get a yes, then call again with dry_run=false."""

    def run() -> dict:
        return connector.call("set_parameters", {"changes": changes, "dry_run": dry_run})

    if dry_run:
        return run()
    connector.check_script("", False)  # look-only mode refuses the change
    log("revit", "set_parameters", repr(changes))
    return toolbox.change(connector, run)


def revit_run_python(
    connector: RevitConnector,
    toolbox: Toolbox,
    code: str,
    transaction_name: str = "",
    allow_delete: bool = False,
    timeout_seconds: int = 180,
) -> dict:
    """Run Python 3 (IronPython 3.4) inside Revit. Available names: doc, uidoc, uiapp,
    DB (Autodesk.Revit.DB), UI, System. Assign the answer to `result`. Give transaction_name to
    wrap the code in one transaction (rolled back on error); leave it empty for read-only code."""
    connector.check_script(code, allow_delete)
    log("revit", f"run_python [{transaction_name or 'read'}]", code)

    def run() -> dict:
        payload = {"code": code, "transaction": transaction_name}
        return connector.call("run", payload, timeout=timeout_seconds)

    # without a transaction the code only reads, so no version is kept for it
    return toolbox.change(connector, run) if transaction_name else run()


def revit_capture_view(connector: RevitConnector, view_name: str = "", size: int = 1600) -> Image:
    """Take a picture of a Revit view or sheet so you can look at it. Empty view_name = the view
    the user has open. Works for plans, sections, elevations, 3D views and sheets (not schedules).
    Sheets can be named by number (e.g. "A101")."""
    return _png(connector.view_picture(view_name, size))


def register(connector: RevitConnector, toolbox: Toolbox) -> None:
    """Offer the revit_* tools to Claude."""
    toolbox.tool(read_only=True)(_bind(revit_info, connector))
    toolbox.tool(read_only=True)(_bind(revit_query, connector))
    toolbox.tool(_bind(revit_set_parameters, connector, toolbox))
    toolbox.tool(_bind(revit_run_python, connector, toolbox))
    toolbox.tool(read_only=True)(_bind(revit_capture_view, connector))
