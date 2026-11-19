"""arch-apps MCP server: one connection from Claude to six architecture apps."""
from __future__ import annotations

import functools
import time
from pathlib import Path
from typing import Literal

from mcp.types import ToolAnnotations

try:  # mcp 2.x
    from mcp.server.mcpserver import Image
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP, Image

from . import adobe, autocad, installer, launcher, project, revit, rhino
from . import util
from .util import BridgeError, guard, log

AdobeApp = Literal["illustrator", "indesign", "photoshop"]

GUIDES = Path(__file__).resolve().parent / "guides"
GuideTopic = Literal["autocad", "rhino", "revit", "adobe", "setup"]
AppName = Literal["autocad", "rhino", "revit", "illustrator", "indesign", "photoshop"]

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
        out["status"] = ("started. When the drawing is open and you have AutoCAD work to do, ask the user "
                         "in one line: \"Click in AutoCAD, type claude and press Enter.\" If that doesn't "
                         "work, call autocad_check_connection.")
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
    Use before the first change to a user's DWG, 3DM, RVT, AI, INDD or PSD."""
    return util.backup_file(path)


# ---------------------------------------------------------------- AutoCAD
@tool(read_only=True)
def autocad_info() -> dict:
    """Active AutoCAD drawing: name, path, units, layouts, layer and entity counts.
    On a Mac this needs live mode (the user types claude in AutoCAD)."""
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
    """Run AutoLISP in the active drawing and return the value of the last form, plus a
    `changes` summary (entity and layer counts). Windows: Visual LISP (vla-*, vlax-) is available.
    Mac: needs live mode (the user types claude in AutoCAD); plain AutoLISP only, no
    vla-/vlax-/vlr- functions. The user watches each change appear."""
    guard("autocad", code, allow_delete)
    log("autocad", "run_lisp", code)
    return autocad.run_lisp(code, timeout_seconds)


@tool(read_only=True)
def autocad_capture_view(zoom_extents: bool = False) -> Image:
    """Take a picture of AutoCAD's drawing area so you can look at the drawing.
    zoom_extents=true shows the whole drawing for the picture, then puts the user's view back.
    Mac: needs live mode, and a screen picture (macOS asks once to allow Screen Recording)."""
    return Image(data=autocad.capture(zoom_extents), format="png")


@tool(read_only=True, title="Check the AutoCAD connection")
def autocad_check_connection() -> dict:
    """Why Claude can or can't work in AutoCAD right now, in plain words, and the one line to say
    to the user (tell_user; null when all is well). Use it whenever an AutoCAD tool fails or the
    user says the connection doesn't work, instead of guessing. On a Mac it also repairs Claude's
    part in AutoCAD when it is missing, outdated or points at the wrong folder, and shows why live
    mode last stopped."""
    return autocad.check_connection()


@tool(title="End AutoCAD live mode")
def autocad_end_live() -> dict:
    """Mac: hand AutoCAD back to the user (ends live mode; the blue glow fades). Call it as the last
    AutoCAD step of every reply that used AutoCAD, and at once when the user says stop. Then tell
    them in a few words that AutoCAD is theirs again. Nothing in the drawing changes. On Windows it
    does nothing."""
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
    app: AdobeApp, code: str, allow_delete: bool = False, timeout_seconds: int = 120
) -> dict:
    """Run ExtendScript (ES3 JavaScript) in Illustrator, InDesign or Photoshop.
    The code is the body of a function: use `return value;` to send a result back
    (plain objects, arrays, strings and numbers). No alert()/confirm() dialogs: they block the app."""
    guard("adobe", code, allow_delete)
    log(app, "run_script", code)
    return {"result": adobe.run_jsx(app, code, timeout_seconds)}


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


# ---------------------------------------------------------------- project versions
HistoryView = Literal["versions", "changes", "options", "approvals", "put_aside", "operations"]
VersionAction = Literal["restore", "undo_version", "new_option", "switch_option", "delete_option",
                        "approve", "put_aside", "bring_back", "undo_last"]


def _project_folder(path: str) -> str:
    """The folder that would be tracked for `path`: the path itself if it is a folder, else its folder."""
    p = Path(path).expanduser().resolve()
    return str(p if p.is_dir() else p.parent)


def _project_writes(action: str, path: str, details: str = "") -> None:
    """Block project changes in read-only mode, then write the call to the activity log."""
    if util.read_only():
        raise BridgeError(
            "This connection is in read-only mode (ARCH_APPS_READ_ONLY is set), so versions can't be "
            "saved or restored. project_status and project_history still work."
        )
    log("project", action, f"{path}\n{details}")


@tool(read_only=True)
def project_status(path: str) -> dict:
    """Is this file or folder in a tracked project, and what changed since the last saved version?
    Returns project name, current option, last version, added/changed/deleted files, clean, large
    files, number of put-aside sets. Not in a project -> {"project": null, "folder", "hint"}."""
    if project.find_project(path) is None:
        folder = _project_folder(path)
        return {
            "project": None,
            "folder": folder,
            "hint": ("Not tracked yet. Offer once to keep versions of this folder as a project and ask "
                     "for a name; on yes call project_save with start_project=<name>."),
        }
    return project.status(path)


@tool(read_only=True)
def project_history(path: str, show: HistoryView = "versions", old: str = "", new: str = "",
                    file: str = "", limit: int = 20) -> dict:
    """Look back in a project. show:
    versions (default): saved versions, newest first (file= only those that touched it; old= start
      from that version or option);
    changes: which files differ between version `old` (default the last one) and `new` (default
      the files on disk now);
    options: the design options and which one is current; approvals: approved versions;
    put_aside: changes put aside; operations: recent project actions (what undo_last would undo).
    A version is named by its short id, an option or approval name, "HEAD" (last) or "HEAD~1"."""
    if show == "versions":
        result = project.log(path, limit=limit, file=file, ref=old)
    elif show == "changes":
        result = project.diff(path, old or "HEAD", new)
    elif show == "options":
        result = project.branches(path)
    elif show == "approvals":
        result = project.tags(path)
    elif show == "put_aside":
        result = project.stash_list(path)
    elif show == "operations":
        result = project.operations(path, limit)
    else:
        raise BridgeError(f"Unknown show={show!r}. Use one of: {', '.join(HistoryView.__args__)}.")
    return {show: result}


@tool(title="Save a version")
def project_save(path: str, message: str, files: list[str] | None = None, start_project: str = "") -> dict:
    """Save a version of the project: all changes, or only `files` (relative to the project folder).
    message: short, in the user's language, says what changed ("stairs moved to the north wall").
    Only after the user said yes. start_project=<name> first starts tracking the folder as a project
    when it isn't one yet (the user chose the name)."""
    if not message.strip():
        raise BridgeError("A version needs a short message saying what changed. Propose one to the user.")
    _project_writes("save", path, f"{message}\nfiles: {files or 'all'}\nstart_project: {start_project}")
    root = project.find_project(path)
    if root is not None and start_project.strip():
        raise BridgeError(
            f"This folder is already part of the project '{project.status(path)['project']}' "
            f"(folder: {root}), so its versions are kept there and a project can't start inside it. "
            "Tell the user, and save the version in that project (call again without start_project) "
            "only if they agree."
        )
    if root is None:
        if not start_project.strip():
            raise BridgeError(
                "This folder isn't a tracked project yet. Ask the user in one line whether to start keeping "
                "versions of it and what to call the project, then call again with start_project=<name>."
            )
        started = project.init(_project_folder(path), start_project.strip())
        try:
            saved = project.commit(path, message, files)
        except project.ProjectError as e:
            return {"started": started, "saved": None,
                    "note": f"The project was started, but no version was saved yet: {e}"}
        return {"started": started, "saved": saved}
    return project.commit(path, message, files)


_NEEDS = {
    "restore": ("version", "which version to go back to"),
    "undo_version": ("version", "which saved version to undo"),
    "new_option": ("name", "a name for the new option"),
    "switch_option": ("name", "the name of the option to switch to"),
    "delete_option": ("name", "the name of the option to delete"),
    "approve": ("name", "a name for the approval, e.g. \"client approved 3 Dec\""),
}


@tool(title="Go back, options and approvals")
def project_versions(path: str, action: VersionAction, version: str = "", name: str = "",
                     files: list[str] | None = None, message: str = "", put_aside: bool = False) -> dict:
    """Change which version of the project is on disk. Say in one line what will happen to the files
    and get a yes first. action:
    restore: files as they were in `version` (only `files`, or all); shows up as unsaved changes;
    undo_version: undo one saved `version` as a new version, keeping later work;
    new_option: start design option `name` (from `version`, default the current one) and switch to it;
    switch_option: files become option `name`; delete_option: remove option `name`;
    approve: give `version` (default the last) the permanent name `name`, optional `message`;
    put_aside: put all unsaved changes aside (`message` optional); bring_back: bring back put-aside
      set number `version` (default 0 = newest);
    undo_last: undo the last project action of any kind.
    If unsaved changes are in the way the tool refuses: offer to save a version first, or call again
    with put_aside=true (restore, undo_version, switch_option)."""
    need = _NEEDS.get(action)
    if need and not (version if need[0] == "version" else name).strip():
        raise BridgeError(f"{action} needs {need[0]}: {need[1]}.")
    if action == "bring_back":
        try:
            index = int(version or 0)
        except ValueError:
            raise BridgeError("bring_back takes the number of the put-aside set in version (0 = newest); "
                              "see project_history(show='put_aside').") from None
    _project_writes(action, path, f"version: {version}  name: {name}  files: {files or 'all'}  "
                                  f"put_aside: {put_aside}\n{message}")
    if action == "restore":
        return project.restore(path, version, files, put_aside)
    if action == "undo_version":
        return project.revert(path, version, put_aside)
    if action == "new_option":
        return project.create_branch(path, name, from_ref=version)
    if action == "switch_option":
        return project.switch(path, name, put_aside)
    if action == "delete_option":
        return project.delete_branch(path, name)
    if action == "approve":
        return project.tag(path, name, ref=version, message=message)
    if action == "put_aside":
        return project.stash_save(path, message)
    if action == "bring_back":
        return project.stash_pop(path, index)
    if action == "undo_last":
        return project.undo_last_operation(path)
    raise BridgeError(f"Unknown action {action!r}. Use one of: {', '.join(VersionAction.__args__)}.")


def main() -> None:
    installer.install_in_background()
    mcp.run()


if __name__ == "__main__":
    main()
