"""AutoCAD's own MCP tools: thin wrappers over the connector."""
from __future__ import annotations

from typing import TYPE_CHECKING

from ...core import activity
from ..base import Toolbox
from ..images import Image, png

if TYPE_CHECKING:
    from .connector import AutocadConnector


def register(connector: AutocadConnector, toolbox: Toolbox) -> None:
    """Offer the autocad_* tools to Claude."""

    @toolbox.tool(read_only=True)
    def autocad_info() -> dict:
        """Active AutoCAD drawing: name, path, units, layouts, layer and entity counts.
        On a Mac Claude connects by itself when needed."""
        return connector.info()

    @toolbox.tool(read_only=True)
    def autocad_layers() -> list[dict]:
        """List every layer in the active AutoCAD drawing with colour (ACI), on/frozen/locked, linetype."""
        return connector.layers()

    @toolbox.tool(read_only=True)
    def autocad_entities(layer: str = "", limit: int = 20000) -> dict:
        """Count model-space entities by type and by layer (optionally one layer only)."""
        return connector.entities(layer, limit)

    @toolbox.tool
    def autocad_run_commands(commands: list[str], allow_delete: bool = False) -> dict:
        """Type command lines into AutoCAD exactly as a .scr script would, one string per line.
        A space or line end acts as Enter. Prefix commands with _ and . (e.g. "_.-LAYER _M A-WALL-EXT _C 7  ").
        Windows only. Prefer autocad_run_lisp when you need a value back."""
        body = "\n".join(commands)
        connector.check_script(body, allow_delete)
        activity.log(connector.name, "run_commands", body)
        return toolbox.change(connector, lambda: connector.run_commands(commands))

    @toolbox.tool
    def autocad_run_lisp(code: str, allow_delete: bool = False, timeout_seconds: int = 60) -> dict:
        """Run AutoLISP in the active drawing and return the value of the last form, plus a
        `changes` summary (entity and layer counts). Windows: Visual LISP (vla-*, vlax-) is available.
        Mac: connects by itself when needed; plain AutoLISP only, no
        vla-/vlax-/vlr- functions. The user watches each change appear."""
        connector.check_script(code, allow_delete)
        activity.log(connector.name, "run_lisp", code)
        return toolbox.change(connector, lambda: connector.run_lisp(code, timeout_seconds))

    @toolbox.tool(read_only=True)
    def autocad_capture_view(zoom_extents: bool = False) -> Image:
        """Take a picture of AutoCAD's drawing area so you can look at the drawing.
        zoom_extents=true shows the whole drawing for the picture, then puts the user's view back.
        Mac: a screen picture (macOS asks once to allow Screen Recording)."""
        return png(connector.capture(zoom_extents))

    @toolbox.tool(read_only=True, title="Check the AutoCAD connection")
    def autocad_check_connection() -> dict:
        """Why Claude can or can't work in AutoCAD right now, in plain words, and the one line to say
        to the user (tell_user; null when all is well). Use it whenever an AutoCAD tool fails or the
        user says the connection doesn't work, instead of guessing. On a Mac it also repairs Claude's
        part in AutoCAD when it is missing, outdated or points at the wrong folder, and shows why live
        mode last stopped."""
        return connector.check_connection()

    @toolbox.tool(title="End AutoCAD live mode")
    def autocad_end_live() -> dict:
        """Mac: hand AutoCAD back to the user (ends live mode; the blue glow fades). Call it as the last
        AutoCAD step of every reply that used AutoCAD, and at once when the user says stop. Then tell
        them in a few words that AutoCAD is theirs again. Nothing in the drawing changes. On Windows it
        does nothing."""
        activity.log(connector.name, "end_live")
        return connector.hand_back()

    @toolbox.tool
    def autocad_open(path: str) -> dict:
        """Open a DWG or DXF file in AutoCAD."""
        return connector.open_file(path)
