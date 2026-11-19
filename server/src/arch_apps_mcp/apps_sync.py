"""Keep the apps and the project versions in step (Phase 2, missions 2A + 2B).

2A  Before a version is saved, documents that are open in the apps and belong to the project are
    saved, so the version holds what the user sees. Before files are changed on disk (go back,
    switch option, undo...), the harness refuses while an open document has unsaved changes, so no
    work in an app is lost. After files changed on disk, open documents are reloaded so the user
    never keeps working on an old copy.
2B  Before the AI's first change to a drawing since the last version, a version is saved
    automatically ("Before Claude's changes"). This replaces the old `_backup` copies.

How the apps are reached: only through the existing bridges, no new add-in commands needed:
  Rhino    rhino.call("python", code=...)   (RhinoCommon: doc.Path, doc.Modified, doc.Save...)
  AutoCAD  Windows: COM via autocad._app()/_doc() (Documents, FullName, Saved, Save, Close, Open)
           Mac: autocad.run_lisp in live mode (DWGPREFIX/DWGNAME, DBMOD, _.QSAVE); reload by
           autocad.open_file. When live mode is off, Mac AutoCAD is "skipped" with a plain reason.
  Revit    revit.call("run", {"code": ..., "transaction": ""}) (IronPython: doc.PathName,
           doc.IsModified, doc.Save(); reload = close + uiapp.OpenAndActivateDocument)
  Adobe    adobe.run_jsx(app, ...)  (app.documents[i].fullName, .saved, .save(), .revert() / close
           + open). Apps: illustrator, indesign, photoshop.
An app that isn't running is skipped silently (not listed). An app that is running but can't be
asked (bridge not installed, timeout, live mode off) goes in "skipped" with a short plain reason;
it never raises. Only documents whose file is inside the project root count. Unsaved documents
that have never been saved to a file are ignored.

CONTRACT. Paths in results are relative to the project root with forward slashes, like project.py.
`app` values: "rhino", "autocad", "revit", "illustrator", "indesign", "photoshop".
Every function returns plain JSON-safe values.
"""
from __future__ import annotations

APPS = ("rhino", "autocad", "revit", "illustrator", "indesign", "photoshop")
AUTO_MESSAGE = "Before Claude's changes"


def open_documents(root: str) -> dict:
    """Documents open in any app whose file is inside the project `root`.
    -> {"documents": [{"app", "path", "unsaved": bool}], "skipped": [{"app", "reason"}]}"""
    raise NotImplementedError


def save_documents(root: str, files: list[str] | None = None) -> dict:
    """Save the open documents of the project that have unsaved changes (only those in `files`
    when given). -> {"saved": [{"app", "path"}], "failed": [{"app", "path", "reason"}],
    "skipped": [{"app", "reason"}]}"""
    raise NotImplementedError


def unsaved_documents(root: str, files: list[str] | None = None) -> list[dict]:
    """Open documents of the project with unsaved changes (only those in `files` when given).
    -> [{"app", "path"}]"""
    raise NotImplementedError


def reload_documents(root: str, files: list[str]) -> dict:
    """After `files` changed on disk: reopen each one that is open in an app so it shows the new
    content; a file that no longer exists is closed in its app (without saving).
    -> {"reloaded": [{"app", "path"}], "closed": [{"app", "path"}],
        "failed": [{"app", "path", "reason"}], "skipped": [{"app", "reason"}]}"""
    raise NotImplementedError


def version_before_change(app: str) -> dict | None:
    """Called just before the AI changes the active document of `app` (2B).
    If that document's file is inside a project, and on disk it differs from the project's last
    version, and no automatic version was made for that file since the last version on the current
    option, save a version of just that file with message AUTO_MESSAGE (author "Claude (automatic)")
    and remember it (in the project's .archgit folder) so it happens once per file per version.
    Does not save the document in the app (what is on disk is what gets kept).
    -> None when nothing was needed (not in a project, unsaved new document, file unchanged, already
       done, app not reachable); else {"auto_version": short id, "file": relative path,
       "project": name}. Never raises: problems return None."""
    raise NotImplementedError
