"""Keep the apps and the project versions in step (Phase 2, missions 2A + 2B).

2A  Before a version is saved, documents that are open in the apps and belong to the project are
    saved, so the version holds what the user sees. Before files are changed on disk (go back,
    switch option, undo...), the harness refuses while an open document has unsaved changes, so no
    work in an app is lost. After files changed on disk, open documents are reloaded so the user
    never keeps working on an old copy.
2B  Before the AI's first change to a drawing since the last version, a version is saved
    automatically ("Before Claude's changes"). This replaces the old `_backup` copies.

The apps are reached only through their connectors (connectors/base.py); no app is named here.
An app that isn't running is skipped silently (not listed). An app that is running but can't be
asked (bridge not installed, timeout, live mode off) goes in "skipped" with a short plain reason;
it never raises. Only documents whose file is inside the project root count. Unsaved documents
that have never been saved to a file are ignored.

CONTRACT. Paths in results are relative to the project root with forward slashes, like project.py.
`app` values: the connectors' names (registry.names()). Apps are asked, and results listed, in the
order of the registry. Every function returns plain JSON-safe values.

IMPLEMENTATION NOTES
  Safety first: a document with unsaved changes is never closed or reopened (that would lose the
  user's work); reload reports it as "failed" instead. Where an app can't reload a document
  safely the result is "failed" with the one line to tell the user.
  Every question to an app runs in a worker thread with a time limit (ASK_SECONDS to look,
  WORK_SECONDS to save or reopen), so an app that is open but stuck can't hang the tool.
"""
from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from ..connectors import registry
from ..connectors.base import ASK_SECONDS, WORK_SECONDS, AppConnector, CantAsk, Reloaded, ToReload
from ..core import activity
from ..core.errors import BridgeError
from ..core.timing import TimeLimit, run_with_limit
from . import project

AUTO_MESSAGE = "Before Claude's changes"
AUTO_AUTHOR = "Claude (automatic)"
AUTO_FILE = "auto_versions.json"  # in <root>/.archgit

_GRACE = 2.0  # extra time over the connectors' own time limits before a call is given up on


@dataclass(frozen=True)
class _OpenFile:
    """A document of the project that is open in an app."""

    path: str      # relative to the project
    app_path: str  # as the app spells it
    unsaved: bool


@dataclass
class _Scan:
    """What is open: the project's documents per app, and the apps that couldn't be asked."""

    root: Path | None
    found: list[tuple[AppConnector, list[_OpenFile]]] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)


# ------------------------------------------------------------------ problems, in words for the user
def _problem(connector: AppConnector, action: str, e: Exception, seconds: float) -> str:
    """Why the app didn't do it. An error nobody planned for is also written to the activity log."""
    label = connector.label
    if isinstance(e, TimeLimit):
        return (f"{label} didn't answer within {int(seconds)} seconds. It may be busy or showing a "
                f"dialog; ask the user to look at {label}.")
    if isinstance(e, CantAsk):
        return str(e)
    if not isinstance(e, BridgeError):
        activity.error(connector.name, action, e)
    text = str(e).strip() or type(e).__name__
    return text if text.startswith(label) else f"{label} didn't answer: {text}"


# ------------------------------------------------------------------ paths
def _norm(p: str) -> str:
    return os.path.normcase(p).lower()


def _resolve(p: str) -> Path | None:
    try:
        return Path(os.path.expanduser(str(p))).resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def _real_case(root: Path, parts: list[str]) -> str:
    """The parts as they are spelled on disk (Mac and Windows don't care about upper/lower case)."""
    out, here = [], root
    for part in parts:
        name = part
        try:
            if not (here / part).exists() or part not in os.listdir(here):
                low = part.lower()
                name = next((n for n in os.listdir(here) if n.lower() == low), part)
        except OSError:
            pass
        out.append(name)
        here = here / name
    return "/".join(out)


def _rel(root: Path, doc_path: str) -> str | None:
    """Path of a document relative to the project root, or None when it is outside."""
    if not doc_path or not isinstance(doc_path, str):
        return None
    p = _resolve(doc_path)
    if p is None:
        return None
    r, d = str(root), str(p)
    rn, dn = _norm(r).rstrip("/\\"), _norm(d)
    if len(dn) <= len(rn) + 1 or not dn.startswith(rn) or dn[len(rn)] not in "/\\":
        return None
    tail = d[len(rn) + 1:].replace("\\", "/")
    parts = [x for x in tail.split("/") if x]
    if not parts or parts[0].lower() == project.REPO_DIR:
        return None
    return _real_case(root, parts)


def _wanted(root: Path, rel: str, files) -> bool:
    if files is None:
        return True
    low = rel.lower()
    for f in files:
        s = str(f).strip().replace("\\", "/")
        if os.path.isabs(s) or (len(s) > 1 and s[1] == ":"):
            s = _rel(root, s) or ""
            if not s:
                continue
        s = "/".join(x for x in s.split("/") if x not in ("", ".")).lower()
        if not s or low == s or low.startswith(s + "/"):
            return True
    return False


# ------------------------------------------------------------------ what is open
def _scan(root: str, files: list[str] | None = None) -> _Scan:
    """Ask every app which documents of the project it has open (only those in `files` when given)."""
    scan = _Scan(_resolve(root))
    if scan.root is None:
        return scan
    for connector in registry.CONNECTORS:
        try:
            if not run_with_limit(connector.reachable, ASK_SECONDS + _GRACE):
                continue
            documents = run_with_limit(connector.documents, ASK_SECONDS + _GRACE)
        except Exception as e:  # noqa: BLE001 - any problem with one app only skips that app
            reason = _problem(connector, "documents", e, ASK_SECONDS)
            scan.skipped.append({"app": connector.name, "reason": reason})
            continue
        inside: dict[str, _OpenFile] = {}  # an app can have the same file open twice: the first counts
        for d in documents:
            rel = _rel(scan.root, d.path)
            if rel is not None and rel not in inside and _wanted(scan.root, rel, files):
                inside[rel] = _OpenFile(rel, d.path, d.unsaved)
        if inside:
            scan.found.append((connector, list(inside.values())))
    return scan


# ------------------------------------------------------------------ the contract
def open_documents(root: str) -> dict:
    """Documents open in any app whose file is inside the project `root`.
    -> {"documents": [{"app", "path", "unsaved": bool}], "skipped": [{"app", "reason"}]}"""
    scan = _scan(root)
    return {"documents": [{"app": connector.name, "path": d.path, "unsaved": d.unsaved}
                          for connector, docs in scan.found for d in docs],
            "skipped": scan.skipped}


def save_documents(root: str, files: list[str] | None = None) -> dict:
    """Save the open documents of the project that have unsaved changes (only those in `files`
    when given). -> {"saved": [{"app", "path"}], "failed": [{"app", "path", "reason"}],
    "skipped": [{"app", "reason"}]}"""
    with contextlib.ExitStack() as stack:
        for connector in registry.CONNECTORS:
            stack.enter_context(_saving(connector, files))
        return _save_documents(root, files)


@contextlib.contextmanager
def _saving(connector: AppConnector, files: list[str] | None) -> Iterator[None]:
    """connector.saving(files), where a problem in one app never stops the saving in the others."""
    try:
        around = connector.saving(files)
        around.__enter__()
    except Exception as e:  # noqa: BLE001 - then the app is reported as skipped, if it can't be asked
        activity.error(connector.name, "before saving", e)
        yield
        return
    try:
        yield
    finally:
        try:
            around.__exit__(None, None, None)
        except Exception as e:  # noqa: BLE001 - the documents are saved already
            activity.error(connector.name, "after saving", e)


def _save_documents(root: str, files: list[str] | None) -> dict:
    scan = _scan(root, files)
    out: dict = {"saved": [], "failed": [], "skipped": scan.skipped}
    for connector, docs in scan.found:
        todo = {d.app_path: d.path for d in docs if d.unsaved}
        if todo:
            _save_in(connector, todo, out)
    return out


def _save_in(connector: AppConnector, todo: dict[str, str], out: dict) -> None:
    """Save one app's documents (todo: the app's path -> relative path) and add the results to `out`."""
    app, label = connector.name, connector.label

    def failed(rel: str, reason: str) -> None:
        out["failed"].append({"app": app, "path": rel, "reason": reason})

    try:
        answers = run_with_limit(lambda: connector.save(list(todo)), WORK_SECONDS + _GRACE)
    except Exception as e:  # noqa: BLE001 - it only fails this app's documents
        reason = _problem(connector, "save", e, WORK_SECONDS)
        for rel in todo.values():
            failed(rel, reason)
        return
    waiting = dict(todo)
    for answer in answers:
        rel = waiting.pop(answer.path, None)
        if rel is None:
            continue
        if answer.ok:
            out["saved"].append({"app": app, "path": rel})
        else:
            failed(rel, f"{label} couldn't save {rel}: {(answer.error or 'no reason given').rstrip('.')}. "
                        "Ask the user to save it there.")
    for rel in waiting.values():
        failed(rel, f"{label} no longer has {rel} open as it was, so it wasn't saved. "
                    "Ask the user to check it there.")


def unsaved_documents(root: str, files: list[str] | None = None) -> list[dict]:
    """Open documents of the project with unsaved changes (only those in `files` when given).
    -> [{"app", "path"}]"""
    return [{"app": connector.name, "path": d.path}
            for connector, docs in _scan(root, files).found for d in docs if d.unsaved]


def _reload_reason(label: str, rel: str, answer: Reloaded) -> str:
    """What the user has to do about a document that still shows the old content."""
    if answer.why == "unsaved":
        return (f"{rel} has unsaved changes in {label}, so it was left as it is (nothing was lost). "
                f"It doesn't show the restored version: ask the user to close it in {label} without "
                "saving and open it again, or to save it if they want to keep those changes.")
    if answer.why == "close":
        return f"{rel} isn't in this version any more: ask the user to close it in {label} without saving."
    if answer.error:
        return (f"{label} couldn't reopen {rel} ({answer.error}). Close and reopen {rel} in {label} to see the "
                "restored version.")
    return f"Close and reopen {rel} in {label} to see the restored version."


def reload_documents(root: str, files: list[str]) -> dict:
    """After `files` changed on disk: reopen each one that is open in an app so it shows the new
    content; a file that no longer exists is closed in its app (without saving). A document with
    unsaved changes is never closed or reopened (that would lose work): it goes in "failed".
    -> {"reloaded": [{"app", "path"}], "closed": [{"app", "path"}],
        "failed": [{"app", "path", "reason"}], "skipped": [{"app", "reason"}]}"""
    out: dict = {"reloaded": [], "closed": [], "failed": [], "skipped": []}
    if not files:
        return out
    scan = _scan(root, list(files))
    out["skipped"] = scan.skipped
    for connector, docs in scan.found:
        _reload_in(connector, scan.root, docs, out)
    return out


def _reload_in(connector: AppConnector, root: Path, docs: list[_OpenFile], out: dict) -> None:
    """Reload one app's documents and add the results to `out`."""
    app, label = connector.name, connector.label
    by_app_path = {d.app_path: d.path for d in docs}
    items = [ToReload(d.app_path, (root / d.path).is_file()) for d in docs]
    limit = WORK_SECONDS * len(items) + ASK_SECONDS * 2 + _GRACE
    try:
        answers = run_with_limit(lambda: connector.reload(items), limit)
    except Exception as e:  # noqa: BLE001 - it only fails this app's documents
        reason = _problem(connector, "reload", e, WORK_SECONDS)
        out["failed"] += [{"app": app, "path": d.path, "reason": f"{reason} {d.path} wasn't reopened: close "
                           f"and reopen it in {label} to see the restored version."} for d in docs]
        return
    for answer in answers:
        rel = by_app_path.get(answer.path)
        if rel is None:
            continue
        if answer.status == "failed":
            out["failed"].append({"app": app, "path": rel, "reason": _reload_reason(label, rel, answer)})
        else:
            out[answer.status].append({"app": app, "path": rel})


# ------------------------------------------------------------------ 2B: a version before the AI's change
def _auto_file(root: Path) -> Path:
    return root / project.REPO_DIR / AUTO_FILE


def _auto_read(root: Path) -> dict:
    try:
        data = json.loads(_auto_file(root).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _auto_write(root: Path, key: str, files: list[str]) -> None:
    """Remember which files already had their automatic version for `key` (option@base version).
    Only the newest entry per option is kept."""
    option = key.rsplit("@", 1)[0]
    data = {k: v for k, v in _auto_read(root).items() if k.rsplit("@", 1)[0] != option}
    data[key] = sorted(set(files))
    tmp = _auto_file(root).with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, _auto_file(root))


def _is_auto(v: dict) -> bool:
    return v.get("message", "").strip() == AUTO_MESSAGE or v.get("author") == AUTO_AUTHOR


def _base_version(root: Path) -> str:
    """Short id of the last version on the current option that wasn't made automatically
    ("none" when there is none: no versions yet, or only automatic ones)."""
    for v in project.log(str(root), limit=1000):
        if not _is_auto(v):
            return v["short"]
    return "none"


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
    try:
        path = run_with_limit(registry.get(app).active_document, ASK_SECONDS + _GRACE)
        return _keep_version_of(path) if path else None
    except (BridgeError, TimeLimit):  # the app can't be asked, or the project can't be changed now
        return None
    except Exception as e:  # noqa: BLE001 - versioning must never stop the user's work
        activity.error(str(app), "automatic version", e)
        return None


def _keep_version_of(path: str) -> dict | None:
    """The automatic version of one file on disk, when its project needs one."""
    file = _resolve(path)
    if file is None or not file.is_file():
        return None
    found = project.find_project(str(file))
    if found is None:
        return None
    root = Path(found).resolve()
    rel = _rel(root, str(file))
    if rel is None:
        return None
    st = project.status(str(root))
    if rel not in st["added"] and rel not in st["changed"]:
        return None  # same as the last version (or ignored): nothing to keep
    key = f"{st['branch']}@{_base_version(root)}"
    done = _auto_read(root).get(key, [])
    if rel in done:
        return None
    saved = project.commit(str(root), AUTO_MESSAGE, files=[rel], author=AUTO_AUTHOR)
    _auto_write(root, key, [*done, rel])
    return {"auto_version": saved["short"], "file": rel, "project": st["project"]}
