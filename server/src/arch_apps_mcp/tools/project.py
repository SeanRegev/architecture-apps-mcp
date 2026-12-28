"""The project tools: versions, options and approvals, the timeline, and arranging the project folder."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Literal

from ..connectors.base import Toolbox
from ..connectors.images import Image, png
from ..core import activity, settings
from ..core.errors import BridgeError
from ..versions import folder as folders
from ..versions import pictures, project, storage, storage_pack, storage_thin, sync, timeline
from .registration import TIMELINE_UI

HistoryView = Literal["versions", "changes", "options", "approvals", "put_aside", "operations", "storage"]
VersionAction = Literal["restore", "undo_version", "new_option", "switch_option", "delete_option",
                        "approve", "put_aside", "bring_back", "undo_last", "plan_tidy", "tidy"]
FolderAction = Literal["check", "plan", "apply", "undo"]

MODEL_AND_SCREEN = ["model", "app"]  # the timeline screen may call these tools too


def register(toolbox: Toolbox) -> None:
    """Offer these tools to Claude, in this order."""
    toolbox.tool(read_only=True)(project_status)
    toolbox.tool(read_only=True)(project_history)
    toolbox.tool(title="Save a version")(project_save)
    toolbox.tool(title="Go back, options and approvals")(project_versions)
    toolbox.tool(read_only=True, title="Show the project timeline", ui=TIMELINE_UI,
                 visibility=MODEL_AND_SCREEN)(project_timeline)
    toolbox.tool(read_only=True, title="Picture of a version", visibility=MODEL_AND_SCREEN)(project_picture)
    toolbox.tool(title="Arrange the project folder")(project_folder)


# ------------------------------------------------------------------ shared by the tools
def _tracked_folder(path: str) -> str:
    """The folder that would be tracked for `path`: the path itself if it is a folder, else its folder."""
    p = Path(path).expanduser().resolve()
    return str(p if p.is_dir() else p.parent)


def _before_writing(action: str, path: str, details: str = "") -> None:
    """Block project changes in read-only mode, then write the call to the activity log."""
    if settings.read_only():
        raise BridgeError(
            "This connection is in read-only mode (ARCH_APPS_READ_ONLY is set), so versions can't be "
            "saved or restored. project_status and project_history still work."
        )
    activity.log("project", action, f"{path}\n{details}")


def _names(documents: list[dict]) -> str:
    return ", ".join(f"{d['path']} ({d['app']})" for d in documents)


def _unknown(what: str, value: str, choices: object) -> BridgeError:
    return BridgeError(f"Unknown {what}{value!r}. Use one of: {', '.join(choices.__args__)}.")


# ------------------------------------------------------------------ looking
def project_status(path: str) -> dict:
    """Is this file or folder in a tracked project, and what changed since the last saved version?
    Returns project name, current option, last version, added/changed/deleted files, clean, large
    files, number of put-aside sets. Not in a project -> {"project": null, "folder", "hint"}."""
    if project.find_project(path) is None:
        return {
            "project": None,
            "folder": _tracked_folder(path),
            "hint": ("Not tracked yet. Offer once to keep versions of this folder as a project and ask "
                     "for a name; on yes call project_save with start_project=<name>."),
        }
    return project.status(path)


def project_history(path: str, show: HistoryView = "versions", old: str = "", new: str = "",
                    file: str = "", limit: int = 20) -> dict:
    """Look back in a project. show:
    versions (default): saved versions, newest first (file= only those that touched it; old= start
      from that version or option);
    changes: which files differ between version `old` (default the last one) and `new` (default
      the files on disk now);
    options: the design options and which one is current; approvals: approved versions;
    put_aside: changes put aside; operations: recent project actions (what undo_last would undo);
    storage: how much space the history takes, with a tip when it can shrink.
    A version is named by its short id, an option or approval name, "HEAD" (last) or "HEAD~1"."""
    views: dict[str, Callable[[], object]] = {
        "versions": lambda: project.log(path, limit=limit, file=file, ref=old),
        "changes": lambda: project.diff(path, old or "HEAD", new),
        "options": lambda: project.branches(path),
        "approvals": lambda: project.tags(path),
        "put_aside": lambda: project.stash_list(path),
        "operations": lambda: project.operations(path, limit),
        "storage": lambda: storage.usage(path),
    }
    if show not in views:
        raise _unknown("show=", show, HistoryView)
    return {show: views[show]()}


def project_timeline(path: str, limit: int = 60) -> dict:
    """Show the project's history as an interactive timeline in the chat: every version as a card
    with its picture, message, date and changed files, one lane per design option, approvals
    marked. Use it when the user asks what was done lately, wants to see the versions or options,
    or to pick a version to compare or go back to. The screen can open pictures and compare a
    version with now by itself; to go back it asks you in the chat, so confirm with the user
    as usual. Hosts without screens get the same data as text: summarize it in a few lines."""
    return timeline.timeline(path, limit)


def project_picture(path: str, version: str = "HEAD", file: str = "") -> Image:
    """The picture saved with a version (of `file`, or its first picture), e.g. to show the user
    what the drawing looked like then. version: id, option, approval or HEAD~N."""
    return png(pictures.picture_bytes(path, version, file))


# ------------------------------------------------------------------ saving a version
def project_save(path: str, message: str, files: list[str] | None = None, start_project: str = "") -> dict:
    """Save a version of the project: all changes, or only `files` (relative to the project folder).
    message: short, in the user's language, says what changed ("stairs moved to the north wall").
    Only after the user said yes. start_project=<name> first starts tracking the folder as a project
    when it isn't one yet (the user chose the name)."""
    if not message.strip():
        raise BridgeError("A version needs a short message saying what changed. Propose one to the user.")
    _before_writing("save", path, f"{message}\nfiles: {files or 'all'}\nstart_project: {start_project}")
    root = project.find_project(path)
    name = start_project.strip()
    if root is None:
        return _start_project(path, message, files, name)
    if name:
        raise BridgeError(
            f"This folder is already part of the project '{project.status(path)['project']}' "
            f"(folder: {root}), so its versions are kept there and a project can't start inside it. "
            "Tell the user, and save the version in that project (call again without start_project) "
            "only if they agree."
        )
    return _save_version(root, path, message, files)


def _start_project(path: str, message: str, files: list[str] | None, name: str) -> dict:
    """Start tracking the folder, then save its first version."""
    if not name:
        raise BridgeError(
            "This folder isn't a tracked project yet. Ask the user in one line whether to start keeping "
            "versions of it and what to call the project, then call again with start_project=<name>."
        )
    folder = _tracked_folder(path)
    started = project.init(folder, name)
    root = started.get("root", folder)
    apps = sync.save_documents(root, files)
    try:
        saved = project.commit(path, message, files)
    except project.ProjectError as e:
        return {"started": started, "saved": None, "apps": apps,
                "note": f"The project was started, but no version was saved yet: {e}"}
    return {"started": started, "saved": saved, "apps": apps, "pictures": _pictures_for(root, saved)}


def _save_version(root: str, path: str, message: str, files: list[str] | None) -> dict:
    apps = sync.save_documents(root, files)
    saved = project.commit(path, message, files)
    out = {**saved, "apps": apps, "pictures": _pictures_for(root, saved)}
    compacted = _compact_when_needed(path)
    return {**out, "compacted": compacted} if compacted else out


def _pictures_for(root: str, saved: dict) -> dict:
    """Pictures of the open documents that changed in a just-saved version (never fails the save)."""
    changed = sorted(set(saved.get("added", [])) | set(saved.get("changed", [])))
    try:
        return pictures.capture_for_version(root, saved["id"], changed)
    except Exception as e:  # noqa: BLE001 - the version is saved; a picture is a bonus
        activity.error("project", "pictures", e)
        return {"pictures": [], "skipped": [{"file": f, "reason": str(e)} for f in changed]}


def _compact_when_needed(path: str) -> dict | None:
    """Make the history smaller now and then. None: not needed, or it can wait for next time."""
    try:
        return storage_pack.maybe_compact(path)
    except Exception as e:  # noqa: BLE001 - the version is saved, and that is what counts
        activity.error("project", "compact", e)
        return None


# ------------------------------------------------------------------ going back, options and approvals
# What an action can't do without: (argument, what it is for).
_NEEDS = {
    "restore": ("version", "which version to go back to"),
    "undo_version": ("version", "which saved version to undo"),
    "new_option": ("name", "a name for the new option"),
    "switch_option": ("name", "the name of the option to switch to"),
    "delete_option": ("name", "the name of the option to delete"),
    "approve": ("name", "a name for the approval, e.g. \"client approved 3 Dec\""),
    "tidy": ("version", "the token from action='plan_tidy' (ask the user first)"),
}

# Actions that write or delete project files on disk (open documents must be saved, then reloaded).
_CHANGES_FILES = {"restore", "undo_version", "switch_option", "new_option", "put_aside", "bring_back",
                  "undo_last"}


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
    If unsaved changes are in the way the tool refuses: offer to save a version first, or call again
    with put_aside=true (restore, undo_version, switch_option)."""
    _check_needs(action, version, name)
    actions: dict[str, Callable[[], dict]] = {
        "restore": lambda: project.restore(path, version, files, put_aside),
        "undo_version": lambda: project.revert(path, version, put_aside),
        "new_option": lambda: project.create_branch(path, name, from_ref=version),
        "switch_option": lambda: project.switch(path, name, put_aside),
        "delete_option": lambda: project.delete_branch(path, name),
        "approve": lambda: project.tag(path, name, ref=version, message=message),
        "put_aside": lambda: project.stash_save(path, message),
        "bring_back": lambda: project.stash_pop(path, _put_aside_number(version)),
        "undo_last": lambda: project.undo_last_operation(path),
        "plan_tidy": lambda: storage_thin.plan_thin(path),
        "tidy": lambda: _tidy(path, version),
    }
    _before_writing(action, path, f"version: {version}  name: {name}  files: {files or 'all'}  "
                                  f"put_aside: {put_aside}\n{message}")
    if action not in actions:
        raise _unknown("action ", action, VersionAction)
    root = project.find_project(path)
    if root is None or action not in _CHANGES_FILES:
        return actions[action]()
    return _change_files(root, path, actions[action], put_aside)


def _check_needs(action: str, version: str, name: str) -> None:
    """Refuse an action whose argument is missing or wrong, before anything is written down."""
    argument, meaning = _NEEDS.get(action, ("", ""))
    given = {"version": version, "name": name}
    if argument and not given[argument].strip():
        raise BridgeError(f"{action} needs {argument}: {meaning}.")
    if action == "bring_back":
        _put_aside_number(version)


def _put_aside_number(version: str) -> int:
    try:
        return int(version or 0)
    except ValueError:
        raise BridgeError("bring_back takes the number of the put-aside set in version (0 = newest); "
                          "see project_history(show='put_aside').") from None


def _tidy(path: str, token: str) -> dict:
    done = storage_thin.apply_thin(path, token)
    return {**done, "compacted": storage_pack.compact(path)}


def _change_files(root: str, path: str, run: Callable[[], dict], put_aside: bool) -> dict:
    """Run an action that changes files on disk, without losing work in an app or leaving old files open."""
    # files put aside on the way go back to the last version on disk: reload them too
    aside = _unsaved_files(path) if put_aside else []
    _refuse_unsaved_documents(root)
    result = run()
    touched = sorted(set(_files_touched(result)) | set(aside))
    if touched:
        return {**result, "apps": sync.reload_documents(root, touched)}
    return result


def _unsaved_files(path: str) -> list[str]:
    """The project's files that differ from its last version."""
    status = project.status(path)
    return [f for key in ("added", "changed", "deleted") for f in status.get(key, [])]


def _refuse_unsaved_documents(root: str) -> None:
    unsaved = sync.unsaved_documents(root)
    if unsaved:
        raise BridgeError(
            f"Open in an app with unsaved changes: {_names(unsaved)}. Those changes would be lost. Ask the user "
            "to save the document (or say how to keep it), save a version if they want, then try again."
        )


def _files_touched(result: dict) -> list[str]:
    """Files an engine result says were written or deleted on disk."""
    out: set[str] = set()
    for key in ("restored", "deleted", "written", "files_changed", "files"):
        value = result.get(key)
        if isinstance(value, list):
            out.update(f for f in value if isinstance(f, str))
    stashed = result.get("put_aside")
    if isinstance(stashed, dict):
        out.update(f for f in stashed.get("files", []) if isinstance(f, str))
    commit = result.get("commit")
    if isinstance(commit, dict):
        for key in ("added", "changed", "deleted"):
            out.update(commit.get(key, []))
    return sorted(out)


# ------------------------------------------------------------------ arranging the project folder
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
    if action not in ("apply", "undo"):
        raise _unknown("action ", action, FolderAction)
    if not plan_id.strip():
        raise BridgeError(f"{action} needs plan_id: the id from action='plan'.")
    _before_writing(f"folder_{action}", path, f"plan: {plan_id}")
    return folders.undo_plan(plan_id) if action == "undo" else _apply_plan(plan_id)


def _apply_plan(plan_id: str) -> dict:
    """Move and copy the planned files, unless one of them has unsaved changes in an app."""
    plan = folders.load_plan(plan_id)
    planned = {*plan["move"], *(c["file"] for c in plan["copy"])}
    unsaved = [d for d in sync.unsaved_documents(plan["source"]) if d["path"] in planned]
    if unsaved:
        raise BridgeError(f"Open in an app with unsaved changes: {_names(unsaved)}. Ask the user to save and "
                          "close them first, then apply the plan.")
    return folders.apply_plan(plan_id)
