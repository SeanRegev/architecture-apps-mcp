"""Versions: a snapshot of the file after every change Claude makes, like commits in git.

Snapshots live next to the file, so they travel with the project:

    Villa/plans/ground.dwg
    Villa/plans/.archapps-versions/ground.dwg/
        index.json                      what each version is
        v0000_20261116-153000.dwg       the file as the user saved it, before Claude's first change
        v0001_20261116-153210.dwg       after "added the standard layers"
        ...

How a snapshot is taken depends on what the app can do without touching the open document:
- Rhino writes a copy of the model, AutoCAD writes the whole drawing to a new file (WBLOCK *),
  InDesign saves a copy, Photoshop saves a PSD copy: these hold the current state, saved or not.
- Revit and Illustrator can't save a copy without switching the open document to it, so their
  snapshots copy the saved file on disk (a new version appears when the user saves).
Restoring never overwrites anything: the version is copied to a new file next to the original.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Callable

from .util import BridgeError

FOLDER = ".archapps-versions"
ORIGINAL_LABEL = "as you saved it, before Claude's first change"
LIVE_COPY = {"rhino", "autocad", "indesign", "photoshop"}  # snapshot the open document itself
EXT = {"rhino": ".3dm", "autocad": ".dwg", "indesign": ".indd", "photoshop": ".psd"}


def enabled() -> bool:
    return os.environ.get("ARCH_APPS_VERSIONS", "").strip().lower() not in ("0", "false", "no")


def max_versions() -> int:
    try:
        return max(5, int(os.environ.get("ARCH_APPS_MAX_VERSIONS", "50")))
    except ValueError:
        return 50


def folder_for(document: str) -> Path:
    p = Path(document).expanduser()
    return p.parent / FOLDER / p.name


def _index_path(document: str) -> Path:
    return folder_for(document) / "index.json"


def load_index(document: str) -> list[dict]:
    try:
        data = json.loads(_index_path(document).read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (FileNotFoundError, ValueError):
        return []


def _save_index(document: str, items: list[dict]) -> None:
    path = _index_path(document)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _sha1(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _new_name(items: list[dict], ext: str) -> tuple[int, str]:
    n = (max((i["n"] for i in items), default=-1)) + 1
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    return n, f"v{n:04d}_{stamp}{ext}"


def _add(document: str, n: int, file: Path, label: str, app: str, kind: str, change_id: str | None) -> dict:
    items = load_index(document)
    entry = {
        "n": n,
        "time": _dt.datetime.now().isoformat(timespec="seconds"),
        "label": label,
        "app": app,
        "kind": kind,
        "change_id": change_id,
        "file": file.name,
        "size_bytes": file.stat().st_size,
        "sha1": _sha1(file),
    }
    if items and items[-1].get("sha1") == entry["sha1"]:
        file.unlink()  # nothing changed since the last version
        return dict(items[-1], status="unchanged since this version")
    items.append(entry)
    _prune(document, items)
    _save_index(document, items)
    return dict(entry, path=str(file), status="saved")


def _prune(document: str, items: list[dict]) -> None:
    """Keep the original (v0000) and the newest versions; remove the oldest in between."""
    limit = max_versions()
    while len(items) > limit:
        victim = next((i for i in items if i["n"] != 0), None)
        if victim is None:
            break
        items.remove(victim)
        for name in (victim["file"], victim.get("picture")):
            if name:
                try:
                    (folder_for(document) / name).unlink()
                except OSError:
                    pass


# ------------------------------------------------------------------ taking snapshots
def _attach(document: str, n: int, app: str) -> list[str]:
    """Store a content summary and a picture of what is open now with version n."""
    from . import compare
    if not app:
        return []
    summary, picture, notes = compare.describe_open_document(app)
    items = load_index(document)
    entry = next((i for i in items if i["n"] == n), None)
    if entry is None:
        return notes
    if summary is not None:
        entry["summary"] = summary
    if picture:
        name = f"v{n:04d}.png"
        (folder_for(document) / name).write_bytes(picture)
        entry["picture"] = name
    _save_index(document, items)
    return notes


def ensure_original(document: str, app: str = "") -> str:
    """Version 0: the saved file as it was before Claude's first change. Returns its path.
    With app, also keeps a summary and a picture of what is open now (before the change)."""
    items = load_index(document)
    first = next((i for i in items if i["n"] == 0), None)
    folder = folder_for(document)
    if first and (folder / first["file"]).is_file():
        return str(folder / first["file"])
    folder.mkdir(parents=True, exist_ok=True)
    src = Path(document).expanduser()
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    dst = folder / f"v0000_{stamp}{src.suffix}"
    shutil.copy2(src, dst)
    entry = {
        "n": 0, "time": _dt.datetime.now().isoformat(timespec="seconds"), "label": ORIGINAL_LABEL,
        "app": "", "kind": "saved file", "change_id": None, "file": dst.name,
        "size_bytes": dst.stat().st_size, "sha1": _sha1(dst),
    }
    _save_index(document, [entry] + [i for i in items if i["n"] != 0])
    _attach(document, 0, app)
    return str(dst)


def _lisp_str(path: Path) -> str:
    return '"' + str(path).replace("\\", "/").replace('"', '\\"') + '"'


def _js_str(path: Path) -> str:
    return json.dumps(str(path).replace("\\", "/"))


def _snap_rhino(path: Path) -> None:
    from . import rhino
    code = (
        "import Rhino\n"
        "opt = Rhino.FileIO.FileWriteOptions()\n"
        "opt.SuppressAllInput = True\n"
        "try:\n    opt.UpdateDocumentPath = False\nexcept Exception:\n    pass\n"
        f"result = doc.Write3dmFile({json.dumps(str(path), ensure_ascii=False)}, opt)\n"
    )
    out = rhino.call("python", timeout=300, code=code)
    if out.get("result") is False:
        raise BridgeError("Rhino couldn't write the version file.")


def _snap_autocad(path: Path) -> None:
    from . import autocad
    # -WBLOCK with * writes the whole drawing to a new file and leaves the open drawing as it is.
    autocad.run_lisp(f'(command "_.-WBLOCK" {_lisp_str(path)} "*") T', timeout=300)


def _snap_indesign(path: Path) -> None:
    from . import adobe
    adobe.run_jsx("indesign", f"app.activeDocument.saveACopy(new File({_js_str(path)})); return true;", 300)


def _snap_photoshop(path: Path) -> None:
    from . import adobe
    adobe.run_jsx(
        "photoshop",
        "var o = new PhotoshopSaveOptions(); o.layers = true;"
        f"app.activeDocument.saveAs(new File({_js_str(path)}), o, true, Extension.LOWERCASE); return true;",
        300,
    )


SNAPSHOTTERS: dict[str, Callable[[Path], None]] = {
    "rhino": _snap_rhino, "autocad": _snap_autocad,
    "indesign": _snap_indesign, "photoshop": _snap_photoshop,
}


def snapshot(app: str, document: str, label: str, change_id: str | None = None) -> dict:
    """Save a new version of document (the open file in app)."""
    if not document:
        return {"status": "skipped", "note": "the file has never been saved, so it has no place to keep versions"}
    ensure_original(document)
    items = load_index(document)
    folder = folder_for(document)
    if app in LIVE_COPY:
        n, name = _new_name(items, EXT[app])
        target = folder / name
        SNAPSHOTTERS[app](target)
        if not target.is_file():
            # Some apps add their own extension or take a moment; look for what was written.
            cands = sorted(folder.glob(target.stem + "*"))
            if not cands:
                raise BridgeError(f"The app didn't write the version file {target.name}.")
            target = cands[-1]
        return _with_extras(document, app, _add(document, n, target, label, app, "open document", change_id))
    n, name = _new_name(items, Path(document).suffix)
    target = folder / name
    shutil.copy2(Path(document).expanduser(), target)
    out = _with_extras(document, app, _add(document, n, target, label, app, "saved file", change_id))
    if out["status"] == "unchanged since this version":
        out["note"] = (f"{app.capitalize()} keeps versions of the saved file: save the file in the app, "
                       "then a new version can be kept.")
    return out


def _with_extras(document: str, app: str, out: dict) -> dict:
    if out.get("status") == "saved":
        notes = _attach(document, out["n"], app)
        if notes:
            out["note"] = "; ".join(notes)
    return out


def safe_snapshot(app: str, document: str | None, label: str, change_id: str | None = None) -> dict:
    """snapshot() that never lets a versioning problem break the change itself."""
    if not enabled():
        return {"status": "off", "note": "versions are switched off in the extension's settings"}
    try:
        return snapshot(app, document or "", label, change_id)
    except Exception as e:
        return {"status": "failed", "note": f"the version couldn't be saved ({e})"}


# ------------------------------------------------------------------ listing and restoring
def listing(document: str) -> dict:
    doc = Path(document).expanduser()
    items = load_index(str(doc))
    folder = folder_for(str(doc))
    return {
        "file": str(doc),
        "versions_folder": str(folder),
        "versions": [
            {k: i.get(k) for k in ("n", "time", "label", "app", "kind", "size_bytes")}
            | {"available": (folder / i["file"]).is_file(), "has_picture": bool(i.get("picture"))}
            for i in reversed(items)
        ],
    }


def restore(document: str, n: int) -> dict:
    """Copy version n to a new file next to the original (the original is not touched)."""
    doc = Path(document).expanduser()
    items = load_index(str(doc))
    item = next((i for i in items if i["n"] == int(n)), None)
    if not item:
        have = ", ".join(str(i["n"]) for i in items) or "none"
        raise BridgeError(f"There is no version {n} of {doc.name}. Versions kept: {have}.")
    src = folder_for(str(doc)) / item["file"]
    if not src.is_file():
        raise BridgeError(f"The file for version {n} is missing from {src.parent}.")
    ext = src.suffix
    dst = doc.with_name(f"{doc.stem}_v{int(n):04d}{ext}")
    k = 2
    while dst.exists():
        dst = doc.with_name(f"{doc.stem}_v{int(n):04d}-{k}{ext}")
        k += 1
    shutil.copy2(src, dst)
    return {"restored_to": str(dst), "version": {k2: item.get(k2) for k2 in ("n", "time", "label")},
            "original_untouched": str(doc)}
