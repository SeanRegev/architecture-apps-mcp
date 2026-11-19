"""A small picture with every version (Phase 2, mission 2C).

When a version is saved, each document that is open in an app, belongs to the project and changed
in that version gets a picture taken with the app's existing capture code:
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
"""
from __future__ import annotations

PICTURE_SIZE = 800


def capture_for_version(root: str, commit_id: str, files: list[str]) -> dict:
    """Take and store pictures for version `commit_id` of the project at `root`, for those of
    `files` (the files that changed in it) that are open in an app right now.
    -> {"pictures": [{"file", "app"}], "skipped": [{"file", "reason"}]}"""
    raise NotImplementedError


def pictures(path: str, ref: str = "HEAD") -> list[dict]:
    """Pictures stored for a version. -> [{"file", "app", "png": absolute path of the stored PNG,
    "width", "height"}]  ([] when the version has none). Errors: ProjectError for an unknown ref."""
    raise NotImplementedError


def picture_bytes(path: str, ref: str = "HEAD", file: str = "") -> bytes:
    """PNG bytes of one picture of a version (the one for `file`, or the first one).
    Errors: ProjectError when the version has no picture (for that file)."""
    raise NotImplementedError
