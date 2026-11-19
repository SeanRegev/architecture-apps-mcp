"""Arrange a proper project folder (Phase 2, mission 2D).

Before a folder becomes a project, check it. Desktop, Downloads, Documents, the home folder, a
drive root, or a folder holding several unrelated projects would track far too much. The AI then
proposes a project folder, shows the plan, and only after the user says yes moves the files in.
Files that may link to other files (AutoCAD xrefs, InDesign/Illustrator linked images, Revit
links, Rhino linked blocks) are COPIED instead of moved, so no link ever breaks; real link fixing
comes later. Every applied plan can be undone (files go back exactly; copies are removed only if
unchanged).

Link detection (heuristic, documented in code): a file of a type that can hold links
(LINKING_TYPES) is treated as linking when its bytes mention the name of another file it would
leave behind or take along (ASCII/UTF-8 and UTF-16LE), or for DXF when it has XREF/IMAGEDEF
entries. When unsure: copy.

CONTRACT. Paths returned are absolute for folders and relative to the source folder for files
(forward slashes), sorted. Plans are stored in util.home("projects/plans") as JSON with an id.
Errors: ProjectError (from project.py) with short plain messages. Never moves or deletes anything
except in apply_plan / undo_plan.
"""
from __future__ import annotations

LINKING_TYPES = (".dwg", ".dxf", ".3dm", ".indd", ".ai", ".rvt", ".rfa", ".psd", ".skp")
RISKY_FOLDERS = ("Desktop", "Downloads", "Documents", "שולחן העבודה", "הורדות", "מסמכים")


def check_folder(path: str) -> dict:
    """Is the folder of `path` (or `path` if a folder) a good project folder?
    -> {"folder", "ok": bool, "risky": bool, "reason": plain text or "", "files": count of files
        that would be tracked, "kinds": {".dwg": 3, ...}, "already_project": name or None,
        "suggested_name": a name from the drawing's name / folder}
    ok is False when risky, when it would track more than ~200 files or ~5 GB, or when it seems to
    mix projects (several unrelated drawing name groups)."""
    raise NotImplementedError


def plan(path: str, name: str, files: list[str] | None = None) -> dict:
    """Propose moving files into a new project folder `name` created next to them (inside the
    source folder). files: which files (relative to the source folder); default = the drawing of
    `path` plus files that look related (same name stem, files it mentions, its sheets/xrefs).
    -> {"plan_id", "source", "target", "move": [files], "copy": [{"file", "reason"}],
        "leave": [files not included], "summary": one plain line to show the user}
    Errors: target exists and isn't empty; name invalid; nothing to move."""
    raise NotImplementedError


def load_plan(plan_id: str) -> dict:
    """The stored plan (same shape as plan() returns, plus "applied": bool, "undone": bool).
    Errors: unknown plan."""
    raise NotImplementedError


def apply_plan(plan_id: str) -> dict:
    """Do it (only after the user said yes). Never overwrites. Files open in an app with unsaved
    changes are refused (caller checks apps first), files locked by an app are reported as failed.
    -> {"target", "moved": [files], "copied": [files], "failed": [{"file", "reason"}]}"""
    raise NotImplementedError


def undo_plan(plan_id: str) -> dict:
    """Put moved files back where they were and remove copies that are unchanged.
    -> {"restored": [files], "removed_copies": [files], "kept": [{"file", "reason"}]}
    Errors: unknown plan; plan not applied; already undone."""
    raise NotImplementedError
