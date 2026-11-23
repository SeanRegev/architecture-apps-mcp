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

from . import (
    adobe,
    apps_sync,
    autocad,
    combine,
    compare_picture,
    drawing_compare,
    dwg_copies,
    installer,
    launcher,
    merge_requests,
    project,
    revit,
    rhino,
    storage,
    storage_pack,
    storage_thin,
    timeline,
    util,
    version_pictures,
)
from . import project_folder as folders
from .util import BridgeError, guard, log

AdobeApp = Literal["illustrator", "indesign", "photoshop"]

GUIDES = Path(__file__).resolve().parent / "guides"
GuideTopic = Literal["autocad", "rhino", "revit", "adobe", "setup"]
AppName = Literal["autocad", "rhino", "revit", "illustrator", "indesign", "photoshop"]

try:  # MCP Apps: tools that show an interactive screen in the chat (Claude, ChatGPT, ...)
    from mcp.server.apps import Apps
    apps: "Apps | None" = Apps()
except ImportError:  # older SDK: the same tools still work, as plain data
    apps = None
APPS_DIR = Path(__file__).parent / "apps"
TIMELINE_UI = "ui://arch-apps/timeline.html"
if apps is not None:
    apps.add_html_resource(TIMELINE_UI, (APPS_DIR / "timeline.html").read_text(encoding="utf-8"),
                           title="Project timeline")
mcp = FastMCP("arch-apps", instructions=(GUIDES / "core.md").read_text(encoding="utf-8"),
              **({"extensions": [apps]} if apps is not None else {}))


def tool(fn=None, *, read_only: bool = False, title: str | None = None, ui: str | None = None,
         visibility: list[str] | None = None):
    """Register a tool and make sure every failure reaches Claude as a readable message.
    read_only tools only look; Claude's permission settings can let those run freely.
    ui: a ui:// screen the host shows with the result (MCP Apps); visibility: who may call it
    ("model" = the AI, "app" = the screen)."""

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
        meta = {}
        if ui and apps is not None:
            meta["resourceUri"] = ui
        if visibility and apps is not None:
            meta["visibility"] = list(visibility)
        return mcp.tool(annotations=hints, **({"meta": {"ui": meta}} if meta else {}))(wrapper)

    return register(fn) if fn is not None else register


# ---------------------------------------------------------------- before a change (Phase 2B)
def _before_change(app: str) -> dict | None:
    """Save a version of the active document before the AI's first change to it (if it's in a
    project). Never blocks the change: any problem means no automatic version."""
    try:
        return apps_sync.version_before_change(app)
    except Exception:  # noqa: BLE001 - versioning must never stop the user's work
        return None


def _with_auto(result, auto: dict | None):
    """Add the automatic version note to a tool result."""
    if auto and isinstance(result, dict):
        result = {**result, "auto_version": auto}
    return result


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
    auto = _before_change("autocad")
    return _with_auto(autocad.run_commands(commands), auto)


@tool
def autocad_run_lisp(code: str, allow_delete: bool = False, timeout_seconds: int = 60) -> dict:
    """Run AutoLISP in the active drawing and return the value of the last form, plus a
    `changes` summary (entity and layer counts). Windows: Visual LISP (vla-*, vlax-) is available.
    Mac: needs live mode (the user types claude in AutoCAD); plain AutoLISP only, no
    vla-/vlax-/vlr- functions. The user watches each change appear."""
    guard("autocad", code, allow_delete)
    log("autocad", "run_lisp", code)
    auto = _before_change("autocad")
    return _with_auto(autocad.run_lisp(code, timeout_seconds), auto)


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
    auto = _before_change("rhino")
    return _with_auto(rhino.call("python", timeout=timeout_seconds, code=code), auto)


@tool
def rhino_run_command(command: str, allow_delete: bool = False) -> dict:
    """Run a Rhino command line (macro), e.g. "_-Layer _New Walls _Enter". Returns the command history text."""
    guard("rhino", command, allow_delete)
    log("rhino", "run_command", command)
    auto = _before_change("rhino")
    return _with_auto(rhino.call("command", command=command), auto)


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
    auto = None
    if not dry_run:
        guard("revit", "", False)
        log("revit", "set_parameters", repr(changes))
        auto = _before_change("revit")
    return _with_auto(revit.call("set_parameters", {"changes": changes, "dry_run": dry_run}), auto)


@tool
def revit_run_python(
    code: str, transaction_name: str = "", allow_delete: bool = False, timeout_seconds: int = 180
) -> dict:
    """Run Python 3 (IronPython 3.4) inside Revit. Available names: doc, uidoc, uiapp,
    DB (Autodesk.Revit.DB), UI, System. Assign the answer to `result`. Give transaction_name to
    wrap the code in one transaction (rolled back on error); leave it empty for read-only code."""
    guard("revit", code, allow_delete, writes=bool(transaction_name))
    log("revit", f"run_python [{transaction_name or 'read'}]", code)
    auto = _before_change("revit") if transaction_name else None
    return _with_auto(revit.call(
        "run", {"code": code, "transaction": transaction_name}, timeout=timeout_seconds
    ), auto)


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
    auto = _before_change(app)
    return _with_auto({"result": adobe.run_jsx(app, code, timeout_seconds)}, auto)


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
HistoryView = Literal["versions", "changes", "options", "approvals", "put_aside", "operations", "storage"]
VersionAction = Literal["restore", "undo_version", "new_option", "switch_option", "delete_option",
                        "approve", "put_aside", "bring_back", "undo_last", "plan_tidy", "tidy",
                        "archive_option", "unarchive_option"]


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
    """Look back in a project, as data for you. To SHOW the user the versions, history or options
    ("show me the versions", "what was done", "תראה לי את הגרסאות", "מה ההיסטוריה", "אילו חלופות יש"),
    call project_timeline instead: it opens the interactive timeline. show:
    versions (default): saved versions, newest first (file= only those that touched it; old= start
      from that version or option);
    changes: which files differ between version `old` (default the last one) and `new` (default
      the files on disk now);
    options: the design options and which one is current; approvals: approved versions;
    put_aside: changes put aside; operations: recent project actions (what undo_last would undo);
    storage: how much space the history takes, with a tip when it can shrink.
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
    elif show == "storage":
        result = storage.usage(path)
    else:
        raise BridgeError(f"Unknown show={show!r}. Use one of: {', '.join(HistoryView.__args__)}.")
    return {show: result}


@tool(title="Save a version", ui=TIMELINE_UI)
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
        folder = _project_folder(path)
        started = project.init(folder, start_project.strip())
        root = started.get("root", folder)
        apps = apps_sync.save_documents(root, files)
        try:
            saved = project.commit(path, message, files)
        except project.ProjectError as e:
            return {"started": started, "saved": None, "apps": apps,
                    "note": f"The project was started, but no version was saved yet: {e}"}
        copies = _dwg_copies_for(root, saved)  # first: a DWG's picture is drawn from its copy
        out = {"started": started, "saved": saved, "apps": apps, "pictures": _pictures_for(root, saved)}
        return {**out, "dwg_copies": copies} if copies else out
    apps = apps_sync.save_documents(root, files)
    saved = project.commit(path, message, files)
    copies = _dwg_copies_for(root, saved)  # first: a DWG's picture is drawn from its copy
    out = {**saved, "apps": apps, "pictures": _pictures_for(root, saved)}
    if copies:
        out["dwg_copies"] = copies
    try:
        compacted = storage_pack.maybe_compact(path)  # None when not needed
    except Exception:  # noqa: BLE001 - the version is saved; compacting can wait for next time
        compacted = None
    return {**out, "compacted": compacted} if compacted else out


def _dwg_copies_for(root: str, saved: dict) -> dict | None:
    """Hidden DXF copies of the version's DWG drawings that are open in AutoCAD (dwg_copies), so
    compare and combine can read them. None when nothing was made or skipped; never fails the save."""
    dwgs = sorted(f for f in set(saved.get("added", [])) | set(saved.get("changed", []))
                  if f.lower().endswith(".dwg"))
    if not dwgs:
        return None
    try:
        res = dwg_copies.make_copies(root, dwgs)
    except Exception:  # noqa: BLE001 - the version is saved; a copy is a bonus
        return None
    return res if res.get("made") or res.get("skipped") else None


def _pictures_for(root: str, saved: dict) -> dict:
    """Pictures of the open documents that changed in a just-saved version (never fails the save)."""
    changed = sorted(set(saved.get("added", [])) | set(saved.get("changed", [])))
    try:
        return version_pictures.capture_for_version(root, saved["id"], changed)
    except Exception as e:  # noqa: BLE001 - the version is saved; a picture is a bonus
        return {"pictures": [], "skipped": [{"file": f, "reason": str(e)} for f in changed]}


_NEEDS = {
    "restore": ("version", "which version to go back to"),
    "undo_version": ("version", "which saved version to undo"),
    "new_option": ("name", "a name for the new option"),
    "switch_option": ("name", "the name of the option to switch to"),
    "delete_option": ("name", "the name of the option to delete"),
    "approve": ("name", "a name for the approval, e.g. \"client approved 3 Dec\""),
    "tidy": ("version", "the token from action='plan_tidy' (ask the user first)"),
    "archive_option": ("name", "the name of the option to archive"),
    "unarchive_option": ("name", "the name of the archived option to bring back"),
}


@tool(title="Go back, options and approvals", ui=TIMELINE_UI)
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
    undo_last: undo the last project action of any kind;
    plan_tidy: what thinning old in-between versions would free (changes nothing; named approvals,
      option tips and recent versions keep everything). Show the summary and ask: it can't be undone;
    tidy: do it, with the plan's token in `version`, then compact the history.
    archive_option: hide option `name` from the timeline once all its work is in another option
      (merged); it stays in the history and can be undone; unarchive_option: show it again.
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
    root = project.find_project(path)
    aside: list[str] = []
    if root is not None and action in _CHANGES_FILES:
        if put_aside:  # files put aside on the way go back to the last version on disk: reload them too
            st = project.status(path)
            aside = [f for k in ("added", "changed", "deleted") for f in st.get(k, [])]
        open_unsaved = apps_sync.unsaved_documents(root)
        if open_unsaved:
            names = ", ".join(f"{d['path']} ({d['app']})" for d in open_unsaved)
            raise BridgeError(
                f"Open in an app with unsaved changes: {names}. Those changes would be lost. Ask the user "
                "to save the document (or say how to keep it), save a version if they want, then try again."
            )
    result = _version_action(path, action, version, name, files, message, put_aside, index if action ==
                             "bring_back" else 0)
    if root is not None and action in _CHANGES_FILES:
        touched = sorted(set(_files_touched(result)) | set(aside))
        if touched:
            result = {**result, "apps": apps_sync.reload_documents(root, touched)}
    return result


# Actions that write or delete project files on disk (open documents must be saved, then reloaded).
_CHANGES_FILES = {"restore", "undo_version", "switch_option", "new_option", "put_aside", "bring_back",
                  "undo_last"}


def _files_touched(result: dict) -> list[str]:
    """Files an engine result says were written or deleted on disk."""
    out: set[str] = set()
    for key in ("restored", "deleted", "written", "files_changed", "files"):
        v = result.get(key)
        if isinstance(v, list):
            out.update(x for x in v if isinstance(x, str))
    stashed = result.get("put_aside")
    if isinstance(stashed, dict):
        out.update(x for x in stashed.get("files", []) if isinstance(x, str))
    commit = result.get("commit")
    if isinstance(commit, dict):
        for key in ("added", "changed", "deleted"):
            out.update(commit.get(key, []))
    return sorted(out)


def _version_action(path, action, version, name, files, message, put_aside, index) -> dict:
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
        return project.stash_pop(path, index)  # index checked by project_versions
    if action == "undo_last":
        return project.undo_last_operation(path)
    if action == "archive_option":
        return project.archive_option(path, name, True)
    if action == "unarchive_option":
        return project.archive_option(path, name, False)
    if action == "plan_tidy":
        return storage_thin.plan_thin(path)
    if action == "tidy":
        done = storage_thin.apply_thin(path, version)
        return {**done, "compacted": storage_pack.compact(path)}
    raise BridgeError(f"Unknown action {action!r}. Use one of: {', '.join(VersionAction.__args__)}.")


@tool(read_only=True, title="Show the project timeline", ui=TIMELINE_UI, visibility=["model", "app"])
def project_timeline(path: str, limit: int = 60) -> dict:
    """THE way to show the user the project's versions, history or options (also in Hebrew: "תראה לי
    את הגרסאות", "היסטוריה", "חלופות"). Shows the history as an interactive timeline in the chat: every version as a card
    with its picture, message, date and changed files, one lane per design option, approvals
    marked. Use it when the user asks what was done lately, wants to see the versions or options,
    or to pick a version to compare or go back to. The screen can open pictures and compare a
    version with now by itself; to go back it asks you in the chat, so confirm with the user
    as usual. Hosts without screens get the same data as text: summarize it in a few lines."""
    return timeline.timeline(path, limit)


@tool(read_only=True, title="Picture of a version", visibility=["model", "app"])
def project_picture(path: str, version: str = "HEAD", file: str = "") -> Image:
    """The picture saved with a version (of `file`, or its first picture), e.g. to show the user
    what the drawing looked like then. version: id, option, approval or HEAD~N."""
    return Image(data=version_pictures.picture_bytes(path, version, file), format="png")


ZoomMode = Literal["auto", "all", "changes"]


@tool(read_only=True, title="Compare drawings between versions", visibility=["model", "app"])
def project_compare(path: str, old: str = "HEAD", new: str = "", file: str = "") -> dict:
    """What changed INSIDE the drawings between two versions: objects added, removed, changed
    and moved (with the distance), per layer and per kind of object, and layers added, removed or
    renamed. Rhino (.3dm) and DXF drawings are compared object by object; DWG and other files
    only as files. old/new: id, option, approval, HEAD or HEAD~N; new="" means the files on disk
    now (so the default is "since the last version"). file: one drawing, or "" for every drawing
    that differs. Use it when the user asks what changed in a drawing; say it in two or three
    plain sentences from `summary`, and show `project_compare_picture` when it helps."""
    return drawing_compare.compare(path, old, new, file)


@tool(read_only=True, title="Picture of what changed", visibility=["model", "app"])
def project_compare_picture(path: str, old: str = "HEAD", new: str = "", file: str = "",
                            zoom: ZoomMode = "auto") -> Image:
    """A plan-view picture of what changed in one drawing between two versions: new objects
    green, removed ones (and old places of moved or changed ones) red dashed, the rest grey.
    zoom: auto (close in on the changes when they are small), all (the whole drawing) or
    changes. For a DWG it shows the pictures saved with the two versions, changes in red.
    Same old/new/file as project_compare (file may be "" when only one drawing differs)."""
    return Image(data=compare_picture.picture(path, old, new, file, zoom=zoom), format="png")


CombineAction = Literal["plan", "apply", "open_request", "request", "list_requests", "decide",
                        "merge", "close_request", "reopen_request"]
CombineMode = Literal["option", "version"]


@tool(title="Combine design options", ui=TIMELINE_UI, visibility=["model", "app"])
def project_combine(path: str, action: CombineAction = "plan", source: str = "",
                    mode: CombineMode = "option", plan_id: str = "",
                    choices: dict[str, str] | None = None, message: str = "",
                    put_aside: bool = False, id: str = "", title: str = "",
                    acknowledge: list[str] | None = None) -> dict:
    """Bring the work of another design option, or of one version, into the current option.
    Merge requests (Hebrew: מיזוג, בקשת מיזוג) are the usual way to combine a whole option: like
    a review before anything changes.
    open_request: ask to merge option `source` into the current option (`title` optional). It
      shows the versions on each side, what to decide (both options changed the same object or
      file), new objects of both options that overlap in the plan, and checks (with "needs": what
      is still missing). An open request for the same options is returned instead of a new one.
    request: show request `id` again; list_requests: the requests (`source`="all" for every one,
      default only open ones).
    decide: store the user's answers for request `id`: `choices` {key: "ours" | "theirs" |
      "both"} and `acknowledge` [overlap keys the user has looked at]. Ask the user each one first.
    merge: merge request `id` once every check passes, only after a yes: saves the merged version
      (it can be undone with project_versions(action="undo_last"); the request opens again).
    close_request / reopen_request: close or reopen request `id` without merging.
    Without a request: action="plan" changes nothing: it says which files come in, which drawings
    are combined object by object (Rhino, DXF) and what to decide; mode="option" combines option
    `source` (also "bring this option up to date"), mode="version" takes only what version
    `source` changed. action="apply" with the plan's `plan_id` and `choices` saves the combined
    version, only after a yes. Never combine or merge without asking."""
    if action == "plan":
        if not source.strip():
            raise BridgeError("Say which option (or version) to bring in: source=<name>.")
        return combine.plan(path, source, mode)
    if action == "open_request":
        if not source.strip():
            raise BridgeError("Say which option to merge in: source=<option name>.")
        _project_writes("merge_request", path, f"open: {source}\n{title}")
        return merge_requests.open_request(path, source, title)
    if action == "list_requests":
        return {"requests": merge_requests.list_requests(path, source.strip() or "open")}
    if action in ("request", "decide", "merge", "close_request", "reopen_request"):
        if not id.strip():
            raise BridgeError(f"{action} needs id: the merge request's id (e.g. \"m1\"), see "
                              "action='list_requests'.")
        if action == "request":
            return merge_requests.view(path, id)
        _project_writes(f"merge_request_{action}", path,
                        f"id: {id}  choices: {choices or {}}  acknowledge: {acknowledge or []}  "
                        f"put_aside: {put_aside}\n{message}")
        if action == "decide":
            return merge_requests.decide(path, id, choices, acknowledge)
        if action == "close_request":
            return merge_requests.close(path, id)
        if action == "reopen_request":
            return merge_requests.reopen(path, id)
        _refuse_unsaved_documents(path)
        done = merge_requests.merge(path, id, message, put_aside)
        return {**done, "result": _reload_after(path, done["result"])}
    if action != "apply":
        raise BridgeError(f"Unknown action {action!r}. Use one of: {', '.join(CombineAction.__args__)}.")
    if not plan_id.strip():
        raise BridgeError("apply needs the plan's id: call action='plan' first, show it to the user, "
                          "then apply with plan_id.")
    _project_writes("combine", path, f"plan: {plan_id}  choices: {choices or {}}  put_aside: {put_aside}\n{message}")
    _refuse_unsaved_documents(path)
    return _reload_after(path, combine.apply(path, plan_id, choices, message, put_aside))


def _refuse_unsaved_documents(path: str) -> None:
    """Refuse (BridgeError) while a project document is open with unsaved changes."""
    root = project.find_project(path)
    if root is not None:
        open_unsaved = apps_sync.unsaved_documents(root)
        if open_unsaved:
            names = ", ".join(f"{d['path']} ({d['app']})" for d in open_unsaved)
            raise BridgeError(
                f"Open in an app with unsaved changes: {names}. Those changes would be lost. Ask the user "
                "to save the document (or say how to keep it), save a version if they want, then try again."
            )


def _reload_after(path: str, result: dict) -> dict:
    """Reopen the open documents a combine wrote (and copies it saved)."""
    root = project.find_project(path)
    if root is not None:
        touched = sorted(set(_files_touched(result)) | set(result.get("copies") or []))
        if touched:
            result = {**result, "apps": apps_sync.reload_documents(root, touched)}
    return result


FolderAction = Literal["check", "plan", "apply", "undo"]


@tool(title="Arrange the project folder")
def project_folder(path: str, action: FolderAction = "check", name: str = "",
                   files: list[str] | None = None, plan_id: str = "") -> dict:
    """Before starting a project, check that the folder is a good one, and arrange a proper project
    folder when it isn't (Desktop, Downloads, a folder mixing several projects...). action:
    check: is the folder of `path` a good project folder (risky?, how many files, suggested name);
    plan: propose a new folder `name` and which files move in (`files`, default: the drawing and
    what belongs to it). Files that may link to others are copied, not moved, so links never break.
      Show the user the plan's summary and get a yes;
    apply: carry out plan `plan_id` (only after a yes); undo: put everything back for `plan_id`.
    After apply, start the project in the new folder with project_save(start_project=...)."""
    if action == "check":
        return folders.check_folder(path)
    if action == "plan":
        if not name.strip():
            raise BridgeError("plan needs name: what to call the new project folder.")
        return folders.plan(path, name.strip(), files)
    if action in ("apply", "undo"):
        if not plan_id.strip():
            raise BridgeError(f"{action} needs plan_id: the id from action='plan'.")
        _project_writes(f"folder_{action}", path, f"plan: {plan_id}")
        if action == "undo":
            return folders.undo_plan(plan_id)
        plan = folders.load_plan(plan_id)
        open_unsaved = [d for d in apps_sync.unsaved_documents(plan["source"])
                        if d["path"] in set(plan["move"]) | {c["file"] for c in plan["copy"]}]
        if open_unsaved:
            names = ", ".join(f"{d['path']} ({d['app']})" for d in open_unsaved)
            raise BridgeError(f"Open in an app with unsaved changes: {names}. Ask the user to save and "
                              "close them first, then apply the plan.")
        return folders.apply_plan(plan_id)
    raise BridgeError(f"Unknown action {action!r}. Use one of: {', '.join(FolderAction.__args__)}.")


def main() -> None:
    installer.install_in_background()
    from . import glow
    glow.install_cleanup()  # main thread: the blue frames go away when the server ends
    mcp.run()


if __name__ == "__main__":
    main()
