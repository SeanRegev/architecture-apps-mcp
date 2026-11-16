"""The safety net around every change: an automatic backup, a change journal, and undo.

- Before the first change to a saved file in a session, the file is copied next to itself
  (name_backup-YYYYMMDD-HHMMSS.ext). Later changes to the same file reuse that backup.
- Every change is written to ~/ArchApps/logs/changes.jsonl: when, which app, which document,
  what was run, and how to undo it.
- undo() reverses the last change with the app's own undo where that is reliable (Rhino; AutoCAD
  on Windows, through an undo mark set before each change) and otherwise says exactly how.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import uuid
from pathlib import Path
from typing import Callable

from . import util, versions
from .util import BridgeError

ADOBE = ("illustrator", "indesign", "photoshop")
LABELS = {"autocad": "AutoCAD", "rhino": "Rhino", "revit": "Revit",
          "illustrator": "Illustrator", "indesign": "InDesign", "photoshop": "Photoshop"}

_BACKED_UP: dict[str, str] = {}  # document path -> backup made in this session
_SESSION_IDS: set[str] = set()   # changes made by this server process (safe to undo automatically)


def auto_backup_enabled() -> bool:
    return os.environ.get("ARCH_APPS_AUTO_BACKUP", "").strip().lower() not in ("0", "false", "no")


def journal_file() -> Path:
    return util.home("logs") / "changes.jsonl"


# ------------------------------------------------------------------ which file is open
def _autocad_path() -> str:
    from . import autocad
    return autocad.info().get("path", "")


def _rhino_path() -> str:
    from . import rhino
    return rhino.call("info", timeout=20).get("path", "")


def _revit_path() -> str:
    from . import revit
    return revit.call("info").get("path", "")


def _adobe_path(app: str) -> Callable[[], str]:
    def get() -> str:
        from . import adobe
        return (adobe.info(app) or {}).get("path", "")
    return get


PATH_GETTERS: dict[str, Callable[[], str]] = {
    "autocad": _autocad_path, "rhino": _rhino_path, "revit": _revit_path,
    **{a: _adobe_path(a) for a in ADOBE},
}


def document_path(app: str) -> tuple[str | None, str]:
    """The saved file behind the app's active document, or None and the reason."""
    try:
        raw = PATH_GETTERS[app]() or ""
    except Exception as e:  # never let the safety net block the work itself
        return None, f"couldn't read which file is open ({e})"
    if not raw or raw.startswith("("):
        return None, "the document hasn't been saved yet, so there is no file to back up"
    p = Path(raw).expanduser()
    if not p.is_file():
        return None, "the document hasn't been saved yet, so there is no file to back up"
    return str(p), ""


# ------------------------------------------------------------------ before / after a change
def before_change(app: str) -> dict:
    path, why = document_path(app)
    pre = {"app": app, "document": path, "backup": None, "backup_note": why}
    if not path:
        return pre
    if not auto_backup_enabled():
        pre["backup_note"] = "automatic backups are switched off in the extension's settings"
        return pre
    if path in _BACKED_UP and Path(_BACKED_UP[path]).is_file():
        pre["backup"] = _BACKED_UP[path]
        pre["backup_note"] = "backed up before the first change in this session"
        return pre
    try:
        if versions.enabled():  # version 0 in the versions folder is the backup
            pre["backup"] = versions.ensure_original(path, app)
        else:
            pre["backup"] = util.backup_file(path)["backup"]
        _BACKED_UP[path] = pre["backup"]
        pre["backup_note"] = "new backup made before this change"
    except Exception as e:
        pre["backup_note"] = f"the backup failed ({e}); tell the user before changing more"
    return pre


def _summary(text: str, limit: int = 160) -> str:
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    first = lines[0] if lines else ""
    more = f" (+{len(lines) - 1} more lines)" if len(lines) > 1 else ""
    return (first[:limit] + ("…" if len(first) > limit else "")) + more


def _append(entry: dict) -> None:
    try:
        with open(journal_file(), "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def record(pre: dict, tool: str, what: str, undo: str, undo_hint: str = "", label: str = "") -> dict:
    """Write one change to the journal. undo: 'autocad-mark', 'rhino-undo' or 'manual'."""
    entry = {
        "id": uuid.uuid4().hex[:8],
        "time": _dt.datetime.now().isoformat(timespec="seconds"),
        "type": "change",
        "app": pre["app"],
        "tool": tool,
        "document": pre.get("document"),
        "backup": pre.get("backup"),
        "what": _summary(what),
        "label": (label or "").strip()[:200],
        "undo": undo,
        "undo_hint": undo_hint,
    }
    _SESSION_IDS.add(entry["id"])
    _append(entry)
    return entry


def safety_note(pre: dict, entry: dict, version: dict | None = None) -> dict:
    note = {"change_id": entry["id"], "backup": pre.get("backup"), "backup_note": pre.get("backup_note")}
    if version is not None:
        note["version"] = {k: version[k] for k in ("n", "status", "note") if k in version}
    return note


# ------------------------------------------------------------------ reading the journal
def _entries() -> list[dict]:
    try:
        lines = journal_file().read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def recent(limit: int = 20, app: str = "") -> list[dict]:
    entries = _entries()
    undone = {e.get("of") for e in entries if e.get("type") == "undo"}
    changes = [dict(e, undone=e["id"] in undone) for e in entries if e.get("type") == "change"]
    if app:
        changes = [e for e in changes if e.get("app") == app]
    return list(reversed(changes))[: max(1, min(int(limit), 200))]


def last_undoable(app: str = "") -> dict | None:
    for e in recent(200, app):
        if not e["undone"]:
            return e
    return None


# ------------------------------------------------------------------ undo
def manual_hint(app: str) -> str:
    label = LABELS.get(app, app)
    if app == "revit":
        return "In Revit press Ctrl+Z once: each Claude change is one undo step."
    if app == "autocad":
        return ("In AutoCAD type U and press Enter (or Ctrl/Cmd+Z), once for each command in the change. "
                "On a Mac, end live mode first.")
    if app == "rhino":
        return "In Rhino press Ctrl/Cmd+Z once: each Claude change is one undo step."
    return f"In {label} press Ctrl/Cmd+Z; a script can take several undo steps, so check the result."


def _versions_hint(entry: dict) -> str:
    if entry.get("document") and versions.load_index(entry["document"]):
        return (" Or go back to an earlier version of the file: versions_list shows them and "
                "restore_version opens one as a new file.")
    return ""


def _mark_undone(entry: dict, how: str) -> None:
    _append({"id": uuid.uuid4().hex[:8], "time": _dt.datetime.now().isoformat(timespec="seconds"),
             "type": "undo", "of": entry["id"], "app": entry["app"], "how": how})
    util.log(entry["app"], "undo_last_change", f"{how}: change {entry['id']}: {entry['what']}")


def undo(app: str = "", user_already_undid: bool = False) -> dict:
    """Reverse the last change that hasn't been undone (in one app, or the latest overall).
    user_already_undid only marks it as undone in the journal (after the user pressed Ctrl+Z)."""
    entry = last_undoable(app)
    if not entry:
        raise BridgeError("There is no change by Claude to undo" + (f" in {LABELS.get(app, app)}." if app else "."))
    if user_already_undid:
        _mark_undone(entry, "marked as undone by the user")
        return {"change": entry, "status": "marked as undone in the change history"}
    a = entry["app"]
    util.guard(a, "", False)
    # Undo with the app's own undo only for the newest change in that app, made in this session.
    newest = last_undoable(a)
    automatic = entry["id"] in _SESSION_IDS and newest is not None and newest["id"] == entry["id"]
    out = {"change": entry, "backup": entry.get("backup")}
    if automatic and entry.get("undo") == "rhino-undo":
        from . import rhino
        rhino.call("command", command="_Undo")
        out["status"] = "undone in Rhino"
    elif automatic and entry.get("undo") == "autocad-mark":
        from . import autocad
        autocad.undo_to_mark()
        out["status"] = "undone in AutoCAD (back to the mark set before the change)"
    else:
        out["status"] = "can't be undone automatically"
        out["how"] = entry.get("undo_hint") or manual_hint(a)
        if entry.get("backup"):
            out["how"] += f" The file as it was before Claude's first change is saved as {entry['backup']}."
        out["how"] += _versions_hint(entry)
        out["then"] = "After the user has undone it, call again with user_already_undid=true."
        return out
    _mark_undone(entry, "undone")
    return out
