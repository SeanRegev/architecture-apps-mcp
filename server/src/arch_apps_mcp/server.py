"""arch-apps MCP server: one connection from Claude to six architecture apps."""
from __future__ import annotations

import functools
from pathlib import Path
from typing import Literal

try:  # mcp 2.x
    from mcp.server.mcpserver import Image
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP, Image

from . import adobe, autocad, installer, revit, rhino
from . import util
from .util import BridgeError, guard, log

AdobeApp = Literal["illustrator", "indesign", "photoshop"]

mcp = FastMCP(
    "arch-apps",
    instructions=(
        "Connects to the architecture apps open on the user's computer: AutoCAD, Rhino, Revit, "
        "Illustrator, InDesign and Photoshop. Call apps_status first. Read before you change. "
        "Before any change say in one line what will change; before a batch change show a preview; "
        "never delete without an explicit yes from the user (then pass allow_delete=true). "
        "Suggest backup_file before the first change to a file."
    ),
)


def tool(fn):
    """Register a tool and make sure every failure reaches Claude as a readable message."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except BridgeError:
            raise
        except Exception as e:
            raise BridgeError(f"{type(e).__name__}: {e}") from e

    return mcp.tool()(wrapper)


# ---------------------------------------------------------------- general
@tool
def apps_status() -> dict:
    """Check which of the six apps are open and reachable right now. Call this first."""
    status = {"autocad": autocad.running(), "rhino": rhino.running(), "revit": revit.running()}
    status.update(adobe.running())
    status["addons"] = installer.LAST
    status["read_only_mode"] = util.read_only()
    status["activity_log"] = str(util.home("logs") / "activity.log")
    return status


@tool
def install_addons() -> list[dict]:
    """Install or repair the Rhino plugin and Revit add-in that let those apps connect by
    themselves. This already runs automatically when the connection starts; call it after
    the user installed Rhino or Revit, or when apps_status shows an add-on problem."""
    return installer.install_all()


@tool
def backup_file(path: str) -> dict:
    """Copy a saved file next to itself with a timestamp (name_backup-YYYYMMDD-HHMMSS.ext).
    Use before the first change to a user's DWG, 3DM, RVT, AI, INDD or PSD."""
    return util.backup_file(path)


# ---------------------------------------------------------------- AutoCAD
@tool
def autocad_info() -> dict:
    """Active AutoCAD drawing: name, path, units, layouts, layer and entity counts. Windows only."""
    return autocad.info()


@tool
def autocad_layers() -> list[dict]:
    """List every layer in the active AutoCAD drawing with colour (ACI), on/frozen/locked, linetype."""
    return autocad.layers()


@tool
def autocad_entities(layer: str = "", limit: int = 20000) -> dict:
    """Count model-space entities by type and by layer (optionally one layer only)."""
    return autocad.entities(layer, limit)


@tool
def autocad_run_commands(commands: list[str], allow_delete: bool = False) -> dict:
    """Type command lines into AutoCAD exactly as a .scr script would, one string per line.
    A space or line end acts as Enter. Prefix commands with _ and . (e.g. "_.-LAYER _M A-WALL-EXT _C 7  ").
    Windows only. Prefer autocad_run_lisp when you need a value back."""
    body = "\n".join(commands)
    guard("autocad", body, allow_delete)
    log("autocad", "run_commands", body)
    return autocad.run_commands(commands)


@tool
def autocad_run_lisp(code: str, allow_delete: bool = False, timeout_seconds: int = 60) -> dict:
    """Run AutoLISP in the active drawing and return the value of the last form.
    Visual LISP (vla-*, vlax-*) is available. On Mac this saves a file and returns a
    manual_step for the user plus a job id for autocad_read_result."""
    guard("autocad", code, allow_delete)
    log("autocad", "run_lisp", code)
    return autocad.run_lisp(code, timeout_seconds)


@tool
def autocad_read_result(job: str) -> dict:
    """Read the result of an AutoLISP job after the user ran it by hand (Mac)."""
    return autocad.read_result(job)


@tool
def autocad_capture_view(zoom_extents: bool = False) -> Image:
    """Take a picture of AutoCAD's drawing area so you can look at the drawing (Windows).
    zoom_extents=true shows the whole drawing for the picture, then puts the user's view back."""
    return Image(data=autocad.capture(zoom_extents), format="png")


@tool
def autocad_open(path: str) -> dict:
    """Open a DWG or DXF file in AutoCAD."""
    return autocad.open_file(path)


# ---------------------------------------------------------------- Rhino
@tool
def rhino_info() -> dict:
    """Active Rhino document: name, path, units, object and layer counts, Rhino version."""
    return rhino.call("info", timeout=20)


@tool
def rhino_layers() -> list[dict]:
    """List Rhino layers with full path, colour, visible/locked and object count."""
    return rhino.call("layers", timeout=30)["layers"]


@tool
def rhino_run_python(code: str, allow_delete: bool = False, timeout_seconds: int = 120) -> dict:
    """Run Python inside Rhino. Available names: Rhino, rs (rhinoscriptsyntax), sc (scriptcontext),
    doc, System, show. Assign the answer to a variable named `result`; print output is returned too.
    Call show() after each part you build so the user watches the model grow live
    (show(0.4) also pauses briefly). Write Python 2.7-compatible code (no f-strings).
    The whole run is one Undo step."""
    guard("rhino", code, allow_delete)
    log("rhino", "run_python", code)
    return rhino.call("python", timeout=timeout_seconds, code=code)


@tool
def rhino_run_command(command: str, allow_delete: bool = False) -> dict:
    """Run a Rhino command line (macro), e.g. "_-Layer _New Walls _Enter". Returns the command history text."""
    guard("rhino", command, allow_delete)
    log("rhino", "run_command", command)
    return rhino.call("command", command=command)


@tool
def rhino_capture_view(width: int = 1400, height: int = 900, zoom_extents: bool = False) -> Image:
    """Take a picture of Rhino's active viewport so you can look at the model.
    zoom_extents=true fits the whole model in the view first (this changes the user's view)."""
    data = rhino.call("capture", timeout=60, width=width, height=height, zoom_extents=zoom_extents)
    return Image(data=Path(data["path"]).read_bytes(), format="png")


@tool
def rhino_open(path: str) -> dict:
    """Open a file in Rhino (3dm) or import it into the current document (dwg, dxf, and others)."""
    if not Path(path).expanduser().is_file():
        raise BridgeError(f"File not found: {path}")
    log("rhino", "open", path)
    return rhino.call("open", path=str(Path(path).expanduser()))


# ---------------------------------------------------------------- Revit
@tool
def revit_info() -> dict:
    """Active Revit project: title, path, Revit version, levels, and element counts for common categories."""
    return revit.call("info")


@tool
def revit_query(category: str, parameters: list[str] | None = None, limit: int = 500) -> dict:
    """List elements of one category (e.g. "Doors", "Walls", "Rooms", "Sheets", "Windows", "Views")
    with id, name, type, level, and any extra parameter names you ask for."""
    return revit.call("query", {"category": category, "parameters": parameters or [], "limit": limit})


@tool
def revit_set_parameters(changes: list[dict], dry_run: bool = True) -> dict:
    """Set parameter values in one undoable transaction.
    changes: [{"id": 12345, "parameter": "Fire Rating", "value": "60"}, ...].
    dry_run=true (default) only returns the preview (old -> new). Show the user the first 10
    and the count, get a yes, then call again with dry_run=false."""
    if not dry_run:
        guard("revit", "", False)
        log("revit", "set_parameters", repr(changes))
    return revit.call("set_parameters", {"changes": changes, "dry_run": dry_run})


@tool
def revit_run_python(
    code: str, transaction_name: str = "", allow_delete: bool = False, timeout_seconds: int = 180
) -> dict:
    """Run Python 3 (IronPython 3.4) inside Revit. Available names: doc, uidoc, uiapp,
    DB (Autodesk.Revit.DB), UI, System. Assign the answer to `result`. Give transaction_name to
    wrap the code in one transaction (rolled back on error); leave it empty for read-only code."""
    guard("revit", code, allow_delete, writes=bool(transaction_name))
    log("revit", f"run_python [{transaction_name or 'read'}]", code)
    return revit.call(
        "run", {"code": code, "transaction": transaction_name}, timeout=timeout_seconds
    )


@tool
def revit_capture_view(view_name: str = "", size: int = 1600) -> Image:
    """Take a picture of a Revit view or sheet so you can look at it. Empty view_name = the view
    the user has open. Works for plans, sections, elevations, 3D views and sheets (not schedules).
    Sheets can be named by number (e.g. "A101")."""
    data = revit.call("capture", {"view": view_name, "size": size}, timeout=180)
    return Image(data=util.take_image(data["path"]), format="png")


# ---------------------------------------------------------------- Adobe
@tool
def adobe_info(app: AdobeApp) -> dict:
    """Active document in Illustrator, InDesign or Photoshop: name, path, size, layers, artboards/pages."""
    return adobe.info(app)


@tool
def adobe_run_script(
    app: AdobeApp, code: str, allow_delete: bool = False, timeout_seconds: int = 120
) -> dict:
    """Run ExtendScript (ES3 JavaScript) in Illustrator, InDesign or Photoshop.
    The code is the body of a function: use `return value;` to send a result back
    (plain objects, arrays, strings and numbers). No alert()/confirm() dialogs: they block the app."""
    guard("adobe", code, allow_delete)
    log(app, "run_script", code)
    return {"result": adobe.run_jsx(app, code, timeout_seconds)}


@tool
def adobe_capture(app: AdobeApp, page_or_artboard: str = "", max_size: int = 1600) -> Image:
    """Take a picture of the open document so you can look at it: the whole image in Photoshop,
    an artboard in Illustrator (name or number; default the active one), a page in InDesign
    (page name; default the page on screen). Nothing in the document changes."""
    data, _ = adobe.capture(app, page_or_artboard, max_size)
    return Image(data=data, format="png")


@tool
def adobe_open(app: AdobeApp, path: str) -> dict:
    """Open a file (SVG, PDF, AI, PSD, PNG, INDD, IDML ...) in Illustrator, InDesign or Photoshop."""
    log(app, "open", path)
    return {"opened": adobe.open_file(app, path)}


def main() -> None:
    installer.install_in_background()
    mcp.run()


if __name__ == "__main__":
    main()
