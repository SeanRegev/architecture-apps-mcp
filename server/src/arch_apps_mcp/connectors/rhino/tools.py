"""Rhino's own MCP tools: thin wrappers over the connector."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ...core import activity
from ...core.errors import BridgeError
from ..base import Toolbox
from ..images import Image, png

if TYPE_CHECKING:
    from .connector import RhinoConnector


def register(connector: RhinoConnector, toolbox: Toolbox) -> None:
    """Offer the rhino_* tools to Claude.

    Claude gets the docstrings exactly as written, spaces included, so their second and later lines
    are indented by four spaces like those of every other tool."""

    @toolbox.tool(read_only=True)
    def rhino_info() -> dict:
        """Active Rhino document: name, path, units, object and layer counts, Rhino version."""
        return connector.call("info", timeout=20)

    @toolbox.tool(read_only=True)
    def rhino_layers() -> list[dict]:
        """List Rhino layers with full path, colour, visible/locked and object count."""
        return connector.call("layers", timeout=30)["layers"]

    @toolbox.tool
    def rhino_run_python(code: str, allow_delete: bool = False, timeout_seconds: int = 120) -> dict:
        """Run Python inside Rhino. Available names: Rhino, rs (rhinoscriptsyntax), sc (scriptcontext),
    doc, System, show. Assign the answer to a variable named `result`; print output is returned too.
    Call show() after each part you build so the user watches the model grow live
    (show(0.4) also pauses briefly). Write Python 2.7-compatible code (no f-strings).
    The whole run is one Undo step."""
        connector.check_script(code, allow_delete)
        activity.log(connector.name, "run_python", code)
        return toolbox.change(connector, lambda: connector.call("python", timeout=timeout_seconds, code=code))

    @toolbox.tool
    def rhino_run_command(command: str, allow_delete: bool = False) -> dict:
        """Run a Rhino command line (macro), e.g. "_-Layer _New Walls _Enter". Returns the command history text."""
        connector.check_script(command, allow_delete)
        activity.log(connector.name, "run_command", command)
        return toolbox.change(connector, lambda: connector.call("command", command=command))

    @toolbox.tool(read_only=True)
    def rhino_capture_view(width: int = 1400, height: int = 900, zoom_extents: bool = False) -> Image:
        """Take a picture of Rhino's active viewport so you can look at the model.
    zoom_extents=true fits the whole model in the view first (this changes the user's view)."""
        data = connector.call("capture", timeout=60, width=width, height=height, zoom_extents=zoom_extents)
        return png(Path(data["path"]).read_bytes())

    @toolbox.tool
    def rhino_open(path: str) -> dict:
        """Open a file in Rhino (3dm) or import it into the current document (dwg, dxf, and others)."""
        if not Path(path).expanduser().is_file():
            raise BridgeError(f"File not found: {path}")
        activity.log(connector.name, "open", path)
        return connector.open_file(path)
