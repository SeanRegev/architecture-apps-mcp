"""A small picture with every version (Phase 2, mission 2C).

When a version is saved, each document that is open in an app, belongs to the project, changed
in that version AND is the app's active document (a capture shows what is on screen) gets a picture taken with the app's existing capture code:
  rhino.call("capture", width=..., height=...)  -> {"path": png}
  autocad.capture(zoom_extents=False) -> png bytes   (Mac needs live mode; skip when off)
  revit.call("capture", {"view": "", "size": ...})  (see server.revit_capture_view for the shape)
  adobe.capture(app, "", max_size) -> (png bytes, info)
Pictures are about PICTURE_SIZE px on the long side (ask the app for that size; AutoCAD returns its
own size, keep it as is; no new image library). They are stored inside the project's `.archgit`
folder (never as loose files in the project), keyed by the full commit id, with a small JSON index.
A failed or impossible capture is skipped and reported, never an error: the version is already saved.
Pictures are never deleted by undo (a version that is undone simply isn't shown any more).

CONTRACT. `path` = any file/folder inside the project (like project.py). `ref` = any version name
project.py accepts (id prefix, option, approval, HEAD, HEAD~N). Files relative, forward slashes.

A capture shows the app's ACTIVE document, so a picture is only taken of a file that is the active
document of its app right now (checked with the app's info call: Rhino/Revit/AutoCAD "path",
Adobe activeDocument.fullName). Nothing about the user's view changes (no zoom).

Storage: <root>/.archgit/pictures/<full commit id>/<n>.png plus index.json there:
  [{"file", "app", "png": "<n>.png", "width", "height"}]

PHASE 6a (owner's request: "only the drawing, not the extra stuff"): for every changed drawing of
the version whose contents can be read (drawing_compare kinds rhino, dxf, and dwg with a hidden
copy - the copy is made right after the commit, so capture runs after dwg_copies.make_copies),
the picture is compare_picture.render_drawing of the file's contents in that version - no app
needed, not only the active document. Only files that can't be read that way fall back to the app
capture, and the app capture must show the drawing area only (AutoCAD: the drawing's extents,
no ribbon, palettes or command line; Rhino: the viewport only). Index entries get
"source": "drawing" | "app".
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from . import adobe, apps_sync, autocad, project, revit, rhino, util
from .project import ProjectError

PICTURE_SIZE = 800

_DIR = "pictures"
_INDEX = "index.json"
_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_LABELS = {"rhino": "Rhino", "autocad": "AutoCAD", "revit": "Revit", "illustrator": "Illustrator",
           "indesign": "InDesign", "photoshop": "Photoshop"}
_ADOBE = ("illustrator", "indesign", "photoshop")


# ------------------------------------------------------------------ small helpers

def _png_size(data: bytes) -> tuple[int, int] | None:
    """(width, height) from a PNG's IHDR header, or None if `data` isn't a PNG."""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 24 or data[:8] != _PNG_SIG \
            or data[12:16] != b"IHDR":
        return None
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def _same_file(a: str, b: str) -> bool:
    def norm(p: str) -> str:
        return os.path.normcase(os.path.realpath(os.path.expanduser(p)))
    return norm(a) == norm(b)


def _folder(root: str, commit_id: str) -> Path:
    return Path(root) / project.REPO_DIR / _DIR / commit_id


def _read_index(folder: Path) -> list[dict]:
    try:
        data = json.loads((folder / _INDEX).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [e for e in data if isinstance(e, dict)] if isinstance(data, list) else []


def _write(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _rel(f: str) -> str:
    parts = [x for x in str(f).strip().replace("\\", "/").split("/") if x not in ("", ".")]
    return "/".join(parts)


# ------------------------------------------------------------------ per app

def _active_path(app: str) -> str:
    """Full path of the active document of `app` ("" when it has none or was never saved)."""
    if app == "rhino":
        return str(rhino.call("info", timeout=20).get("path") or "")
    if app == "autocad":
        if not autocad.IS_WIN and not autocad.mac.is_live():
            raise util.BridgeError("AutoCAD on a Mac needs live mode for a picture (live mode is off)")
        return str(autocad.info().get("path") or "")
    if app == "revit":
        return str(revit.call("info").get("path") or "")
    if app in _ADOBE:
        return str(adobe.info(app).get("path") or "")
    raise util.BridgeError(f"no pictures for {app}")


def _capture(app: str) -> bytes:
    """PNG bytes of the active document of `app`, about PICTURE_SIZE px on the long side."""
    if app == "rhino":
        data = rhino.call("capture", timeout=60, width=PICTURE_SIZE, height=PICTURE_SIZE * 3 // 4,
                          zoom_extents=False)
        return util.take_image(data["path"], prefix_fallback=False)
    if app == "autocad":
        return autocad.capture(False)
    if app == "revit":
        data = revit.call("capture", {"view": "", "size": PICTURE_SIZE}, timeout=180)
        return util.take_image(data["path"])
    data, _ = adobe.capture(app, "", PICTURE_SIZE)
    return data


# ------------------------------------------------------------------ the contract

def capture_for_version(root: str, commit_id: str, files: list[str]) -> dict:
    """Take and store pictures for version `commit_id` of the project at `root`, for those of
    `files` (the files that changed in it) that are open in an app right now.
    -> {"pictures": [{"file", "app"}], "skipped": [{"file", "reason"}]}"""
    made: list[dict] = []
    skipped: list[dict] = []
    wanted = sorted({_rel(f) for f in files or [] if _rel(f)})
    if not wanted:
        return {"pictures": made, "skipped": skipped}
    try:
        docs = apps_sync.open_documents(root).get("documents") or []
    except Exception as e:  # noqa: BLE001 - never fail: the version is already saved
        reason = f"couldn't find out which files are open in the apps ({e})"
        return {"pictures": made, "skipped": [{"file": f, "reason": reason} for f in wanted]}
    open_in: dict[str, list[str]] = {}
    for d in docs:
        if isinstance(d, dict) and d.get("app") in _LABELS and d.get("path"):
            apps = open_in.setdefault(_rel(d["path"]), [])
            if d["app"] not in apps:
                apps.append(d["app"])

    active: dict[str, str | Exception] = {}  # one info call per app
    folder = _folder(root, commit_id)
    index = _read_index(folder)
    for rel in wanted:
        apps = open_in.get(rel)
        if not apps:
            skipped.append({"file": rel, "reason": "not open in an app"})
            continue
        full = str(Path(root) / rel)
        reasons = []
        for app in apps:
            label = _LABELS[app]
            if app not in active:
                try:
                    active[app] = _active_path(app)
                except Exception as e:  # noqa: BLE001
                    active[app] = e
            cur = active[app]
            if isinstance(cur, Exception):
                reasons.append(f"{label} couldn't be asked which document is active: {cur}")
                continue
            if not cur or not _same_file(cur, full):
                reasons.append(f"not the active document in {label}")
                continue
            try:
                data = _capture(app)
            except Exception as e:  # noqa: BLE001
                reasons.append(f"{label} couldn't take the picture: {e}")
                continue
            size = _png_size(data)
            if size is None:
                reasons.append(f"{label} didn't give a PNG picture")
                continue
            try:
                folder.mkdir(parents=True, exist_ok=True)
                index = [e for e in index if e.get("file") != rel]
                used = {e.get("png") for e in index}
                n = 1
                while f"{n}.png" in used or (folder / f"{n}.png").exists():
                    n += 1
                _write(folder / f"{n}.png", bytes(data))
                index.append({"file": rel, "app": app, "png": f"{n}.png",
                              "width": size[0], "height": size[1]})
                _write(folder / _INDEX, json.dumps(index, indent=1).encode("utf-8"))
            except OSError as e:
                reasons.append(f"the picture couldn't be stored: {e}")
                continue
            made.append({"file": rel, "app": app})
            reasons = []
            break
        if reasons:
            skipped.append({"file": rel, "reason": "; ".join(reasons)})
    return {"pictures": made, "skipped": skipped}


def _version(path: str, ref: str) -> tuple[str, str]:
    """(project root, full commit id) for `ref`. ProjectError when it can't be found."""
    root = project.find_project(path)
    entries = project.log(path, limit=1, ref=(ref or "").strip() or "HEAD")
    if root is None or not entries:  # pragma: no cover - log raises first
        raise ProjectError(f"I can't find a version called '{ref}'.")
    return root, entries[0]["id"]


def stored(root: str, commit_id: str) -> list[dict]:
    """Pictures stored for the full commit id `commit_id` of the project at `root`, from the index
    only (no PNG is read). -> [{"file", "app", "png": absolute path, "width", "height"}]"""
    folder = _folder(root, commit_id)
    out = []
    for e in _read_index(folder):
        name = str(e.get("png") or "")
        if not re.fullmatch(r"\d+\.png", name) or not (folder / name).is_file():
            continue
        out.append({"file": e.get("file"), "app": e.get("app"), "png": str(folder / name),
                    "width": e.get("width"), "height": e.get("height")})
    return out


def pictures(path: str, ref: str = "HEAD") -> list[dict]:
    """Pictures stored for a version. -> [{"file", "app", "png": absolute path of the stored PNG,
    "width", "height"}]  ([] when the version has none). Errors: ProjectError for an unknown ref."""
    root, cid = _version(path, ref)
    return stored(root, cid)


def picture_bytes(path: str, ref: str = "HEAD", file: str = "") -> bytes:
    """PNG bytes of one picture of a version (the one for `file`, or the first one).
    Errors: ProjectError when the version has no picture (for that file)."""
    found = pictures(path, ref)
    if file and file.strip():
        want = _rel(file)
        if os.path.isabs(file.strip()):
            root = project.find_project(path) or ""
            try:
                want = Path(file.strip()).resolve().relative_to(Path(root).resolve()).as_posix()
            except ValueError:
                raise ProjectError(f"'{file}' is not inside this project.") from None
        found = [p for p in found if p["file"] == want]
        if not found:
            raise ProjectError(f"This version has no picture of '{want}'.")
    if not found:
        raise ProjectError("This version has no picture.")
    return Path(found[0]["png"]).read_bytes()
