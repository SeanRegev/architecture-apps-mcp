"""Combine design options (Phase 5): bring the work of another option, or of one version, into
the current option. Users never hear "merge", "cherry-pick" or "rebase":
  combine an option   (git merge)        "take the facade from option B into this option"
  take one version     (git cherry-pick)  "from option B, take only the stair change"
  bring up to date     = combine the option this one started from ("update option B with what
                         was done on the main design since") - the same call, mode "option".

CONTRACT. `path` = any file/folder inside the project (as project.py). Uses project.py's
internals (_open, _Proj, _risky, _refuse, _changes, _short...) like storage_thin.py does, and
drawing_merge.merge3 for drawings both sides changed. Plain-language ProjectError for user
problems. Two steps, like tidying: plan (changes nothing but the plan file), then apply with the
plan's token, only after the user said yes and decided every conflict.

plan(path, source, mode="option") -> dict
  mode "option": source = an option name (or any version name); ours = the current option's last
    version (HEAD); theirs = source's version; base = their common version (dulwich
    find_merge_base on the first common ancestor).
    If theirs is already part of ours (base == theirs): "already_included": True, nothing to do.
    If ours is part of theirs (base == ours): every change is simply taken from theirs.
  mode "version": source = one version; theirs = it; base = its first parent (error for the
    first version of the project: "That is the first version, so there is no change to take
    from it."); ours = HEAD. Only what that version itself changed is brought in.
  Per file (relative path; ignored files never count), with b/o/t the file's content id on each
  side (None = absent):
    o == t                 -> nothing to do
    o == b                 -> "take": theirs' file (or its removal) comes in
    t == b                 -> keep ours, nothing to do
    both changed           -> kind = drawing_compare.KINDS (".3dm" rhino, ".dxf" dxf):
                                drawing_merge.merge3(kind, b, o, t) (bytes from project.read_file)
                                "merged" -> listed under "merged" (with merge3's applied/layers)
                                "conflicts" -> object conflicts, key "<file>#<conflict id>"
                                "file_only" -> a FILE conflict with merge3's note
                              ".dwg" -> through its hidden DXF copies (dwg_copies, see below)
                              any other file (PDF, Revit...) -> a FILE conflict, key "<file>"
  -> {"token", "mode", "into": current option name, "from": {"name": option name or None,
      "version": short id, "message": that version's message}, "base": short id,
      "already_included": bool,
      "take": [files theirs changed and ours didn't],
      "merged": [{"file", "applied", "layers"}],
      "conflicts": [{"key", "file", "level": "file" | "object", "description",
                     "options": ["ours", "theirs", "both"] for file level (both = keep ours and
                                 also save theirs next to it as "<name> (<option or short id>)<ext>"),
                                ["ours", "theirs"] for object level,
                     "note": merge3's note for file level after an object merge was tried, or None,
                     **object level: merge3's conflict fields (what, type, layer, name, ours,
                       theirs)}],
      "summary": [plain English lines, at most 8: "Combining option 'B' into 'Main': 3 files come
                  in, 1 drawing combined object by object, 2 things to decide." then one line per
                  conflict (description), then "and N more to decide." if cut]}
  The plan is stored in <root>/.archgit/combine.json (one plan at a time; a new plan replaces it).
  token = first 12 hex of sha1 over (mode, ours id, theirs id, base id).
  Errors: not a project; no versions; unknown source; source is the current option itself
  ("That is the option you're on already.").

apply(path, token, choices=None, message="", put_aside=False) -> dict
  Refuses (ProjectError, plain) when: no plan / token differs from the stored plan ("make a new
  plan"); the current option's last version or theirs changed since the plan ("Something changed
  since the plan: make a new one."); any conflict key has no valid choice (lists what's missing,
  using the conflicts' descriptions); a file to be written or deleted has unsaved changes on disk
  and put_aside is False (project.py's safety rule: _risky/_refuse; with put_aside those changes
  are put aside first and the result says so).
  Then: write every "take" file (or delete it), every merged drawing (merge3 run again with the
  object choices, must return "merged"), file conflicts as chosen ("both": ours stays, theirs is
  written as the copy name, never overwriting an existing file: add " 2", " 3"...).
  Merged bytes are written atomically into the project folder, then stored as contents.
  A new version is saved on the current option: mode "option" -> parents [ours, theirs] (a
  combined version), mode "version" -> parents [ours]. message default:
    option : 'Combined option "<from name>" into "<into>"'   (version source: 'Combined version <short> into "<into>"')
    version: 'Took "<that version's message>" from option "<name>"' (no option -> 'from version <short>')
  The operation is recorded in the operation log (op "combine") with a snapshot first, so
  project.undo_last_operation() undoes it completely (files and refs). The plan file is removed.
  -> {"commit": {**describe, "branch", "added", "changed", "deleted"},
      "written": [files], "deleted": [files], "copies": [files saved as "both" copies],
      "merged": [{"file", "applied", "layers", "renumbered"}],
      "put_aside": stash info or None}

DETAILS DECIDED WHILE IMPLEMENTING (safest readings of the contract)
  - Names: in mode "option" "from.name" is the option only when `source` is exactly an option
    name; "B~2", a version id or an approval give None (message 'Combined version <short>...').
    In mode "version" "from.name" is the option the version comes from: the option named in
    `source` ("B", "B~1"); for a version id or approval, the first OTHER option (sorted by name,
    ignoring case) whose history holds that version; else None (message '... from version <short>').
    `source` naming the current option (or "HEAD") is refused in mode "option" ("That is the
    option you're on already."); in mode "version" it is simply already included.
  - "already_included" is True when theirs is already in ours' history, and in mode "version"
    also when nothing would change (this option already has those changes). apply then refuses
    plainly ("nothing to combine"). In mode "option" a combine that changes no file still saves
    a combined version (it records that the option was brought in).
  - No common version (histories made elsewhere): base = None and every file counts as added.
  - "both" is offered for a file conflict only when the file exists on both sides (keeping
    "both" of a removed file means nothing); otherwise options are ["ours", "theirs"].
  - Descriptions: file level "<file>: changed in this option, removed in the other option."
    ("... in that version." in mode "version"); object level: merge3's description as it is
    (the drawing is in "file"). Summary line 1 counts "drawings combined object by object" =
    the drawings listed under "merged" (a drawing with object conflicts counts only as things
    to decide).
  - A drawing bigger than drawing_compare.MAX_BYTES is a FILE conflict with NOTE_TOO_BIG; one
    whose base content was thinned out is passed to merge3 with base None (-> NOTE_NOT_THREE).
    If merge3 raises anything unexpectedly, the drawing is a FILE conflict with the note
    _MERGE_FAILED ("couldn't be combined object by object, so it is combined as a whole file"):
    nothing is lost, the user picks a side. In apply, a drawing merged at plan time whose merge3
    no longer returns "merged" is refused ("couldn't be combined as planned: make a new plan").
  - choices: every key of the plan needs a valid value (values are trimmed, any case); keys that
    aren't in the plan are refused too (a typo must never pass silently).
  - The copy name for "both" is cleaned of characters a file name can't hold (slashes, : * ? " < > |
    become "-"); " 2", " 3"... are added while the name exists on disk or in the new version
    (compared without regard to case).
  - Merged drawings: their bytes are stored as contents first, then every file (taken, merged,
    copies) is written by the engine's atomic write (temp file + os.replace), which puts back
    what it already changed if a write fails. Files with unsaved changes that the combine
    doesn't touch stay as they are (still unsaved; the new version is built from ours, not from
    the disk). Ignored files are never counted, written or deleted.
  - Staleness: apply refuses when the current option changed (other option switched to, or its
    last version moved), or, when `from.name` came from an option named in `source` in mode
    "option", that option's last version moved or the option is gone.
  - Mode "version" with choices that change nothing is refused (no empty version is saved).
  - DWG both sides changed (fix 2): when every existing side (base, ours, theirs) has a hidden
    DXF copy (dwg_copies.dxf_for), merge3("dxf", copies...) decides like for a DXF: "merged" /
    object "conflicts" (same keys and choices as DXF) / "file_only". A side without a copy -> a
    FILE conflict with note None, as before copies existed. A result that needs a DWG written
    ("merged" or "conflicts") also needs AutoCAD reachable at plan time
    (dwg_copies.require_autocad); if not -> a FILE conflict with dwg_copies.NEEDS_AUTOCAD as its
    note. At apply, the combined DXF becomes a DWG through AutoCAD (dwg_copies.dwg_bytes, in the
    format of ours' DWG; the DXF is stored as the new DWG's copy) BEFORE anything is written; if
    AutoCAD can't do it, apply refuses plainly ("'<file>' wasn't combined, nothing changed: ...")
    and nothing changes. The DWG then goes through the same safe write as any merged drawing.
  - Result "written" = files whose content on disk changed (taken, chosen "theirs", merged),
    copies are listed only under "copies".
"""

from __future__ import annotations

import contextlib
import hashlib
import re
from pathlib import Path

from dulwich.graph import find_merge_base
from dulwich.objects import Blob

from . import drawing_compare, drawing_merge, dwg_copies, project
from .project import ProjectError, _changes, _ignored, _key, _list, _open, _refuse, _risky, _short

PLAN_FILE = "combine.json"
MODES = ("option", "version")
MAX_SUMMARY = 8
_STALE = "Something changed since the plan: make a new one."
_NO_PLAN = "There is no plan to combine with that id: make a new plan."
_BAD_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_MERGE_FAILED = ("This drawing couldn't be combined object by object, so it is combined as a "
                 "whole file.")


# ------------------------------------------------------------------ small helpers

def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _token(mode: str, ours: bytes, theirs: bytes, base: bytes | None) -> str:
    raw = "\0".join([mode, ours.decode(), theirs.decode(), base.decode() if base else ""])
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


def _word(b, s) -> str:
    """How one side changed a file since the base: added / removed / changed."""
    if s is None:
        return "removed"
    return "added" if b is None else "changed"


def _read(p, sha: str | None, limit: int | None = None) -> bytes | None:
    """The bytes of content `sha` (None for an absent file). Raises _TooBig over `limit`."""
    if sha is None:
        return None
    chunks, n = [], 0
    for data in p._blob_chunks(sha):
        n += len(data)
        if limit is not None and n > limit:
            raise _TooBig
        chunks.append(data)
    return b"".join(chunks)


class _TooBig(Exception):
    pass


def _option_of(p, source: str) -> tuple[str, bytes] | None:
    """(option name, its ref) when `source` (or its part before "~") names an option."""
    m = re.fullmatch(r"(.+?)~(\d*)", (source or "").strip())
    base = m.group(1) if m else (source or "").strip()
    hit = p.find(p.branches_map(), base)
    return (hit[0], hit[1][0]) if hit else None


def _contains(repo, tip: bytes, cid: bytes) -> bool:
    """Is version `cid` in the history of `tip` (or `tip` itself)?"""
    return tip == cid or cid in find_merge_base(repo, [tip, cid])


def _copy_name(p, rel: str, label: str, taken: set[str]) -> str:
    folder, _, name = rel.rpartition("/")
    stem, ext = (name[:-len(Path(name).suffix)], Path(name).suffix) if Path(name).suffix \
        else (name, "")
    label = _BAD_NAME.sub("-", label).strip() or "other"
    n = 1
    while True:
        cand = f"{stem} ({label}){'' if n == 1 else ' ' + str(n)}{ext}"
        cand = f"{folder}/{cand}" if folder else cand
        if _key(cand) not in taken and not p.abs(cand).exists():
            return cand
        n += 1


# ------------------------------------------------------------------ working out what to do

def _sides(p, source: str, mode: str) -> dict:
    """ours, theirs, base and names for a combine (raises the plain errors)."""
    if mode not in MODES:
        raise ProjectError(f"Unknown way to combine '{mode}'. Use option or version.")
    if not (source or "").strip():
        raise ProjectError("Say which option (or version) to bring in.")
    ours = p.head()
    if ours is None:
        raise ProjectError(project._NO_VERSIONS)
    into = p.branch()
    opt = _option_of(p, source)
    is_head = re.fullmatch(r"head(~\d*)?", source.strip().lower()) is not None
    if mode == "option" and ((opt and opt[1] == p.branch_ref()) or is_head):
        raise ProjectError("That is the option you're on already.")
    theirs = p.resolve(source)
    tc = p.obj(theirs)
    watch = None  # an option whose last version must not move before apply
    if mode == "option":
        bases = find_merge_base(p.repo, [ours, theirs])
        base = bases[0] if bases else None
        exact = opt is not None and not re.search(r"~\d*$", source.strip())
        name = opt[0] if exact else None
        if exact:
            watch = (opt[1].decode(), theirs.decode())
        included = base == theirs
    else:
        if not tc.parents:
            raise ProjectError("That is the first version, so there is no change to take from it.")
        base = tc.parents[0]
        if opt and opt[1] != p.branch_ref():
            name = opt[0]
        else:
            name = None
            for n in sorted(p.branches_map(), key=_key):
                ref, tip = p.branches_map()[n]
                if ref != p.branch_ref() and _contains(p.repo, tip, theirs):
                    name = n
                    break
        included = _contains(p.repo, ours, theirs)
    return {"mode": mode, "ours": ours, "theirs": theirs, "base": base, "into": into,
            "name": name, "message": project._s(tc.message), "included": included,
            "watch": watch, "branch_ref": p.branch_ref().decode()}


def _classify(p, s: dict) -> dict:
    """Per file: what comes in, which drawings both sides changed, which are plain conflicts."""
    b = p.commit_files(s["base"]) if s["base"] else {}
    o = p.commit_files(s["ours"])
    t = p.commit_files(s["theirs"])
    take, both = [], []
    for f in sorted(set(b) | set(o) | set(t)):
        if _ignored(f, False, p.pats):
            continue
        bs, os_, ts = b.get(f), o.get(f), t.get(f)
        if os_ == ts or ts == bs:
            continue
        if os_ == bs:
            take.append(f)
        else:
            both.append(f)
    return {"b": b, "o": o, "t": t, "take": take, "both": both}


def _merge(p, kind: str, f: str, cl: dict, choices: dict | None = None) -> dict:
    """merge3 on one drawing both sides changed; never raises (file_only with a note)."""
    limit = drawing_compare.MAX_BYTES
    try:
        ob = _read(p, cl["o"].get(f), limit)
        tb = _read(p, cl["t"].get(f), limit)
        try:
            bb = _read(p, cl["b"].get(f), limit)
        except ProjectError:  # base contents thinned out: only whole files then
            bb = None
    except _TooBig:
        return {"status": "file_only", "note": drawing_compare.NOTE_TOO_BIG}
    try:
        return drawing_merge.merge3(kind, bb, ob, tb, choices)
    except Exception:  # noqa: BLE001 - a drawing that can't be combined is combined as a file
        return {"status": "file_only", "note": _MERGE_FAILED}


def _merge_dwg(p, f: str, cl: dict, choices: dict | None = None, plan: bool = True) -> dict:
    """A DWG both sides changed, through the hidden DXF copies (dwg_copies): merge3("dxf") on the
    copies. At plan time a result that needs a DWG written also needs AutoCAD reachable (else a
    file conflict with NEEDS_AUTOCAD); never raises."""
    root = str(p.root)
    sides = []
    for side in ("b", "o", "t"):
        sha = cl[side].get(f)
        if sha is None:
            sides.append(None)
            continue
        try:
            data = dwg_copies.dxf_for(root, sha)
        except Exception:  # noqa: BLE001 - no copy
            data = None
        if data is None:  # saved while not open in AutoCAD: a whole file, as before
            return {"status": "file_only", "note": None}
        if len(data) > drawing_compare.MAX_BYTES:
            return {"status": "file_only", "note": drawing_compare.NOTE_TOO_BIG}
        sides.append(data)
    try:
        res = drawing_merge.merge3("dxf", sides[0], sides[1], sides[2], choices)
    except Exception:  # noqa: BLE001
        return {"status": "file_only", "note": _MERGE_FAILED}
    if plan and res.get("status") in ("merged", "conflicts"):
        try:
            dwg_copies.require_autocad()
        except drawing_compare.CompareError as e:
            return {"status": "file_only", "note": str(e)}
    return res


def _work(p, s: dict) -> dict:
    """The full plan content (without token/summary)."""
    cl = _classify(p, s)
    other = "in that version" if s["mode"] == "version" else "in the other option"
    merged, conflicts, objs = [], [], {}
    for f in cl["both"]:
        kind = drawing_compare.KINDS.get(Path(f).suffix.lower())
        if kind in ("rhino", "dxf"):
            res = _merge(p, kind, f, cl)
        elif kind == "dwg":
            res = _merge_dwg(p, f, cl)
        else:
            res = {"status": "file_only", "note": None}
        if res.get("status") == "merged":
            merged.append({"file": f, "applied": res.get("applied"), "layers": res.get("layers")})
            objs[f] = []
            continue
        if res.get("status") == "conflicts":
            objs[f] = []
            for c in res.get("conflicts") or []:
                objs[f].append(c["id"])
                conflicts.append({
                    "key": f"{f}#{c['id']}", "file": f, "level": "object",
                    "description": c.get("description", ""),
                    "options": ["ours", "theirs"], "note": None,
                    **{k: c.get(k) for k in ("what", "type", "layer", "name", "ours", "theirs")}})
            continue
        bs, os_, ts = cl["b"].get(f), cl["o"].get(f), cl["t"].get(f)
        conflicts.append({
            "key": f, "file": f, "level": "file",
            "description": f"{f}: {_word(bs, os_)} in this option, {_word(bs, ts)} {other}.",
            "options": ["ours", "theirs", "both"] if os_ and ts else ["ours", "theirs"],
            "note": res.get("note")})
    return {"cl": cl, "take": cl["take"], "merged": merged, "conflicts": conflicts, "objs": objs}


def _summary(s: dict, w: dict, included: bool) -> list[str]:
    into = s["into"]
    if s["mode"] == "option":
        what = f"option '{s['name']}'" if s["name"] else f"version {_short(s['theirs'])}"
        if included:
            return [f"'{into}' already has everything from {what}, so there is nothing to combine."]
        head = f"Combining {what} into '{into}'"
    else:
        frm = f" from option '{s['name']}'" if s["name"] else ""
        what = f"version {_short(s['theirs'])} (\"{s['message'].strip()}\"){frm}"
        if included:
            return [f"'{into}' already has the changes of {what}, so there is nothing to take."]
        head = f"Taking {what} into '{into}'"
    n_take, n_merge, n_dec = len(w["take"]), len(w["merged"]), len(w["conflicts"])
    first = (f"{head}: {_plural(n_take, 'file comes', 'files come')} in, "
             f"{_plural(n_merge, 'drawing')} combined object by object, "
             f"{_plural(n_dec, 'thing')} to decide.")
    lines = [d["description"] for d in w["conflicts"]]
    if len(lines) > MAX_SUMMARY - 1:
        more = len(lines) - (MAX_SUMMARY - 2)
        lines = lines[:MAX_SUMMARY - 2] + [f"and {more} more to decide."]
    return [first, *lines]


def _plan_path(p) -> Path:
    return p.gd / PLAN_FILE


# ------------------------------------------------------------------ public

def plan(path: str, source: str, mode: str = "option") -> dict:
    """See the module docstring."""
    with _open(path, write=True) as p:
        s = _sides(p, source, mode)
        if s["included"]:
            w = {"take": [], "merged": [], "conflicts": [], "objs": {}}
        else:
            w = _work(p, s)
            if mode == "version" and not (w["take"] or w["merged"] or w["conflicts"]):
                s["included"] = True
        token = _token(mode, s["ours"], s["theirs"], s["base"])
        out = {"token": token, "mode": mode, "into": s["into"],
               "from": {"name": s["name"], "version": _short(s["theirs"]),
                        "message": s["message"]},
               "base": _short(s["base"]), "already_included": s["included"],
               "take": list(w["take"]), "merged": w["merged"], "conflicts": w["conflicts"],
               "summary": _summary(s, w, s["included"])}
        stored = {"token": token, "mode": mode, "ours": s["ours"].decode(),
                  "theirs": s["theirs"].decode(),
                  "base": s["base"].decode() if s["base"] else None,
                  "branch_ref": s["branch_ref"], "watch": s["watch"], "name": s["name"],
                  "into": s["into"], "already_included": s["included"],
                  "conflicts": [{"key": c["key"], "file": c["file"], "level": c["level"],
                                 "options": c["options"], "description": c["description"],
                                 "id": c["key"][len(c["file"]) + 1:]
                                 if c["level"] == "object" else None}
                                for c in w["conflicts"]],
                  "objs": w["objs"]}
        project._write_json(_plan_path(p), stored)
        return out


def _check_choices(stored: dict, choices: dict | None) -> dict[str, str]:
    got = {str(k): str(v).strip().lower() for k, v in (choices or {}).items()}
    known = {c["key"]: c for c in stored["conflicts"]}
    unknown = sorted(k for k in got if k not in known)
    if unknown:
        raise ProjectError(f"These aren't things to decide in this plan: {_list(unknown)}. "
                           "Use the keys the plan lists.")
    bad = [c for k, c in known.items() if got.get(k) not in c["options"]]
    if bad:
        what = "; ".join(f"{c['description'].rstrip('.')} ({' / '.join(c['options'])})"
                         for c in bad[:8])
        more = f" and {len(bad) - 8} more" if len(bad) > 8 else ""
        raise ProjectError(f"Please decide these first: {what}{more}.")
    return got


def apply(path: str, token: str, choices: dict[str, str] | None = None, message: str = "",
          put_aside: bool = False) -> dict:
    """See the module docstring."""
    with _open(path, write=True) as p:
        stored = project._read_json(_plan_path(p), None)
        if not isinstance(stored, dict) or stored.get("token") != (token or "").strip():
            raise ProjectError(_NO_PLAN)
        ours, theirs = stored["ours"].encode(), stored["theirs"].encode()
        if (_s_ref(p) != stored["branch_ref"] or p.head() != ours):
            raise ProjectError(_STALE)
        watch = stored.get("watch")
        if watch and p.repo.refs.as_dict().get(watch[0].encode()) != watch[1].encode():
            raise ProjectError(_STALE)
        if stored.get("already_included"):
            raise ProjectError("This option already has everything from there, so there is "
                               "nothing to combine.")
        got = _check_choices(stored, choices)
        mode, name, into = stored["mode"], stored["name"], stored["into"]
        s = {"mode": mode, "ours": ours, "theirs": theirs,
             "base": stored["base"].encode() if stored["base"] else None}
        cl = _classify(p, s)
        o, t = cl["o"], cl["t"]
        new_files = dict(o)
        writes: dict[str, str] = {}
        deletes: list[str] = []
        copies: list[str] = []
        merged: list[dict] = []
        blobs: list[Blob] = []

        def take(f: str) -> None:
            if f in t:
                new_files[f] = writes[f] = t[f]
            else:
                new_files.pop(f, None)
                deletes.append(f)

        for f in cl["take"]:
            take(f)
        by_key = {c["key"]: c for c in stored["conflicts"]}
        file_level = {c["file"]: got[k] for k, c in by_key.items() if c["level"] == "file"}
        for f in cl["both"]:
            if f in file_level:
                choice = file_level[f]
                if choice == "theirs":
                    take(f)
                elif choice == "both":
                    label = name or _short(theirs)
                    taken = {_key(x) for x in new_files} | {_key(x) for x in writes}
                    cp = _copy_name(p, f, label, taken)
                    new_files[cp] = writes[cp] = t[f]
                    copies.append(cp)
                continue
            if f not in stored["objs"]:
                raise ProjectError(_STALE)  # pragma: no cover - same ids give the same files
            kind = drawing_compare.KINDS.get(Path(f).suffix.lower())
            ch = {c["id"]: got[k] for k, c in by_key.items()
                  if c["level"] == "object" and c["file"] == f}
            if kind == "dwg":
                res = _merge_dwg(p, f, cl, ch or None, plan=False)
            else:
                res = _merge(p, kind, f, cl, ch or None)
            if res.get("status") != "merged" or not isinstance(res.get("data"), bytes):
                raise ProjectError(f"'{f}' couldn't be combined as planned: make a new plan.")
            data = res["data"]
            if kind == "dwg":  # AutoCAD turns the combined copy back into a DWG (nothing written yet)
                try:
                    like = _read(p, o.get(f))[:6] if o.get(f) else b""
                    data = dwg_copies.dwg_bytes(str(p.root), data, like)
                except drawing_compare.CompareError as e:
                    raise ProjectError(f"'{f}' wasn't combined, nothing changed: {e}") from None
            blob = Blob.from_string(data)
            blobs.append(blob)
            sha = blob.id.decode()
            new_files[f] = writes[f] = sha
            merged.append({"file": f, "applied": res.get("applied"), "layers": res.get("layers"),
                           "renumbered": list(res.get("renumbered") or [])})
        if mode == "version" and new_files == o:
            raise ProjectError("With these choices nothing would change, so there is no version "
                               "to save.")
        merged_ids = {b.id.decode() for b in blobs}
        if any(sha not in merged_ids and not p.has(sha) for sha in writes.values()):
            raise ProjectError(project.CONTENT_THINNED)  # refuse before touching anything
        head_files = p.tracked(o)
        disk = p.disk()
        risky = _risky(disk, head_files, [*writes, *deletes])
        risky = [r for r in risky if r not in copies]
        if risky and not put_aside:
            raise _refuse(risky)
        before = p.snapshot(disk)
        aside = None
        if risky:
            aside, disk = p.stash(disk, risky)
        for blob in blobs:  # merged drawings: stored as contents first, then written
            if not p.has(blob.id.decode()):
                p.repo.object_store.add_object(blob)
        written = sorted(f for f, sha in writes.items() if f not in copies and disk.get(f) != sha)
        deleted = sorted(f for f in deletes if f in disk)
        disk = p.apply(disk, writes, deletes)
        if message.strip():
            msg = message.strip()
        elif mode == "option":
            msg = (f'Combined option "{name}" into "{into}"' if name
                   else f'Combined version {_short(theirs)} into "{into}"')
        else:
            orig = project._s(p.obj(theirs).message).strip()
            msg = (f'Took "{orig}" from option "{name}"' if name
                   else f'Took "{orig}" from version {_short(theirs)}')
        parents = [ours, theirs] if mode == "option" else [ours]
        c = p.make_commit(p.build_tree(new_files), parents, msg)
        p.repo.refs[p.branch_ref()] = c.id
        result = {"commit": {**p.describe(c), "branch": p.branch(), **_changes(o, new_files)},
                  "written": written, "deleted": deleted, "copies": sorted(copies),
                  "merged": merged, "put_aside": aside}
        p.record("combine", f'{msg} (version {_short(c.id)})', before, disk)
        with contextlib.suppress(OSError):
            _plan_path(p).unlink()
        return result


def _s_ref(p) -> str:
    return p.branch_ref().decode()
