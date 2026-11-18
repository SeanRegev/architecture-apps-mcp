"""Project version control: "git for architects".

One repo per project folder. Real git underneath (dulwich, pure Python), hidden from the user:
the repo lives in a hidden `.archgit` folder at the project root, as a *bare* git repository
(objects + refs only). The engine builds trees from the files on disk itself and writes files
back itself, so there is no git index and nothing git-specific in the project folder. Users never
see git words; the AI tools in server.py translate.

CONTRACT (Phase 1). Every public function:
  - takes `path`: any file or folder inside the project (the project root is found by walking up
    to the folder that holds `.archgit`), except `init`, which takes the folder to track;
  - returns plain JSON-safe dicts/lists (str, int, bool, None, list, dict) - no Path objects;
  - raises ProjectError (a BridgeError) with a short, plain-language message on any user-level
    problem (not a project, unknown version, nothing to commit, would lose uncommitted work...).

Words used below:
  ref      - how a version is named: a commit id or a unique prefix of one (>= 4 hex chars),
             a branch ("option") name, a tag ("approval") name, "HEAD", or "HEAD~N".
  files    - paths relative to the project root, always with forward slashes, sorted.
  changes  - {"added": [files], "changed": [files], "deleted": [files]}.
  id       - full 40-char commit id; `short` is its first 8 chars.

Tracking rules: every file under the root is tracked except the default ignore patterns below,
anything matched by an optional `.archignore` file at the root (gitignore-style lines, `#`
comments), and the `.archgit` folder itself. Empty folders are not tracked.

Safety rule (the most important one): no operation may overwrite or delete a file that has
uncommitted changes unless the caller passed put_aside=True, in which case those changes are
first put aside (stashed) and the result says so. Every operation that changes refs or files is
recorded in the operation log and can be undone with undo_last_operation().
"""
from __future__ import annotations

from .util import BridgeError

REPO_DIR = ".archgit"
IGNORE_FILE = ".archignore"
LARGE_FILE_BYTES = 100 * 1024 * 1024  # status lists tracked files above this size under "large"
MAIN_BRANCH = "main"

# Never tracked: backups, temp/lock files of the apps, OS junk, older version folders.
DEFAULT_IGNORES = [
    REPO_DIR + "/",
    ".archapps-versions/",
    "*_backup-*",          # backups made by backup_file / the safety net
    "*.bak", "*.tmp", "*.temp", "~$*", "*~",
    "*.dwl", "*.dwl2", "*.sv$", "*.ac$",          # AutoCAD locks/autosaves
    "*.3dmbak", "*.rhl", "*.rws",                  # Rhino backups/locks
    "*.[0-9][0-9][0-9][0-9].rvt", "*.[0-9][0-9][0-9][0-9].rfa", "*.slog",  # Revit backups/logs
    "*.idlk", "*.lck",                             # InDesign / generic locks
    ".DS_Store", "Thumbs.db", "desktop.ini",
]


class ProjectError(BridgeError):
    """A plain-language problem with a project operation, safe to show to the user."""


# ------------------------------------------------------------------ Step 1: projects

def find_project(path: str) -> str | None:
    """The project root (absolute path) that contains `path`, or None if it isn't in a project."""
    raise NotImplementedError


def init(folder: str, name: str) -> dict:
    """Start tracking `folder` as a project called `name`. Makes no commit (the AI asks first).
    -> {"project": name, "root": abs path, "branch": "main", "files": [tracked files now]}
    Errors: folder missing; already a project (message names the existing project);
    folder is inside another project."""
    raise NotImplementedError


# ------------------------------------------------------------------ Step 2: status + commit

def status(path: str) -> dict:
    """What changed since the last commit on the current branch.
    -> {"project", "root", "branch", "head": short id or None (no commits yet),
        "added", "changed", "deleted", "clean": bool, "large": [tracked files > LARGE_FILE_BYTES],
        "put_aside": number of stashes}"""
    raise NotImplementedError


def commit(path: str, message: str, files: list[str] | None = None, author: str = "") -> dict:
    """Commit all changes (or only `files`, which may include deleted ones) on the current branch.
    author defaults to the computer's user name.
    -> {"id", "short", "message", "branch", "date" (ISO 8601 with offset), "author", **changes}
    Errors: empty message; nothing to commit; a listed file is unknown/unchanged."""
    raise NotImplementedError


# ------------------------------------------------------------------ Step 3: history + diff

def log(path: str, limit: int = 20, file: str = "", ref: str = "") -> list[dict]:
    """Commits, newest first, from `ref` (default: current branch). With `file`, only commits
    that touched it. -> [{"id", "short", "message", "date", "author", "branch_heads": [names],
    "tags": [names], **changes}]  (changes = vs. first parent; first commit: all added)"""
    raise NotImplementedError


def diff(path: str, old: str, new: str = "") -> dict:
    """File-level differences between two versions. new="" means the files on disk now.
    -> {"old": short id, "new": short id or "disk", **changes}"""
    raise NotImplementedError


# ------------------------------------------------------------------ Step 4: going back

def restore(path: str, ref: str, files: list[str] | None = None, put_aside: bool = False) -> dict:
    """Bring files back as they were in `ref`: only `files`, or the whole project when None
    (files added since then are deleted). Does NOT move the branch: the result shows up as
    uncommitted changes, so the user can commit it ("go back to Tuesday" + commit).
    -> {"restored": [files], "deleted": [files], "from": short id, "put_aside": stash info or None}
    Errors: unknown ref/file; would overwrite uncommitted changes and put_aside is False
    (message lists those files)."""
    raise NotImplementedError


def revert(path: str, ref: str, put_aside: bool = False) -> dict:
    """Undo one past commit by making a NEW commit that reverses it, keeping later work.
    File level: each file the commit touched goes back to its version before the commit, but only
    if nobody changed it after; files changed later are left alone and listed as "conflicts".
    If every file conflicts, nothing is committed. Message: 'Undo "<original message>"'.
    -> {"commit": commit() result or None, "conflicts": [files], "reverted": short id}
    Errors: unknown ref; the first commit of the project; uncommitted changes in affected files
    and put_aside is False."""
    raise NotImplementedError


# ------------------------------------------------------------------ Step 5: options + approvals

def branches(path: str) -> dict:
    """-> {"current": name, "branches": [{"name", "head": short id or None, "message", "date"}]}"""
    raise NotImplementedError


def create_branch(path: str, name: str, from_ref: str = "", switch: bool = True) -> dict:
    """New design option starting at `from_ref` (default: current commit). With switch=True the
    files on disk stay as they are (same commit), so uncommitted work simply carries over.
    -> {"branch": name, "from": short id, "switched": bool}
    Errors: name exists / invalid; no commits yet."""
    raise NotImplementedError


def switch(path: str, name: str, put_aside: bool = False) -> dict:
    """Switch to another option: files on disk become that branch's latest commit (tracked files
    are written/deleted; ignored and untracked-but-ignored files are never touched).
    -> {"branch": name, "head": short id, "written": [files], "deleted": [files],
        "put_aside": stash info or None}
    Errors: unknown branch; uncommitted changes and put_aside is False."""
    raise NotImplementedError


def delete_branch(path: str, name: str) -> dict:
    """-> {"deleted": name, "head": short id}  Errors: current branch; unknown; main."""
    raise NotImplementedError


def tag(path: str, name: str, ref: str = "", message: str = "") -> dict:
    """Permanent name on a version (e.g. "client approved 3 Dec").
    -> {"tag": name, "id", "short", "message"}  Errors: exists; unknown ref."""
    raise NotImplementedError


def tags(path: str) -> list[dict]:
    """-> [{"name", "id", "short", "message", "date"}] newest first"""
    raise NotImplementedError


# ------------------------------------------------------------------ Step 6: put aside + undo

def stash_save(path: str, message: str = "") -> dict:
    """Put all uncommitted changes aside; files on disk go back to the last commit.
    -> {"index": 0, "message", "files": [files put aside]}  Errors: nothing to put aside."""
    raise NotImplementedError


def stash_list(path: str) -> list[dict]:
    """-> [{"index", "message", "date", "branch", "files"}]  index 0 = newest"""
    raise NotImplementedError


def stash_pop(path: str, index: int = 0) -> dict:
    """Bring put-aside changes back and drop them from the list.
    -> {"restored": [files], "conflicts": [files]}  A file that changed on disk since it was put
    aside is a conflict: left as is, the stash is kept, nothing else is applied.
    Errors: no such stash."""
    raise NotImplementedError


def operations(path: str, limit: int = 20) -> list[dict]:
    """The operation log, newest first: [{"n", "op", "summary", "date", "undone": bool}]
    op is one of: commit, restore, revert, create_branch, switch, delete_branch, tag,
    stash_save, stash_pop, undo."""
    raise NotImplementedError


def undo_last_operation(path: str) -> dict:
    """Undo the newest not-yet-undone operation: refs AND files on disk go back to exactly how
    they were just before it (uncommitted work included). Undoing a commit leaves its changes
    as uncommitted changes. -> {"undone": {"n", "op", "summary"}, "files_changed": [files]}
    Errors: nothing to undo; files changed since that operation (lists them) - never lose work."""
    raise NotImplementedError
