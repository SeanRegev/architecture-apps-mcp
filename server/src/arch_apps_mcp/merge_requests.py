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

DETAILS DECIDED WHILE IMPLEMENTING (safest readings of the contract)
  - Option names are matched without regard to case (like project.py); the request keeps the
    names as the options are called. Ids are "m<n>", n = 1 + the highest number ever stored
    (request files are never deleted, so an id is never reused). Anything else is refused as
    "There is no merge request '<id>'." (so an id can never point outside the store).
  - The stored file also keeps "_merged_id" (the full id of the merge version); keys starting
    with "_" are never shown. A merged request is reopened (state "open", merged_version None)
    whenever its merge version isn't in `into`'s history any more (undo); list_requests and the
    timeline see the same. If the `into` option was deleted, the request stays merged.
  - view(): the plan is only made when the request is open AND the current option is `into`
    (combine.plan replaces combine.json; that is the only thing view writes, plus a reopened
    request). If combine.plan refuses (the source option was deleted...), plan is None and
    "plan_note" is that plain message. When the plan says everything is already included,
    can_merge is False and "needs" says so (close the request). "plan_note" is None otherwise.
  - DXF (and DWG through copies): an id that both sides ADDED (not in base) with different
    objects is two different new objects that got the same handle (drawing_merge keeps both and
    renumbers theirs), so such a pair IS checked for overlap; its key gets "~theirs" after
    theirs' id so it is unique and readable: "overlap:<file>#<h>|<h>~theirs" (the "theirs" id in
    the entry stays the plain handle). Any other same id is the same object (a plan conflict,
    never an overlap).
  - The MCP tool: project_combine(action=...) carries the request id in its `id` parameter
    (request / decide / merge / close_request / reopen_request), the option in `source`
    (open_request; for list_requests `source` is the state, default "open"), the title in
    `title`, the answers in `choices` and `acknowledge`, and `message` / `put_aside` for merge.
  - Overlaps are worked out from the two options' last versions (not from the files on disk),
    also while the current option isn't `into`. Base = their common version. A drawing that
    can't be read object by object on a side (DWG without copies, too big, no library) is
    listed in "overlaps_unchecked" [files] instead; "overlaps_more" = pairs beyond the 50.
    Two areas overlap when the shared part is wider AND deeper than TOL (so rectangles that
    only share an edge don't); when either object has no width or no depth (<= TOL), touching
    within TOL counts. TOL = 1e-6 * max(1, largest extent of the three versions of the drawing).
    Objects without an extent are never compared.
  - Checks text: on_target "You're on option '<into>'." / "Switch to option '<into>' to merge.";
    conflicts "Nothing to decide." / "All N things to decide are decided." / "K of N things are
    still to decide: <descriptions>."; overlaps "No new objects overlap in the plan." / "All N
    overlaps were looked at." / "K places where new work from both options overlaps in the plan:
    look at them first."; open_documents "No open document has unsaved changes." / "Save these
    in their app first: Plan.dwg (AutoCAD)." "needs" = the texts of the failed checks.
  - Stored choices for keys the fresh plan doesn't have any more are kept but not used; merge()
    passes only the plan's keys to combine.apply. Choices are trimmed and lower-cased.
  - decide() with choices needs the plan (so the current option must be `into`); acknowledging
    overlaps works from any option. close() of a closed request and reopen() of an open one just
    return the view. reopen() is refused when another open request has the same from/into.
  - list_requests(state): "open", "merged", "closed" or "all"; newest first = highest number first.
"""
from __future__ import annotations

import bisect
import re
from pathlib import Path

from dulwich.graph import find_merge_base

from . import apps_sync, combine, drawing_compare, project
from .project import ProjectError, _key, _list, _open, _short

REQUESTS_DIR = "requests"
MAX_VERSIONS = 50
MAX_OVERLAPS = 50
STATES = ("open", "merged", "closed")
_ID = re.compile(r"m([1-9]\d{0,8})")


# ------------------------------------------------------------------ store

def _dir(p) -> Path:
    return p.gd / REQUESTS_DIR


def _norm_id(id: str) -> str:
    rid = (id or "").strip().lower()
    if not _ID.fullmatch(rid):
        raise ProjectError(f"There is no merge request '{(id or '').strip()}'.")
    return rid


def _all(p) -> list[dict]:
    """Every stored request, newest (highest number) first."""
    out = []
    try:
        files = list(_dir(p).glob("m*.json"))
    except OSError:  # pragma: no cover - unreadable folder
        files = []
    for f in files:
        m = _ID.fullmatch(f.stem)
        if not m:
            continue
        r = project._read_json(f, None)
        if isinstance(r, dict) and r.get("id") == f.stem:
            out.append((int(m.group(1)), r))
    out.sort(key=lambda x: -x[0])
    return [r for _, r in out]


def _get(p, id: str) -> dict:
    rid = _norm_id(id)
    r = project._read_json(_dir(p) / f"{rid}.json", None)
    if not isinstance(r, dict):
        raise ProjectError(f"There is no merge request '{rid}'.")
    return r


def _save(p, r: dict) -> None:
    _dir(p).mkdir(parents=True, exist_ok=True)
    project._write_json(_dir(p) / f"{r['id']}.json", r)


def _public(r: dict) -> dict:
    return {k: v for k, v in r.items() if not k.startswith("_")}


def _tip(p, name: str) -> tuple[str, bytes] | None:
    hit = p.find(p.branches_map(), name or "")
    return (hit[0], hit[1][1]) if hit else None


def _refresh(p, r: dict) -> dict:
    """A merged request whose merge version is no longer in `into` (undone) is open again."""
    if r.get("state") != "merged":
        return r
    into = _tip(p, r.get("into", ""))
    if into is None:  # the option was deleted: the request stays merged
        return r
    cid = r.get("_merged_id")
    try:
        cid = cid.encode() if cid else p.resolve(r.get("merged_version") or "")
        p.obj(cid)
        inside = combine._contains(p.repo, into[1], cid)
    except (ProjectError, KeyError, ValueError):
        inside = False
    if inside:
        return r
    r = {**r, "state": "open", "merged_version": None, "_merged_id": None}
    try:
        _save(p, r)
    except OSError:  # pragma: no cover - read-only folder: shown open, saved next time
        pass
    return r


def _requests(p) -> list[dict]:
    return [_refresh(p, r) for r in _all(p)]


# ------------------------------------------------------------------ versions on each side

def _only_in(p, tip: bytes | None, other: bytes | None) -> list[dict]:
    if tip is None:
        return []
    walker = p.repo.get_walker(include=[tip], exclude=[other] if other else None,
                               max_entries=MAX_VERSIONS)
    out = []
    for entry in walker:
        d = p.describe(entry.commit)
        out.append({k: d[k] for k in ("short", "message", "date", "author")})
    return out


# ------------------------------------------------------------------ overlaps

def _box(o):
    b = o.bbox
    return None if b is None else (b[0], b[1], b[3], b[4])


def _hits(a, b, tol: float) -> bool:
    dx = min(a[2], b[2]) - max(a[0], b[0])
    dy = min(a[3], b[3]) - max(a[1], b[1])
    thin = (a[2] - a[0] <= tol or a[3] - a[1] <= tol or b[2] - b[0] <= tol
            or b[3] - b[1] <= tol)
    if thin:
        return dx >= -tol and dy >= -tol
    return dx > tol and dy > tol


def _new_work(base, side) -> dict:
    st = drawing_compare.object_status(base, side)
    return {i: side.objects[i] for i, s in st.items()
            if s in ("added", "changed", "moved") and i in side.objects}


def _label(o) -> str:
    t = o.type or "object"
    name = f' "{o.name}"' if o.name else ""
    return f"{t}{name} on {o.layer}" if o.layer else f"{t}{name}"


def _sides(path: str, base: str | None, side: str, f: str) -> tuple:
    """(base drawing or None, side drawing) of file `f` (drawing_compare.pair rules)."""
    if base is None:
        return None, drawing_compare.pair(path, side, side, f)[1]
    bd, sd, _info = drawing_compare.pair(path, base, side, f)
    return bd, sd


def _overlaps(path: str, p, r: dict) -> tuple[list[dict], int, list[str]]:
    """(overlaps <= 50, how many more, drawings that couldn't be checked)."""
    a, b = _tip(p, r["into"]), _tip(p, r["from"])
    if a is None or b is None:
        return [], 0, []
    ours, theirs = a[1], b[1]
    bases = find_merge_base(p.repo, [ours, theirs])
    base = bases[0] if bases else None
    bf = p.commit_files(base) if base else {}
    of, tf = p.commit_files(ours), p.commit_files(theirs)
    files = []
    for f in sorted(set(of) | set(tf)):
        if project._ignored(f, False, p.pats) or drawing_compare._kind(f) is None:
            continue
        bs, os_, ts = bf.get(f), of.get(f), tf.get(f)
        if os_ is None or ts is None or os_ == ts or os_ == bs or ts == bs:
            continue
        files.append(f)
    found, unchecked = [], []
    old = base.decode() if base else None
    for f in files:
        try:
            bd, od = _sides(path, old, ours.decode(), f)
            _bd, td = _sides(path, old, theirs.decode(), f)
        except Exception:  # noqa: BLE001 - a drawing that can't be read is listed, never fatal
            unchecked.append(f)
            continue
        tol = 1e-6 * max(1.0, drawing_compare._extent(
            [o.bbox for d in (bd, od, td) if d is not None for o in d.objects.values()]))
        mine = [(i, o, _box(o)) for i, o in sorted(_new_work(bd, od).items()) if _box(o)]
        other = [(i, o, _box(o)) for i, o in _new_work(bd, td).items() if _box(o)]
        other.sort(key=lambda x: x[2][0])
        starts = [x[2][0] for x in other]
        for i, o, ob in mine:
            end = bisect.bisect_right(starts, ob[2] + tol)
            for j, t, tb in other[:end]:
                if tb[2] < ob[0] - tol:
                    continue
                if j == i and not (od.kind == "dxf" and (bd is None or i not in bd.objects)
                                   and (o.shape, o.layer, o.name) != (t.shape, t.layer, t.name)):
                    continue  # the same object: a plan conflict, not an overlap
                if _hits(ob, tb, tol):
                    found.append((f, i, j, o, t))
    found.sort(key=lambda x: (x[0], x[1], x[2]))
    out = []
    for f, i, j, o, t in found[:MAX_OVERLAPS]:
        mine_txt = _label(o)
        out.append({
            "key": f"overlap:{f}#{i}|{j}{'~theirs' if i == j else ''}", "file": f,
            "ours": {"id": i, "type": o.type, "layer": o.layer, "name": o.name},
            "theirs": {"id": j, "type": t.type, "layer": t.layer, "name": t.name},
            "description": f"{mine_txt[:1].upper()}{mine_txt[1:]} (this option) overlaps "
                           f"{_label(t)} (option \"{r['from']}\")."})
    return out, max(0, len(found) - MAX_OVERLAPS), unchecked


# ------------------------------------------------------------------ the view

def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _unsaved(root: str) -> list[dict]:
    try:
        return list(apps_sync.unsaved_documents(root) or [])
    except Exception:  # noqa: BLE001 - no app reachable = nothing open
        return []


def _view(path: str, rid: str) -> dict:
    with _open(path) as p:
        r = _refresh(p, _get(p, rid))
        current = p.branch()
        into, frm = _tip(p, r["into"]), _tip(p, r["from"])
        versions = {"from": _only_in(p, frm[1] if frm else None, into[1] if into else None),
                    "into": _only_in(p, into[1] if into else None, frm[1] if frm else None)}
        out = {**_public(r), "versions": versions, "plan": None, "plan_note": None,
               "overlaps": [], "overlaps_more": 0, "overlaps_unchecked": [], "checks": [],
               "can_merge": False, "needs": []}
        if r["state"] != "open":
            return out
        on_target = into is not None and _key(current) == _key(into[0])
        overlaps, more, unchecked = _overlaps(path, p, r)
        root = str(p.root)
    plan, note = None, None
    if not on_target:
        note = f"The merge is worked out on option '{r['into']}': switch to it to see it."
    else:
        try:
            plan = combine.plan(path, r["from"], "option")
        except ProjectError as e:
            note = str(e)
    checks = [{"key": "on_target", "ok": on_target,
               "text": f"You're on option '{r['into']}'." if on_target
               else f"Switch to option '{r['into']}' to merge."}]
    choices = r.get("choices") or {}
    if plan is None:
        checks.append({"key": "conflicts", "ok": False,
                       "text": f"What to decide shows once you're on option '{r['into']}'."
                       if not on_target else (note or "The merge couldn't be worked out.")})
    else:
        conf = plan["conflicts"]
        todo = [c for c in conf if choices.get(c["key"]) not in c["options"]]
        if not conf:
            text = "Nothing to decide."
        elif not todo:
            text = f"All {_plural(len(conf), 'thing', 'things')} to decide are decided." \
                if len(conf) > 1 else "The one thing to decide is decided."
        else:
            what = "; ".join(c["description"].rstrip(".") for c in todo[:3])
            more_txt = f"; and {len(todo) - 3} more" if len(todo) > 3 else ""
            text = (f"{len(todo)} of {_plural(len(conf), 'thing is', 'things are')} still to "
                    f"decide: {what}{more_txt}.")
        checks.append({"key": "conflicts", "ok": not todo, "text": text})
    acked = set(r.get("acknowledged") or [])
    left = [o for o in overlaps if o["key"] not in acked]
    if not overlaps:
        text = "No new objects overlap in the plan."
    elif not left:
        text = ("The overlap was looked at." if len(overlaps) == 1
                else f"All {len(overlaps)} overlaps were looked at.")
    else:
        text = (f"{_plural(len(left), 'place', 'places')} where new work from both options "
                f"overlaps in the plan: look at {'it' if len(left) == 1 else 'them'} first.")
    checks.append({"key": "overlaps", "ok": not left, "text": text})
    docs = _unsaved(root)
    checks.append({"key": "open_documents", "ok": not docs,
                   "text": "No open document has unsaved changes." if not docs else
                   "Save these in their app first: "
                   + ", ".join(f"{d.get('path')} ({d.get('app')})" for d in docs) + "."})
    needs = [c["text"] for c in checks if not c["ok"]]
    if plan is not None and plan.get("already_included"):
        needs.append(f"Everything in '{r['from']}' is already in '{r['into']}': close this "
                     "request.")
    out.update(plan=plan, plan_note=note, overlaps=overlaps, overlaps_more=more,
               overlaps_unchecked=unchecked, checks=checks, needs=needs,
               can_merge=not needs)
    return out


# ------------------------------------------------------------------ public

def open_request(path: str, source: str, title: str = "") -> dict:
    """See the module docstring."""
    with _open(path, write=True) as p:
        if p.head() is None:
            raise ProjectError(project._NO_VERSIONS)
        into = p.branch()
        bmap = p.branches_map()
        hit = p.find(bmap, source or "")
        if not (source or "").strip():
            raise ProjectError("Say which option to merge in.")
        if not hit:
            raise ProjectError(f"There is no option called '{source.strip()}'. Options: "
                               f"{_list(sorted(bmap, key=_key))}.")
        frm, (ref, tip) = hit
        if ref == p.branch_ref():
            raise ProjectError("That is the option you're on already.")
        if combine._contains(p.repo, p.head(), tip):
            raise ProjectError(f"Everything in '{frm}' is already in '{into}'.")
        existing = [r for r in _requests(p) if r.get("state") == "open"
                    and _key(r.get("from", "")) == _key(frm)
                    and _key(r.get("into", "")) == _key(into)]
        if existing:
            rid = existing[0]["id"]
        else:
            nums = [int(_ID.fullmatch(r["id"]).group(1)) for r in _all(p)]
            rid = f"m{max(nums, default=0) + 1}"
            clean = " ".join((title or "").split())[:200]
            _save(p, {"id": rid, "title": clean or f'Merge "{frm}" into "{into}"',
                      "from": frm, "into": into, "state": "open",
                      "created": project._now_iso(), "author": project._full_name(),
                      "merged_version": None, "closed": None, "choices": {},
                      "acknowledged": [], "_merged_id": None})
    return _view(path, rid)


def view(path: str, id: str) -> dict:
    """See the module docstring."""
    return _view(path, _norm_id(id))


def list_requests(path: str, state: str = "open") -> list[dict]:
    """See the module docstring."""
    st = (state or "open").strip().lower()
    if st not in (*STATES, "all"):
        raise ProjectError(f"Unknown state '{state}'. Use open, merged, closed or all.")
    with _open(path) as p:
        return [{k: r.get(k) for k in ("id", "title", "from", "into", "state", "created",
                                       "merged_version")}
                for r in _requests(p) if st == "all" or r.get("state") == st]


def _open_only(r: dict, what: str) -> None:
    if r.get("state") != "open":
        raise ProjectError(f"Merge request {r['id']} is {r.get('state')}, so it can't be {what}.")


def decide(path: str, id: str, choices: dict[str, str] | None = None,
           acknowledge: list[str] | None = None) -> dict:
    """See the module docstring."""
    rid = _norm_id(id)
    v = _view(path, rid)
    _open_only(v, "changed")
    got = {str(k).strip(): str(c).strip().lower() for k, c in (choices or {}).items()}
    if got:
        if v["plan"] is None:
            raise ProjectError(v["plan_note"] or f"Switch to option '{v['into']}' first.")
        known = {c["key"]: c for c in v["plan"]["conflicts"]}
        unknown = sorted(k for k in got if k not in known)
        if unknown:
            raise ProjectError(f"These aren't things to decide in this merge: {_list(unknown)}.")
        bad = sorted(k for k, c in got.items() if c not in known[k]["options"])
        if bad:
            raise ProjectError("Choose " + "; ".join(
                f"{' / '.join(known[k]['options'])} for {k}" for k in bad) + ".")
    acks = [str(a).strip() for a in (acknowledge or []) if str(a).strip()]
    unknown = sorted({a for a in acks if a not in {o["key"] for o in v["overlaps"]}})
    if unknown:
        raise ProjectError(f"These aren't overlaps of this merge: {_list(unknown)}.")
    with _open(path, write=True) as p:
        r = _get(p, rid)
        _open_only(r, "changed")
        r["choices"] = {**(r.get("choices") or {}), **got}
        r["acknowledged"] = sorted(set(r.get("acknowledged") or []) | set(acks))
        _save(p, r)
    return _view(path, rid)


def merge(path: str, id: str, message: str = "", put_aside: bool = False) -> dict:
    """See the module docstring."""
    rid = _norm_id(id)
    v = _view(path, rid)
    _open_only(v, "merged")
    if not v["can_merge"]:
        raise ProjectError(f"Merge request {rid} can't be merged yet: " + " ".join(v["needs"]))
    plan = v["plan"]
    keys = {c["key"] for c in plan["conflicts"]}
    choices = {k: c for k, c in (v.get("choices") or {}).items() if k in keys}
    msg = message.strip() or f'Merge request {rid}: "{v["from"]}" into "{v["into"]}"'
    result = combine.apply(path, plan["token"], choices, msg, put_aside)
    with _open(path, write=True) as p:
        r = _get(p, rid)
        r.update(state="merged", merged_version=result["commit"]["short"],
                 _merged_id=result["commit"]["id"])
        _save(p, r)
    return {"request": _view(path, rid), "result": result}


def close(path: str, id: str) -> dict:
    """See the module docstring."""
    rid = _norm_id(id)
    with _open(path, write=True) as p:
        r = _refresh(p, _get(p, rid))
        if r["state"] == "merged":
            raise ProjectError(f"Merge request {rid} is already merged, so it can't be closed. "
                               "To take the merge back, undo it.")
        if r["state"] == "open":
            r.update(state="closed", closed=project._now_iso())
            _save(p, r)
    return _view(path, rid)


def reopen(path: str, id: str) -> dict:
    """See the module docstring."""
    rid = _norm_id(id)
    with _open(path, write=True) as p:
        r = _refresh(p, _get(p, rid))
        if r["state"] == "merged":
            raise ProjectError(f"Merge request {rid} is already merged.")
        if r["state"] == "closed":
            twin = [o for o in _requests(p) if o["id"] != rid and o.get("state") == "open"
                    and _key(o.get("from", "")) == _key(r["from"])
                    and _key(o.get("into", "")) == _key(r["into"])]
            if twin:
                raise ProjectError(f"Merge request {twin[0]['id']} is already open for "
                                   f"'{r['from']}' into '{r['into']}'.")
            r.update(state="open", closed=None)
            _save(p, r)
    return _view(path, rid)
