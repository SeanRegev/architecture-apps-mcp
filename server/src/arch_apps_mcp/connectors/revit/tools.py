"""Revit's own MCP tools: thin wrappers over the connector."""
from __future__ import annotations

from typing import TYPE_CHECKING

from ...core import activity
from ..base import Toolbox
from ..images import Image, png

if TYPE_CHECKING:
    from .connector import RevitConnector


def register(connector: RevitConnector, toolbox: Toolbox) -> None:
    """Offer the revit_* tools to Claude."""

    @toolbox.tool(read_only=True)
    def revit_info() -> dict:
        """Active Revit project: title, path, Revit version, levels, and element counts for common categories."""
        return connector.call("info")

    @toolbox.tool(read_only=True)
    def revit_query(category: str, parameters: list[str] | None = None, limit: int = 500) -> dict:
        """List elements of one category (e.g. "Doors", "Walls", "Rooms", "Sheets", "Windows", "Views")
        with id, name, type, level, and any extra parameter names you ask for."""
        return connector.call("query", {"category": category, "parameters": parameters or [], "limit": limit})

    @toolbox.tool
    def revit_set_parameters(changes: list[dict], dry_run: bool = True) -> dict:
        """Set parameter values in one undoable transaction.
        changes: [{"id": 12345, "parameter": "Fire Rating", "value": "60"}, ...].
        dry_run=true (default) only returns the preview (old -> new). Show the user the first 10
        and the count, get a yes, then call again with dry_run=false."""

        def run() -> dict:
            return connector.call("set_parameters", {"changes": changes, "dry_run": dry_run})

        if dry_run:
            return run()
        connector.check_script("", False)  # look-only mode refuses the change
        activity.log(connector.name, "set_parameters", repr(changes))
        return toolbox.change(connector, run)

    @toolbox.tool
    def revit_run_python(
        code: str, transaction_name: str = "", allow_delete: bool = False, timeout_seconds: int = 180
    ) -> dict:
        """Run Python 3 (IronPython 3.4) inside Revit. Available names: doc, uidoc, uiapp,
        DB (Autodesk.Revit.DB), UI, System. Assign the answer to `result`. Give transaction_name to
        wrap the code in one transaction (rolled back on error); leave it empty for read-only code."""
        connector.check_script(code, allow_delete)
        activity.log(connector.name, f"run_python [{transaction_name or 'read'}]", code)

        def run() -> dict:
            payload = {"code": code, "transaction": transaction_name}
            return connector.call("run", payload, timeout=timeout_seconds)

        # without a transaction the code only reads, so no version is kept for it
        return toolbox.change(connector, run) if transaction_name else run()

    @toolbox.tool(read_only=True)
    def revit_capture_view(view_name: str = "", size: int = 1600) -> Image:
        """Take a picture of a Revit view or sheet so you can look at it. Empty view_name = the view
        the user has open. Works for plans, sections, elevations, 3D views and sheets (not schedules).
        Sheets can be named by number (e.g. "A101")."""
        return png(connector.view_picture(view_name, size))
