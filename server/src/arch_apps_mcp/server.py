"""arch-apps MCP server: one connection from Claude to six architecture apps."""
from __future__ import annotations

import functools
import json
import time
from pathlib import Path
from typing import Literal

from mcp.types import ToolAnnotations

try:  # mcp 2.x
    from mcp.server.mcpserver import Image
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP, Image

from . import adobe, autocad, compare, installer, journal, launcher, office, revit, rhino, versions
from . import util
from .util import BridgeError, guard, log

AdobeApp = Literal["illustrator", "indesign", "photoshop"]

GUIDES = Path(__file__).resolve().parent / "guides"
GuideTopic = Literal["autocad", "rhino", "revit", "adobe", "setup"]
AppName = Literal["autocad", "rhino", "revit", "illustrator", "indesign", "photoshop"]
Scope = Literal["office", "project"]

mcp = FastMCP("arch-apps", instructions=(GUIDES / "core.md").read_text(encoding="utf-8"))


def tool(fn=None, *, read_only: bool = False, title: str | None = None):
    """Register a tool and make sure every failure reaches Claude as a readable message.
    read_only tools only look; Claude's permission settings can let those run freely."""

    def register(f):
        @functools.wraps(f)
        def wrapper(*args, **kwargs):
            try:
                return f(*args, **kwargs)
            except BridgeError:
                raise
            except Exception as e:
                raise BridgeError(f"{type(e).__name__}: {e}") from e

        hints = ToolAnnotations(
            title=title or f.__name__.replace("_", " ").capitalize(),
            readOnlyHint=read_only,
            destructiveHint=False if read_only else None,
            openWorldHint=False,
        )
        return mcp.tool(annotations=hints)(wrapper)

    return register(fn) if fn is not None else register


def _change(app: str, tool_name: str, what: str, run, undo: str = "manual", undo_hint: str = "",
            label: str = ""):
    """Run one change inside the safety net: backup (version 0) first; after it, a history
    entry and a new version of the file."""
    pre = journal.before_change(app)
    if undo == "autocad-mark" and not autocad.set_undo_mark():
        undo = "manual"
    out = run()
    entry = journal.record(pre, tool_name, what, undo, undo_hint, label)
    version = versions.safe_snapshot(app, pre.get("document"), label or entry["what"], entry["id"])
    note = journal.safety_note(pre, entry, version)
    if isinstance(out, dict):
        return {**out, "safety": note}
    return {"result": out, "safety": note}


# ---------------------------------------------------------------- general
@tool(read_only=True)
def apps_status() -> dict:
    """Check which of the six apps are open and reachable right now. Call this first."""
    status = {"autocad": autocad.running(), "rhino": rhino.running(), "revit": revit.running()}
    status.update(adobe.running())
    if not autocad.IS_WIN and any("wasn't found" in r.get("status", "") for r in installer.LAST):
        installer.LAST[:] = [r for r in installer.LAST if r.get("app") != "autocad"] + installer.install_autocad_mac()
    status["addons"] = installer.LAST
    status["read_only_mode"] = util.read_only()
    status["activity_log"] = str(util.home("logs") / "activity.log")
    status["change_history"] = str(journal.journal_file())
    status["automatic_backups"] = journal.auto_backup_enabled()
    return status


@tool(read_only=True)
def app_guide(topic: GuideTopic) -> str:
    """How to work in one app: tested script patterns, units, Hebrew text, traps. Read it before the
    first script for that app in a conversation. topic: autocad, rhino, revit, adobe (Illustrator,
    InDesign, Photoshop), or setup (connecting and fixing connections)."""
    return (GUIDES / f"{topic}.md").read_text(encoding="utf-8")


def _connected(app: str) -> bool:
    if app == "autocad":
        return bool(autocad.running().get("connected"))
    if app == "rhino":
        return bool(rhino.running().get("connected"))
    if app == "revit":
        return bool(revit.running().get("connected"))
    return adobe.is_running(app)


@tool(title="Open an app")
def open_app(app: AppName, file: str = "", version: str = "", user_confirmed: bool = False) -> dict:
    """Open one of the apps on this computer, optionally with a file, and wait until Claude is
    connected to it. If the app is already open and a file is given, the file opens in it.
    version picks a specific copy (e.g. "2025" for Revit, "8" for Rhino); default the newest.
    Use this instead of asking the user to open the app. Never closes anything."""
    if util.ask_before_opening() and not user_confirmed:
        raise BridgeError(
            "The user asked to be asked before Claude opens apps. Ask them in one short line "
            f"(e.g. \"Open {launcher.LABELS[app]}?\") and call again with user_confirmed=true after a yes."
        )
    if file and not Path(file).expanduser().is_file():
        raise BridgeError(f"File not found: {file}")
    if _connected(app):
        if not file:
            return {"app": app, "status": "already open and connected"}
        if app == "autocad":
            autocad.open_file(file)
        elif app == "rhino":
            rhino.call("open", path=str(Path(file).expanduser()))
        elif app == "revit":
            revit.call("open", {"path": str(Path(file).expanduser())}, timeout=600)
        else:
            adobe.open_file(app, file)
        log(app, "open_app (file in open app)", file)
        return {"app": app, "status": "opened the file in the app that was already open", "file": file}
    target = launcher.launch(app, file, version)
    log(app, "open_app (started)", f"{target} {file}")
    out = {"app": app, "started": target, "file": file or None}
    if app == "autocad" and not autocad.IS_WIN:
        # AutoCAD creates its settings folder on first start: finish the setup now, no restart of Claude.
        setup = []
        for _ in range(20):
            setup = installer.install_autocad_mac()
            if setup and all("wasn't found" not in r["status"] for r in setup):
                break
            time.sleep(3)
        out["setup"] = setup
        out["status"] = ("started. When the drawing is open, ask the user to type CLAUDE in AutoCAD's "
                         "command line and press Enter; then Claude can work live. If AutoCAD says CLAUDE "
                         "is unknown, ask them to open a new or other drawing (File > New) and try again.")
        return out
    ok = launcher.wait_until(lambda: _connected(app), launcher.WAIT[app])
    if ok:
        out["status"] = "open and connected"
    else:
        out["status"] = ("still starting; check again with apps_status in a moment. If it opens but "
                         "doesn't connect, see app_guide('setup').")
    return out


@tool
def install_addons() -> list[dict]:
    """Install or repair the Rhino plugin and Revit add-in that let those apps connect by
    themselves. This already runs automatically when the connection starts; call it after
    the user installed Rhino or Revit, or when apps_status shows an add-on problem."""
    return installer.install_all()


@tool
def backup_file(path: str) -> dict:
    """Copy a saved file next to itself with a timestamp (name_backup-YYYYMMDD-HHMMSS.ext).
    Changes made through this connection back up the open file automatically; use this for any
    other file, or when the user asks for an extra copy."""
    return util.backup_file(path)


# ---------------------------------------------------------------- office memory
@tool(read_only=True)
def office_standards(file_path: str = "") -> dict:
    """The office's drawing standards: units, print scale and sheet, layer names and colours,
    wall/door/window/dimension rules, fonts, Hebrew text rules, title block, boards, and notes the
    office asked Claude to remember. Read it at the start of every task and follow it. Pass the
    open file's path (from the info tool) to include that project's own standards, if it has any."""
    return office.load(file_path)


@tool(title="Save office standards")
def office_update(changes: dict, scope: Scope = "office", file_path: str = "") -> dict:
    """Save a change to the standards when the user states one ("we print at 1:50", "our text
    layer is T-TEXT"). Say the change in one line and get a yes first. changes uses the same
    shape as office_standards, e.g. {"print": {"default_scale": "1:50"}} or
    {"layers": [{"name": "T-TEXT", "color": 2, "use": "text"}]} (layers merge by name; add
    "remove": true to drop one; a value of null goes back to the default).
    scope "office" applies to all projects on this computer; "project" writes
    archapps-standards.json next to file_path, for that project only."""
    util.guard("office", "", False)
    out = office.update(changes, scope, file_path)
    log("office", f"office_update [{scope}]", repr(changes))
    return out


@tool(title="Remember for the office")
def office_remember(note: str, scope: Scope = "office", file_path: str = "") -> dict:
    """Keep one short line the office wants followed every time, such as "title block always
    bottom right" or "client names in Hebrew only". Use it when the user says to remember
    something about how they work. Confirm the wording with them first."""
    util.guard("office", "", False)
    out = office.remember(note, scope, file_path)
    log("office", f"office_remember [{scope}]", note)
    return out


# ---------------------------------------------------------------- change history
@tool(read_only=True)
def recent_changes(limit: int = 20, app: AppName | None = None) -> list[dict]:
    """What Claude changed lately, newest first: time, app, file, what was run, the backup made
    before it, and whether it was undone. Use it when the user asks what changed or before undo."""
    return journal.recent(limit, app or "")


@tool(title="Undo Claude's last change")
def undo_last_change(app: AppName | None = None, user_already_undid: bool = False) -> dict:
    """Undo Claude's most recent change (in one app, or the latest overall). Rhino and AutoCAD on
    Windows are undone directly; for the others the answer says exactly what the user should
    press, and where the backup is. Tell the user what will be undone first. After they undid it
    themselves, call with user_already_undid=true so the history stays right. Take a picture
    afterwards to check."""
    return journal.undo(app or "", user_already_undid)


# ---------------------------------------------------------------- versions
def _document(file_path: str, app: str | None) -> str:
    if file_path:
        p = Path(file_path).expanduser()
        if not p.is_file():
            raise BridgeError(f"File not found: {p}")
        return str(p)
    if not app:
        raise BridgeError("Say which file (file_path) or which app's open file (app).")
    path, why = journal.document_path(app)
    if not path:
        raise BridgeError(f"No saved file is open in {journal.LABELS[app]}: {why}.")
    return path


@tool(read_only=True)
def versions_list(file_path: str = "", app: AppName | None = None) -> dict:
    """The versions kept of a file, newest first: number, time and what changed. A new version
    is kept after every change Claude makes; version 0 is the file as the user saved it before
    Claude's first change. Give file_path, or app for the file open in that app."""
    return versions.listing(_document(file_path, app))


@tool(title="Save a version now")
def save_version(app: AppName, label: str) -> dict:
    """Keep a version of the file open in app right now, with a name the user gives
    ("before the client meeting"). Revit and Illustrator keep the saved file, so ask the user to
    save first; the others keep what is open, saved or not."""
    path, why = journal.document_path(app)
    if not path:
        raise BridgeError(f"No saved file is open in {journal.LABELS[app]}: {why}. Ask the user to save it once.")
    out = versions.snapshot(app, path, label.strip() or "saved by the user")
    log(app, "save_version", f"{path}: {label}")
    return out


@tool(read_only=True, title="Compare two versions")
def compare_versions(older: int, newer: int = -1, file_path: str = "", app: AppName | None = None) -> list:
    """What changed between two versions of a file: the differences in words (objects added or
    removed per layer and type, layers, pages, element counts) and one picture with the older
    version, the newer one, and the changes in red. newer=-1 means the latest version. The
    picture is also saved in the versions folder so the user can open it. Describe the main
    changes in a few plain sentences; the red panel is only reliable when the view didn't move."""
    out, img = compare.compare(_document(file_path, app), older, None if newer < 0 else newer)
    text = json.dumps(out, ensure_ascii=False, indent=1)
    return [text, Image(data=img, format="png")] if img else [text]


@tool(title="Restore a version")
def restore_version(version: int, file_path: str = "", app: AppName | None = None) -> dict:
    """Bring back an earlier version as a NEW file next to the original (name_v0003.ext); the
    original and its versions stay as they are. Tell the user which version (number, time, what
    it was) first. Then offer to open it with open_app."""
    out = versions.restore(_document(file_path, app), version)
    log(app or "file", "restore_version", f"v{version} -> {out['restored_to']}")
    return out


# ---------------------------------------------------------------- AutoCAD
@tool(read_only=True)
def autocad_info() -> dict:
    """Active AutoCAD drawing: name, path, units, layouts, layer and entity counts.
    On a Mac this needs live mode (the user types CLAUDE in AutoCAD once per drawing)."""
    return autocad.info()


@tool(read_only=True)
def autocad_layers() -> list[dict]:
    """List every layer in the active AutoCAD drawing with colour (ACI), on/frozen/locked, linetype."""
    return autocad.layers()


@tool(read_only=True)
def autocad_entities(layer: str = "", limit: int = 20000) -> dict:
    """Count model-space entities by type and by layer (optionally one layer only)."""
    return autocad.entities(layer, limit)


@tool
def autocad_run_commands(commands: list[str], allow_delete: bool = False, label: str = "") -> dict:
    """Type command lines into AutoCAD exactly as a .scr script would, one string per line.
    A space or line end acts as Enter. Prefix commands with _ and . (e.g. "_.-LAYER _M A-WALL-EXT _C 7  ").
    Windows only. Prefer autocad_run_lisp when you need a value back.
    label: a few words saying what the change does, in the user's language ("added the
    standard layers"); it names the new version of the file and the history entry."""
    body = "\n".join(commands)
    guard("autocad", body, allow_delete)
    log("autocad", "run_commands", body)
    return _change("autocad", "autocad_run_commands", body, lambda: autocad.run_commands(commands),
                   undo="autocad-mark", label=label)


@tool
def autocad_run_lisp(
    code: str, allow_delete: bool = False, timeout_seconds: int = 60, only_reads: bool = False,
    label: str = "",
) -> dict:
    """Run AutoLISP in the active drawing and return the value of the last form, plus a
    `changes` summary (entity and layer counts). Windows: Visual LISP (vla-*, vlax-) is available.
    Mac: needs live mode (the user types CLAUDE once per drawing); plain AutoLISP only, no
    vla-/vlax-/vlr- functions. The user watches each change appear.
    only_reads=true when the code just reads (counts, names, sizes): then no backup and no
    change-history entry. Leave it false for anything that changes the document.
    label: a few words saying what the change does, in the user's language ("added the
    standard layers"); it names the new version of the file and the history entry."""
    guard("autocad", code, allow_delete)
    log("autocad", "run_lisp" + (" [read]" if only_reads else ""), code)
    if only_reads:
        return autocad.run_lisp(code, timeout_seconds)
    return _change("autocad", "autocad_run_lisp", code, lambda: autocad.run_lisp(code, timeout_seconds),
                   undo="autocad-mark", label=label)


@tool(read_only=True)
def autocad_capture_view(zoom_extents: bool = False) -> Image:
    """Take a picture of AutoCAD's drawing area so you can look at the drawing.
    zoom_extents=true shows the whole drawing for the picture, then puts the user's view back.
    Mac: needs live mode, and a screen picture (macOS asks once to allow Screen Recording)."""
    return Image(data=autocad.capture(zoom_extents), format="png")


@tool(title="End AutoCAD live mode")
def autocad_end_live() -> dict:
    """Mac: end live mode so the user gets AutoCAD back. Call it when you have finished the AutoCAD
    work for this request (after the final picture), before your closing message. Nothing in the
    drawing changes. On Windows it does nothing."""
    log("autocad", "end_live")
    return autocad.end_live()


@tool
def autocad_open(path: str) -> dict:
    """Open a DWG or DXF file in AutoCAD."""
    return autocad.open_file(path)


# ---------------------------------------------------------------- Rhino
@tool(read_only=True)
def rhino_info() -> dict:
    """Active Rhino document: name, path, units, object and layer counts, Rhino version."""
    return rhino.call("info", timeout=20)


@tool(read_only=True)
def rhino_layers() -> list[dict]:
    """List Rhino layers with full path, colour, visible/locked and object count."""
    return rhino.call("layers", timeout=30)["layers"]


@tool
def rhino_run_python(
    code: str, allow_delete: bool = False, timeout_seconds: int = 120, only_reads: bool = False,
    label: str = "",
) -> dict:
    """Run Python inside Rhino. Available names: Rhino, rs (rhinoscriptsyntax), sc (scriptcontext),
    doc, System, show. Assign the answer to a variable named `result`; print output is returned too.
    Call show() after each part you build so the user watches the model grow live
    (show(0.4) also pauses briefly). Write Python 2.7-compatible code (no f-strings).
    The whole run is one Undo step.
    only_reads=true when the code just reads (counts, names, sizes): then no backup and no
    change-history entry. Leave it false for anything that changes the document.
    label: a few words saying what the change does, in the user's language ("added the
    standard layers"); it names the new version of the file and the history entry."""
    guard("rhino", code, allow_delete)
    log("rhino", "run_python" + (" [read]" if only_reads else ""), code)
    if only_reads:
        return rhino.call("python", timeout=timeout_seconds, code=code)
    return _change("rhino", "rhino_run_python", code,
                   lambda: rhino.call("python", timeout=timeout_seconds, code=code), undo="rhino-undo",
                   label=label)


@tool
def rhino_run_command(command: str, allow_delete: bool = False, label: str = "") -> dict:
    """Run a Rhino command line (macro), e.g. "_-Layer _New Walls _Enter". Returns the command history text.
    label: a few words saying what the change does, in the user's language ("added the
    standard layers"); it names the new version of the file and the history entry."""
    guard("rhino", command, allow_delete)
    log("rhino", "run_command", command)
    return _change("rhino", "rhino_run_command", command,
                   lambda: rhino.call("command", command=command), undo="rhino-undo", label=label)


@tool(read_only=True)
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
@tool(read_only=True)
def revit_info() -> dict:
    """Active Revit project: title, path, Revit version, levels, and element counts for common categories."""
    return revit.call("info")


@tool(read_only=True)
def revit_query(category: str, parameters: list[str] | None = None, limit: int = 500) -> dict:
    """List elements of one category (e.g. "Doors", "Walls", "Rooms", "Sheets", "Windows", "Views")
    with id, name, type, level, and any extra parameter names you ask for."""
    return revit.call("query", {"category": category, "parameters": parameters or [], "limit": limit})


@tool
def revit_set_parameters(changes: list[dict], dry_run: bool = True, label: str = "") -> dict:
    """Set parameter values in one undoable transaction.
    changes: [{"id": 12345, "parameter": "Fire Rating", "value": "60"}, ...].
    dry_run=true (default) only returns the preview (old -> new). Show the user the first 10
    and the count, get a yes, then call again with dry_run=false.
    label: a few words saying what the change does, in the user's language ("added the
    standard layers"); it names the new version of the file and the history entry."""
    run = lambda: revit.call("set_parameters", {"changes": changes, "dry_run": dry_run})  # noqa: E731
    if dry_run:
        return run()
    guard("revit", "", False)
    log("revit", "set_parameters", repr(changes))
    return _change("revit", "revit_set_parameters", f"set {len(changes)} parameter value(s)", run,
                   label=label)


@tool
def revit_run_python(
    code: str, transaction_name: str = "", allow_delete: bool = False, timeout_seconds: int = 180,
    label: str = "",
) -> dict:
    """Run Python 3 (IronPython 3.4) inside Revit. Available names: doc, uidoc, uiapp,
    DB (Autodesk.Revit.DB), UI, System. Assign the answer to `result`. Give transaction_name to
    wrap the code in one transaction (rolled back on error); leave it empty for read-only code.
    label: a few words saying what the change does, in the user's language ("added the
    standard layers"); it names the new version of the file and the history entry."""
    guard("revit", code, allow_delete, writes=bool(transaction_name))
    log("revit", f"run_python [{transaction_name or 'read'}]", code)
    run = lambda: revit.call(  # noqa: E731
        "run", {"code": code, "transaction": transaction_name}, timeout=timeout_seconds
    )
    if not transaction_name:
        return run()
    return _change("revit", "revit_run_python", f"[{transaction_name}] {code}", run,
                   undo_hint=f"In Revit press Ctrl+Z once to undo '{transaction_name}'.",
                   label=label or transaction_name)


@tool(read_only=True)
def revit_capture_view(view_name: str = "", size: int = 1600) -> Image:
    """Take a picture of a Revit view or sheet so you can look at it. Empty view_name = the view
    the user has open. Works for plans, sections, elevations, 3D views and sheets (not schedules).
    Sheets can be named by number (e.g. "A101")."""
    data = revit.call("capture", {"view": view_name, "size": size}, timeout=180)
    return Image(data=util.take_image(data["path"]), format="png")


# ---------------------------------------------------------------- Adobe
@tool(read_only=True)
def adobe_info(app: AdobeApp) -> dict:
    """Active document in Illustrator, InDesign or Photoshop: name, path, size, layers, artboards/pages."""
    return adobe.info(app)


@tool
def adobe_run_script(
    app: AdobeApp, code: str, allow_delete: bool = False, timeout_seconds: int = 120,
    only_reads: bool = False, label: str = "",
) -> dict:
    """Run ExtendScript (ES3 JavaScript) in Illustrator, InDesign or Photoshop.
    The code is the body of a function: use `return value;` to send a result back
    (plain objects, arrays, strings and numbers). No alert()/confirm() dialogs: they block the app.
    only_reads=true when the code just reads (counts, names, sizes): then no backup and no
    change-history entry. Leave it false for anything that changes the document.
    label: a few words saying what the change does, in the user's language ("added the
    standard layers"); it names the new version of the file and the history entry."""
    guard("adobe", code, allow_delete)
    log(app, "run_script" + (" [read]" if only_reads else ""), code)
    if only_reads:
        return {"result": adobe.run_jsx(app, code, timeout_seconds)}
    return _change(app, "adobe_run_script", code, lambda: {"result": adobe.run_jsx(app, code, timeout_seconds)},
                   label=label)


@tool(read_only=True)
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
