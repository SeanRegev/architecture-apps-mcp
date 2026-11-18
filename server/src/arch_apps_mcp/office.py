"""Office memory: the firm's drawing standards, kept on this computer and read before every task.

Three layers, later ones win:
1. the built-in defaults (office_default.json, shipped with the server),
2. the office's own settings (~/ArchApps/office/standards.json, only what differs),
3. a project file next to the drawing (archapps-standards.json in its folder or a parent).

Layers are merged by name, notes add up, other lists are replaced, dictionaries are merged key by key.
"""
from __future__ import annotations

import copy
import datetime as _dt
import json
from pathlib import Path

from .util import BridgeError, home

DEFAULTS_FILE = Path(__file__).resolve().parent / "office_default.json"
PROJECT_FILE = "archapps-standards.json"
_PROJECT_SEARCH_DEPTH = 4  # the drawing's folder and up to three parents


def office_file() -> Path:
    return home("office") / "standards.json"


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise BridgeError(f"The standards file {path} can't be read ({e}). Fix or delete it, then try again.")
    if not isinstance(data, dict):
        raise BridgeError(f"The standards file {path} must hold a JSON object.")
    return data


def _merge_layers(base: list, changes: list, keep_removals: bool = False) -> list:
    """Merge layer entries by name. {"name": X, "remove": true} drops X; when saving changes
    (keep_removals) the marker is kept, so it still drops X from the defaults later."""
    out = [dict(l) for l in base if isinstance(l, dict)]
    index = {l.get("name", "").upper(): i for i, l in enumerate(out)}
    for ch in changes:
        if not isinstance(ch, dict) or not ch.get("name"):
            raise BridgeError("Each layer change needs a name, e.g. {\"name\": \"A-TEXT\", \"color\": 2}.")
        key = ch["name"].upper()
        if key in index:
            cur = out[index[key]]
            replace = ch.get("remove") or cur.get("remove")
            out[index[key]] = dict(ch) if replace else {**cur, **ch}
        else:
            index[key] = len(out)
            out.append(dict(ch))
    if keep_removals:
        return out
    return [l for l in out if not l.get("remove")]


def merge(base: dict, changes: dict, keep_removals: bool = False) -> dict:
    """Deep-merge changes into a copy of base. A value of null removes the key."""
    out = copy.deepcopy(base)
    for k, v in changes.items():
        if v is None:
            out.pop(k, None)
        elif k == "layers" and isinstance(v, list):
            out[k] = _merge_layers(out.get(k, []), v, keep_removals)
        elif k == "notes" and isinstance(v, list):
            out[k] = list(out.get(k, [])) + copy.deepcopy(v)  # project notes add to office notes
        elif isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge(out[k], v, keep_removals)
        else:
            out[k] = copy.deepcopy(v)
    return out


def find_project_file(file_path: str) -> Path | None:
    if not file_path:
        return None
    p = Path(file_path).expanduser()
    folder = p if p.is_dir() else p.parent
    for _ in range(_PROJECT_SEARCH_DEPTH):
        cand = folder / PROJECT_FILE
        if cand.is_file():
            return cand
        if folder.parent == folder:
            break
        folder = folder.parent
    return None


def load(file_path: str = "") -> dict:
    """The standards in force for this computer, and for the project of file_path if given."""
    standards = _read(DEFAULTS_FILE)
    office = _read(office_file())
    sources = ["built-in defaults"]
    if office:
        standards = merge(standards, office)
        sources.append(str(office_file()))
    project = find_project_file(file_path)
    if project:
        standards = merge(standards, _read(project))
        sources.append(str(project))
    return {
        "standards": standards,
        "sources": sources,
        "office_file": str(office_file()),
        "project_file": str(project) if project else None,
    }


def _history_copy(path: Path) -> None:
    if path.is_file():
        stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        hist = home("office/history") / f"{path.stem}-{stamp}.json"
        hist.write_bytes(path.read_bytes())


def _target(scope: str, file_path: str) -> Path:
    if scope == "office":
        return office_file()
    if scope == "project":
        if not file_path:
            raise BridgeError("For project standards, pass the path of the project's drawing (file_path).")
        existing = find_project_file(file_path)
        if existing:
            return existing
        p = Path(file_path).expanduser()
        folder = p if p.is_dir() else p.parent
        if not folder.is_dir():
            raise BridgeError(f"Folder not found: {folder}")
        return folder / PROJECT_FILE
    raise BridgeError("scope must be 'office' or 'project'.")


def update(changes: dict, scope: str = "office", file_path: str = "") -> dict:
    """Save changes to the office (or project) standards. Only what differs from the defaults is stored."""
    if not isinstance(changes, dict) or not changes:
        raise BridgeError("changes must be a non-empty object, e.g. {\"print\": {\"default_scale\": \"1:50\"}}.")
    if "notes" in changes:
        raise BridgeError("Use office_remember to add a note.")
    path = _target(scope, file_path)
    current = _read(path)
    new = merge(current, changes, keep_removals=True)  # the file keeps only the differences
    _history_copy(path)
    path.write_text(json.dumps(new, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"saved_to": str(path), "scope": scope, "now_in_force": load(file_path)["standards"]}


def remember(note: str, scope: str = "office", file_path: str = "") -> dict:
    """Add one short line the office wants Claude to keep in mind."""
    note = (note or "").strip()
    if not note:
        raise BridgeError("The note is empty.")
    if len(note) > 500:
        raise BridgeError("Keep a note under 500 characters; split longer guidance into several notes.")
    path = _target(scope, file_path)
    current = _read(path)
    notes = list(current.get("notes", []))
    if any(n.get("text") == note for n in notes if isinstance(n, dict)):
        return {"saved_to": str(path), "note": note, "status": "already remembered"}
    notes.append({"text": note, "added": _dt.date.today().isoformat()})
    current["notes"] = notes
    _history_copy(path)
    path.write_text(json.dumps(current, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"saved_to": str(path), "note": note, "notes_count": len(notes)}
