"""Hidden DXF copies of DWG drawings (fix 2): DWG can only be read by AutoCAD, so whenever a version
is saved while a project DWG is open in AutoCAD, AutoCAD also writes a DXF copy of it into the
project's history. Compare and combine read those copies (drawing_compare, combine).

CONTRACT
FOLDER: <root>/.archgit/dwg/ ; a copy is "<content id of the DWG>.dxf" (content id = the git blob
  id project.files_at gives for the .dwg), so a copy belongs to exact DWG bytes and never goes stale.

make_copies(root, files) -> {"made": [files], "skipped": [{"file", "reason"}]}
  For each ".dwg" (case-insensitive) in `files` (relative paths) that is OPEN IN AUTOCAD right now
  and saved (no unsaved changes, so its bytes on disk are what AutoCAD has): ask AutoCAD to write a
  DXF of that drawing to a temp file with an ASCII name, then move it to FOLDER under the content
  id of the DWG on disk. Already existing copy -> nothing to do (counted as made).
  It must NOT change the user's drawing: not its name, not its file format, not "saved" state,
  not the current view. (Find the AutoCAD command that writes a DXF copy without renaming the open
  drawing - e.g. a SAVEAS DXF to another path would rename it: not allowed. Check DXFOUT,
  -WBLOCK * <path>.dxf, or COM Document.Export/SaveAs with care; document what is used and why.)
  Windows: through COM (autocad.py). Mac: through live mode jobs (autocad_mac.py) - only when live
  mode is on; otherwise skipped with a plain reason. Drawings that aren't open: skipped silently
  (no reason needed). Never raises: any problem -> skipped with a plain reason. Hebrew paths must work.
  Called after a version is saved (server.project_save, after project.commit) and after the
  automatic "before Claude's changes" version (apps_sync.version_before_change), for the DWG files
  of that version. A failure never fails the save.

dxf_for(root, sha) -> bytes | None     the copy's bytes for a DWG content id, or None.

has_copy(root, sha) -> bool

to_dwg(root, dxf_bytes, dest) -> None
  Turn a combined DXF back into a DWG at `dest` (a path relative to the project root) using AutoCAD:
  open the DXF (temp, ASCII name) in AutoCAD, save it as DWG to a temp path, close it, move the DWG
  into place atomically, and store `dxf_bytes` as the copy of the new DWG's content id. Same
  DWG format version as the existing file at dest when possible.
  Raises CompareError(NEEDS_AUTOCAD) when AutoCAD isn't reachable (Windows: not open; Mac: live
  mode off), CompareError(plain reason) on any other failure (dest untouched).
"""
from __future__ import annotations

from .drawing_compare import CompareError  # noqa: F401

FOLDER = "dwg"
NEEDS_AUTOCAD = ("Combining this DWG needs AutoCAD open (on a Mac: type claude in AutoCAD), so AutoCAD "
                 "can save the combined drawing as DWG.")


def make_copies(root: str, files: list[str]) -> dict:
    raise NotImplementedError


def dxf_for(root: str, sha: str) -> bytes | None:
    raise NotImplementedError


def has_copy(root: str, sha: str) -> bool:
    raise NotImplementedError


def to_dwg(root: str, dxf_bytes: bytes, dest: str) -> None:
    raise NotImplementedError
