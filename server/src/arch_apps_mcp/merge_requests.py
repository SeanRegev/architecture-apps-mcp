"""Merge requests (Hebrew: מיזוג): review a combine of two design options like a pull request
before anything changes (Phase 6a). Built on combine.py (plan/apply) and drawing_compare.

CONTRACT. `path` = any file/folder inside the project. Plain-language ProjectError for user problems.
Words for users: merge request / בקשת מיזוג, merge / מיזוג, option, version. Never "branch", "PR".

STORE: <root>/.archgit/requests/<id>.json, id "m1", "m2", ... (per project, never reused).
  {"id", "title", "from": option name, "into": option name, "state": "open"|"merged"|"closed",
   "created": iso date, "author": full name (project._full_name), "merged_version": short id|None,
   "closed": iso date|None, "choices": {conflict key: "ours"|"theirs"|"both"},
   "acknowledged": [overlap keys]}

open_request(path, source, title="") -> view
  into = the CURRENT option. Refuses: source is the current option; unknown option; source already
  fully included in the current option ("Everything in '<source>' is already in '<into>'.");
  an OPEN request with the same from/into exists (returns that one's view instead, no error).
  title default: 'Merge "<from>" into "<into>"'.

view(path, id) -> {**request,
   "versions": {"from": [timeline-style version dicts {"short","message","date","author"} of the
                 source option not yet in into, newest first, <= 50],
                "into": [versions of into not in the source, newest first, <= 50]},
   "plan": combine.plan(path, from, "option") computed fresh (None when state isn't "open" or
           when the current option isn't `into` - then "plan_note" says why in one plain line),
   "overlaps": [overlap, ...],
   "checks": [{"key", "ok": bool, "text": one plain English line}, ...] in this order:
       "on_target"      the current option is `into` ("Switch to option '<into>' to merge.")
       "conflicts"      every plan conflict has a valid stored choice
       "overlaps"       every overlap is acknowledged
       "open_documents" no project document is open with unsaved changes (apps_sync.unsaved_documents)
   "can_merge": state == "open" and every check ok,
   "needs": [plain lines saying what is still needed, one per failed check]}
  (When the request isn't open, plan/overlaps are omitted -> None/[] and checks are [].)

OVERLAP CHECK ("does new work from both sides sit on top of each other in the plan?"):
  For every drawing file that BOTH sides changed since their common version (kinds rhino, dxf, and
  dwg with hidden copies - drawing_compare.pair rules), take the objects each side added, changed or
  moved (drawing_compare.object_status base->side). A pair (ours obj, theirs obj) with DIFFERENT ids
  overlaps when their plan bboxes (x, y) intersect with positive area, or - for objects with zero
  width or height (lines) - when the bboxes touch within TOL of drawing_compare. At most 50 pairs,
  sorted by file, ours id, theirs id.
  overlap = {"key": "overlap:<file>#<ours id>|<theirs id>", "file",
             "ours": {"id", "type", "layer", "name"}, "theirs": {...},
             "description": 'Polyline on POOL (this option) overlaps hatch on GARDEN (option "גינה").'}
  Same-object conflicts are NOT overlaps (they are plan conflicts).

list_requests(path, state="open") -> [{"id", "title", "from", "into", "state", "created",
   "merged_version"}] newest first; state "all" lists every request.

decide(path, id, choices=None, acknowledge=None) -> view
  Stores choices (merged into the stored ones; a key not in the fresh plan's conflicts or a choice
  not offered for it -> ProjectError naming it) and acknowledged overlap keys (unknown key ->
  ProjectError). Only for open requests.

merge(path, id, message="", put_aside=False) -> {"request": view, "result": combine.apply result}
  Requires can_merge (else ProjectError with the "needs" lines). Runs combine.plan fresh, then
  combine.apply(token, stored choices, message, put_aside). message default:
  'Merge request <id>: "<from>" into "<into>"'. Then state "merged", merged_version = the new
  version's short id. Undo (project.undo_last_operation) undoes the merge itself; the request then
  shows state "open" again (view() checks that merged_version still exists in into's history; if
  not, it is reopened).

close(path, id) -> view (state "closed"; closing a merged request -> ProjectError).
reopen(path, id) -> view (closed -> open).
"""
from __future__ import annotations

REQUESTS_DIR = "requests"


def open_request(path: str, source: str, title: str = "") -> dict:
    raise NotImplementedError


def view(path: str, id: str) -> dict:
    raise NotImplementedError


def list_requests(path: str, state: str = "open") -> list[dict]:
    raise NotImplementedError


def decide(path: str, id: str, choices: dict[str, str] | None = None,
           acknowledge: list[str] | None = None) -> dict:
    raise NotImplementedError


def merge(path: str, id: str, message: str = "", put_aside: bool = False) -> dict:
    raise NotImplementedError


def close(path: str, id: str) -> dict:
    raise NotImplementedError


def reopen(path: str, id: str) -> dict:
    raise NotImplementedError
