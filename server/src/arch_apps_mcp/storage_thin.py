"""Thin out old versions, like Time Machine (storage mission, part B).

Git can't remove a version from the middle of a history without rewriting every later version
(new ids -> options, approvals, pictures, put-aside changes and the undo log would break). So a
THINNED version keeps its record (message, date, author, which files changed: commit + trees stay)
but the file CONTENTS that only it needed are deleted. History, compare (file level) and the
timeline still work; going back to a thinned version is refused with a plain message naming the
closest kept version (project.py raises ProjectError for missing contents).

Which versions keep their contents (DEFAULT_POLICY, can be overridden per project in
.archgit/storage.json):
  - always: the newest version of every option, every approval (tag), the first version, versions
    that are the base of a put-aside change or referenced by the undo log's recent snapshots;
  - every version from the last `keep_all_days` days;
  - older than that, up to `daily_until_days`: the newest version of each day;
  - older still: the newest version of each ISO week;
  - automatic versions ("Before Claude's changes", author "Claude (automatic)") older than
    `keep_all_days` are thinned unless kept by an "always" rule.
A file's content is deleted only if NO kept version (and no put-aside change, no kept undo
snapshot) uses it. Works for loose and packed objects (rewrite packs without the dropped objects,
verify, then swap; same memory care as storage_pack).
Undo snapshots older than `snapshot_days` are removed too: their ref refs/archgit/ops/<n> is
deleted and their log entry gets "expired": true (project.undo_last_operation then refuses them with
a plain message; it already does for op "thin").
Thinning can't be undone: plan_thin only reports; apply_thin needs the plan's token, and the AI
must ask the user first. Recorded in the operation log as op "thin" (not undoable).

CONTRACT. `path` = any file/folder inside the project. JSON-safe results. Errors: ProjectError.
"""
from __future__ import annotations

DEFAULT_POLICY = {"keep_all_days": 14, "daily_until_days": 90, "snapshot_days": 30}


def plan_thin(path: str, policy: dict | None = None) -> dict:
    """What thinning would do now (changes nothing).
    -> {"token": str (valid until the history changes), "policy": {...},
        "keep": n versions kept with contents, "thin": [{"id", "short", "message", "date"}],
        "frees_bytes": estimated bytes freed, "snapshots_removed": n,
        "summary": one plain line for the user}"""
    raise NotImplementedError


def apply_thin(path: str, token: str) -> dict:
    """Do the planned thinning (only after the user agreed).
    -> {"thinned": n versions, "freed_bytes": n, "snapshots_removed": n}
    Errors: token unknown or stale (history changed since the plan: plan again)."""
    raise NotImplementedError


def thinned(path: str) -> list[str]:
    """Full ids of versions whose contents were thinned (newest first)."""
    raise NotImplementedError
