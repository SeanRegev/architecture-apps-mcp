"""A small picture with every version (Phase 2, mission 2C).

When a version is saved, each document that is open in an app, belongs to the project, changed
in that version AND is the app's active document (a capture shows what is on screen) gets a picture,
taken by the app's connector: picture(PICTURE_SIZE).
Pictures are about PICTURE_SIZE px on the long side (the app is asked for that size; what it gives is
kept as is, there is no image library to resize it). They are stored inside the project's `.archgit`
folder (never as loose files in the project), keyed by the full commit id, with a small JSON index.
A failed or impossible capture is skipped and reported, never an error: the version is already saved.
Pictures are never deleted by undo (a version that is undone simply isn't shown any more).

CONTRACT. `path` = any file/folder inside the project (like project.py). `ref` = any version name
project.py accepts (id prefix, option, approval, HEAD, HEAD~N). Files relative, forward slashes.

A capture shows the app's ACTIVE document, so a picture is only taken of a file that is the active
document of its app right now (the connector's active_document()). Nothing about the user's view
changes (no zoom).

Storage: <root>/.archgit/pictures/<full commit id>/<n>.png plus index.json there:
  [{"file", "app", "png": "<n>.png", "width", "height"}]
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from ..connectors import registry
from ..connectors.base import AppConnector
from ..core import activity
from ..core.errors import BridgeError
from . import project, sync
from .project import ProjectError

PICTURE_SIZE = 800

_DIR = "pictures"
_INDEX = "index.json"
_PNG_SIG = b"\x89PNG\r\n\x1a\n"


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


# ------------------------------------------------------------------ taking one picture

class _NoPicture(Exception):
    """This app can't give a picture of the file; the message is the plain reason."""


def _why(connector: AppConnector, action: str, e: Exception) -> str:
    """The error in words. One that nobody planned for is also written to the activity log."""
    if not isinstance(e, BridgeError):
        activity.error(connector.name, action, e)
    return str(e)


ASK_PATIENTLY = 60.0  # seconds: an app can still be busy right after saving a big model


class _ActiveDocuments:
    """Which document each app has in front. Every app is asked once, also when it can't answer."""

    def __init__(self) -> None:
        self._known: dict[str, str | _NoPicture] = {}

    def of(self, connector: AppConnector) -> str:
        """Full path, "" when there is none or it was never saved. _NoPicture: the app can't say."""
        if connector.name not in self._known:
            self._known[connector.name] = self._ask(connector)
        answer = self._known[connector.name]
        if isinstance(answer, _NoPicture):
            raise answer
        return answer

    @staticmethod
    def _ask(connector: AppConnector) -> str | _NoPicture:
        try:
            return connector.active_document(ASK_PATIENTLY) or ""
        except Exception as e:  # noqa: BLE001 - never fail: the version is already saved
            why = _why(connector, "active document", e)
            return _NoPicture(f"{connector.label} couldn't be asked which document is active: {why}")


def _take(connector: AppConnector, file: Path, active: _ActiveDocuments) -> tuple[bytes, tuple[int, int]]:
    """(PNG, its size) of `file`, which is open in the app. _NoPicture when that isn't possible."""
    front = active.of(connector)
    if not front or not _same_file(front, str(file)):
        raise _NoPicture(f"not the active document in {connector.label}")
    try:
        data = connector.picture(PICTURE_SIZE)
    except Exception as e:  # noqa: BLE001 - never fail: the version is already saved
        why = _why(connector, "picture", e)
        raise _NoPicture(f"{connector.label} couldn't take the picture: {why}") from e
    size = _png_size(data)
    if size is None:
        raise _NoPicture(f"{connector.label} didn't give a PNG picture")
    return bytes(data), size


def _store(folder: Path, rel: str, app: str, data: bytes, size: tuple[int, int]) -> None:
    """Write the picture and its line in the index; it replaces an earlier one of the same file."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        index = [e for e in _read_index(folder) if e.get("file") != rel]
        used = {e.get("png") for e in index}
        n = 1
        while f"{n}.png" in used or (folder / f"{n}.png").exists():
            n += 1
        _write(folder / f"{n}.png", data)
        index.append({"file": rel, "app": app, "png": f"{n}.png", "width": size[0], "height": size[1]})
        _write(folder / _INDEX, json.dumps(index, indent=1).encode("utf-8"))
    except OSError as e:
        raise _NoPicture(f"the picture couldn't be stored: {e}") from e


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
        docs = sync.open_documents(root)["documents"]
    except Exception as e:  # noqa: BLE001 - never fail: the version is already saved
        activity.error("project", "pictures", e)
        reason = f"couldn't find out which files are open in the apps ({e})"
        return {"pictures": made, "skipped": [{"file": f, "reason": reason} for f in wanted]}
    open_in: dict[str, list[AppConnector]] = {}
    for d in docs:
        open_in.setdefault(d["path"], []).append(registry.get(d["app"]))

    active = _ActiveDocuments()
    folder = _folder(root, commit_id)
    for rel in wanted:
        reasons = [] if rel in open_in else ["not open in an app"]
        for connector in open_in.get(rel, []):
            try:
                _store(folder, rel, connector.name, *_take(connector, Path(root) / rel, active))
            except _NoPicture as e:
                reasons.append(str(e))
                continue
            made.append({"file": rel, "app": connector.name})
            break
        else:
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
