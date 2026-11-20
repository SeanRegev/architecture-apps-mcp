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
snapshot) uses it. Works for loose and packed objects: a pack holding contents that go is taken
apart (what stays is written back as loose objects, each checked against its id, then the pack is
deleted) and compacted again with storage_pack (its encoder and memory limits).
Undo snapshots older than `snapshot_days` are removed too: their ref refs/archgit/ops/<n> is
deleted and their log entry gets "expired": true (project.undo_last_operation then refuses them with
a plain message; it already does for op "thin").
Thinning can't be undone: plan_thin only reports; apply_thin needs the plan's token, and the AI
must ask the user first. Recorded in the operation log as op "thin" (not undoable).

CONTRACT. `path` = any file/folder inside the project. JSON-safe results. Errors: ProjectError.
"""
from __future__ import annotations

import contextlib
import datetime as _dt
import hashlib
import json
import os
import re
import tempfile
import time
import zlib
from collections import deque
from pathlib import Path

from dulwich.objects import Commit, object_class
from dulwich.pack import load_pack_index
from dulwich.repo import Repo

from . import project, storage_pack
from .apps_sync import AUTO_AUTHOR, AUTO_MESSAGE
from .project import ProjectError

DEFAULT_POLICY = {"keep_all_days": 14, "daily_until_days": 90, "snapshot_days": 30}

_POLICY_FILE = "storage.json"   # optional per-project override: {"keep_all_days": 30, ...}
_THINNED_FILE = "thinned.json"  # full ids of versions thinned by apply_thin
_USED_FILE = "thin_used.json"   # tokens already applied (a token works once)
_DAY = 86400
_MAX_DAYS = 36500
_STALE = "The history changed since the plan; make a new plan."


# ------------------------------------------------------------------ small helpers

def _human(n: int) -> str:
    for unit, size in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if n >= size:
            return f"{n / size:.1f} {unit}"
    return f"{n} bytes"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _valid_days(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= _MAX_DAYS


def _policy(gd: Path, policy: dict | None) -> dict:
    """DEFAULT_POLICY, then .archgit/storage.json (valid values only), then `policy`."""
    out = dict(DEFAULT_POLICY)
    saved = project._read_json(gd / _POLICY_FILE, {})
    if isinstance(saved, dict):
        if isinstance(saved.get("thin"), dict):
            saved = saved["thin"]
        out.update({k: saved[k] for k in DEFAULT_POLICY if _valid_days(saved.get(k))})
    if policy is not None:
        if not isinstance(policy, dict):
            raise ProjectError("The thinning rules must be given as names and numbers of days.")
        unknown = sorted(set(policy) - set(DEFAULT_POLICY))
        if unknown:
            raise ProjectError(f"Unknown thinning rule: {', '.join(map(str, unknown))}. Rules: "
                               f"{', '.join(DEFAULT_POLICY)}.")
        for k, v in policy.items():
            if not _valid_days(v):
                raise ProjectError(f"The thinning rule '{k}' must be a whole number of days "
                                   "(0 or more).")
        out.update(policy)
    return out


def _local(ts: int) -> _dt.datetime:
    """A commit time in the computer's local time (days and weeks are counted there)."""
    return _dt.datetime.fromtimestamp(ts)


def _is_auto(c: Commit) -> bool:
    return (project._s(c.message).strip() == AUTO_MESSAGE
            or project._person(c.author) == AUTO_AUTHOR)


def _dir_size(d: Path) -> int:
    total = 0
    for dirpath, _, names in os.walk(d):
        for n in names:
            with contextlib.suppress(OSError):
                total += os.path.getsize(os.path.join(dirpath, n))
    return total


def _packs(p) -> tuple[dict[str, set[str]], dict[str, int]]:
    """({pack basename: {blob/object hex ids}}, {hex id: bytes it takes in packs})."""
    members: dict[str, set[str]] = {}
    sizes: dict[str, int] = {}
    pdir = p.objdir / "pack"
    if not pdir.is_dir():
        return members, sizes
    fmt = p.repo.object_format
    for f in sorted(pdir.iterdir()):
        idx_path = f.with_suffix(".idx")
        if f.suffix != ".pack" or not idx_path.is_file():
            continue
        idx = load_pack_index(str(idx_path), fmt)
        try:
            entries = sorted((off, sha) for sha, off, _ in idx.iterentries())
        finally:
            idx.close()
        end = f.stat().st_size - fmt.oid_length
        ids = members[f.stem] = set()
        for i, (off, sha) in enumerate(entries):
            nxt = entries[i + 1][0] if i + 1 < len(entries) else end
            h = sha.hex()
            ids.add(h)
            sizes[h] = sizes.get(h, 0) + max(0, nxt - off)
    return members, sizes


# ------------------------------------------------------------------ the analysis

class _Analysis:
    """Which versions keep their contents, which blobs go, and the plan's token."""

    def __init__(self, p, pol: dict, now: int, disk: dict[str, str]):
        self.p = p
        self.commits: dict[bytes, Commit | None] = {}
        self._blobs: dict[bytes, frozenset] = {}
        ops = p.ops()

        # undo snapshots: kept (recent), expiring now, expired by an earlier thinning
        snap_cut = now - pol["snapshot_days"] * _DAY
        kept_ops, self.expiring, old_ops = [], [], []
        for e in ops:
            if not e.get("snapshot"):
                continue  # "undo" entries have no snapshot
            if e.get("expired"):
                old_ops.append(e)
                continue
            c = self.get(e["snapshot"].encode())
            (self.expiring if c is not None and c.commit_time < snap_cut else kept_ops).append(e)

        # options: current branches + approvals + options deleted earlier (from the undo log)
        tips: dict[bytes, bytes] = {}
        for r, v in {**p.refs_in(b"refs/heads/"), **p.refs_in(b"refs/tags/")}.items():
            c = self.peel(v)
            if c is not None:
                tips[r] = c
        current = set(tips.values())
        current_refs = set(tips)
        op_roots: set[bytes] = set()
        for e in sorted(ops, key=lambda o: o.get("n", 0)):
            for r, v in (e.get("refs") or {}).items():
                c = self.peel(v.encode())
                if c is None:
                    continue
                op_roots.add(c)
                if r.encode() not in current_refs:
                    tips[r.encode()] = c  # a deleted option: its latest known tip
        reach_current = self.walk(current)
        self.versions = self.walk(set(tips.values()) | op_roots)

        # "always" rules
        keep = set(current)
        keep.update(cid for cid in self.versions if not self.commits[cid].parents)
        for e in kept_ops:
            if not e.get("undone"):  # an undo of this operation would bring these refs back
                for v in (e.get("refs") or {}).values():
                    c = self.peel(v.encode())
                    if c is not None and c not in reach_current:
                        keep.add(c)
        survivors: set[str] = set(disk.values())
        kept_stash: set[bytes] = set()
        for s in p.stashes() + [s for e in kept_ops for s in (e.get("stash") or [])]:
            if isinstance(s, dict) and isinstance(s.get("id"), str):
                kept_stash.add(s["id"].encode())
        for sid in kept_stash:
            c = self.get(sid)
            if c is None:
                continue
            survivors |= self.blobs(sid)
            for par in c.parents:
                if par in self.versions:
                    keep.add(par)
                else:
                    survivors |= self.blobs(par)
        for e in kept_ops:
            survivors |= self.blobs(e["snapshot"].encode())
            survivors |= self.tree_blobs(e.get("tree_after"))

        # time rules: everything recent; then newest per day / per ISO week of each option
        keep_cut = now - pol["keep_all_days"] * _DAY
        daily_cut = now - pol["daily_until_days"] * _DAY
        keep.update(cid for cid in self.versions if self.commits[cid].commit_time > keep_cut)
        for tip in tips.values():
            best: dict[tuple, tuple] = {}
            for i, cid in enumerate(self.history(tip)):
                c = self.commits[cid]
                if c.commit_time > keep_cut or _is_auto(c):
                    continue
                d = _local(c.commit_time)
                if c.commit_time > daily_cut:
                    key: tuple = ("day", d.date().isoformat())
                else:
                    key = ("week", *d.isocalendar()[:2])
                rank = (c.commit_time, -i)
                if key not in best or rank > best[key][0]:
                    best[key] = (rank, cid)
            keep.update(cid for _, cid in best.values())
        self.keep = keep
        for cid in keep:
            survivors |= self.blobs(cid)

        # what may go: contents of versions not kept, of expired snapshots, of dropped stashes
        candidates: set[str] = set()
        for cid in self.versions:
            if cid not in keep:
                candidates |= self.blobs(cid)
        for e in self.expiring + old_ops:
            candidates |= self.blobs(e["snapshot"].encode())
            candidates |= self.tree_blobs(e.get("tree_after"))
        for sid in p.refs_in(b"refs/archgit/stash/").values():
            if sid not in kept_stash:
                candidates |= self.blobs(sid)

        self.pack_members, pack_sizes = _packs(p)
        self.sizes: dict[str, int] = {}
        self._present: dict[str, bool] = {}
        self.dropped = {b for b in candidates - survivors if self.present(b, pack_sizes)}
        self.frees = sum(self.sizes[b] for b in self.dropped)
        self.thin = sorted((cid for cid in self.versions
                            if cid not in keep and self.blobs(cid) & self.dropped),
                           key=lambda cid: (self.commits[cid].commit_time, cid), reverse=True)
        self.complete = sum(1 for cid in reach_current  # versions of options and approvals
                            if not any(b in self.dropped or not self.present(b, pack_sizes)
                                       for b in self.blobs(cid)))

        refs = {}
        for name in sorted(p.repo.refs.allkeys()):
            v = p.repo.refs.read_ref(name)
            refs[project._s(name)] = project._s(v) if v is not None else None
        state = {"now": now, "policy": pol, "refs": refs, "stash": p.stashes(), "ops": len(ops)}
        digest = hashlib.sha256(json.dumps(state, sort_keys=True, ensure_ascii=True)
                                .encode()).hexdigest()[:32]
        self.token = "-".join(str(x) for x in (now, pol["keep_all_days"],
                                                pol["daily_until_days"], pol["snapshot_days"],
                                                digest))

    # ---- objects
    def get(self, cid: bytes) -> Commit | None:
        if cid not in self.commits:
            try:
                o = self.p.obj(cid)
            except (KeyError, ValueError):
                o = None
            self.commits[cid] = o if isinstance(o, Commit) else None
        return self.commits[cid]

    def peel(self, sha: bytes) -> bytes | None:
        try:
            sha = self.p.peel(sha)
        except (KeyError, ValueError):
            return None
        return sha if self.get(sha) is not None else None

    def walk(self, roots) -> set[bytes]:
        seen: set[bytes] = set()
        todo = list(roots)
        while todo:
            cid = todo.pop()
            if cid in seen or self.get(cid) is None:
                continue
            seen.add(cid)
            todo.extend(self.commits[cid].parents)
        return seen

    def history(self, tip: bytes) -> list[bytes]:
        """Commits of an option, nearest first (breadth first from its tip)."""
        order, seen, todo = [], set(), deque([tip])
        while todo:
            cid = todo.popleft()
            if cid in seen or self.get(cid) is None:
                continue
            seen.add(cid)
            order.append(cid)
            todo.extend(self.commits[cid].parents)
        return order

    def blobs(self, cid: bytes) -> frozenset:
        if cid not in self._blobs:
            c = self.get(cid)
            self._blobs[cid] = self.tree_blobs(c.tree.decode()) if c is not None else frozenset()
        return self._blobs[cid]

    def tree_blobs(self, tree: str | None) -> frozenset:
        if not tree:
            return frozenset()
        try:
            return frozenset(self.p.tree_files(tree.encode()).values())
        except (KeyError, ValueError):
            return frozenset()

    def present(self, h: str, pack_sizes: dict[str, int]) -> bool:
        if h not in self._present:
            size = pack_sizes.get(h, 0)
            found = h in pack_sizes
            with contextlib.suppress(OSError):
                size += self.p._loose(h).stat().st_size
                found = True
            self._present[h] = found
            self.sizes[h] = size
        return self._present[h]


# ------------------------------------------------------------------ thinning inside packs

def _write_loose(objdir: Path, type_num: int, content, sha: str) -> Path | None:
    """Store `content` as a loose object like the engine does (zlib level 1, 1 MiB pieces, temp
    file, fsync, rename), checking that it hashes to `sha`. -> the new file, or None if a loose
    copy is already there."""
    dest = objdir / sha[:2] / sha[2:]
    if dest.exists():
        return None
    header = object_class(type_num).type_name + b" %d\0" % len(content)
    h = hashlib.sha1(header)
    view = memoryview(content)
    fd, tmp = tempfile.mkstemp(dir=objdir, prefix="tmp_obj_")
    try:
        with os.fdopen(fd, "wb") as out:
            z = zlib.compressobj(1)
            out.write(z.compress(header))
            for i in range(0, len(content), 1 << 20):
                piece = view[i:i + (1 << 20)]
                h.update(piece)
                out.write(z.compress(piece))
            out.write(z.flush())
            out.flush()
            os.fsync(out.fileno())
        if h.hexdigest() != sha:
            raise ValueError(f"object {sha} reads back wrong")
        dest.parent.mkdir(exist_ok=True)
        os.replace(tmp, dest)
        return dest
    finally:
        view.release()
        with contextlib.suppress(OSError):
            os.unlink(tmp)


def _loosen_pack(objdir: Path, stem: str, drop_hex: set[str], fmt) -> None:
    """Take pack `stem` apart: every object it keeps is written back as a loose object (resolved
    one at a time with storage_pack's lean reader, checked against its id), then the pack goes.
    Compacting afterwards packs the kept objects again with fresh deltas. No pack is ever
    rewritten with differences against a base that is going (that made histories bigger).
    On any failure the loose copies written here are removed and the pack stays."""
    pdir = objdir / "pack"
    written: list[Path] = []
    try:
        with storage_pack._PackFile(str(pdir / stem), fmt) as pf:
            pf.cache = (-1, 0, bytearray())  # keep the last object: chains read in order
            entries = sorted((off, sha.hex()) for sha, off, _ in pf.idx.iterentries())
            for off, sha in entries:
                if sha in drop_hex:
                    continue
                type_num, content = pf.resolve(off)
                f = _write_loose(objdir, type_num, content, sha)
                content = None
                if f is not None:
                    written.append(f)
    except Exception:  # noqa: BLE001 - any failure: keep the pack, report plainly
        for f in written:
            with contextlib.suppress(OSError):
                f.unlink()
        raise ProjectError("Thinning stopped: a storage file didn't check out, so nothing was "
                           "removed from it. The history is unchanged there.") from None
    for ext in (".idx", ".pack", ".rev", ".bitmap", ".mtimes", ".keep"):  # the .idx first
        with contextlib.suppress(FileNotFoundError):
            (pdir / (stem + ext)).unlink()


# ------------------------------------------------------------------ public functions

def _parse_token(token) -> tuple[int, dict]:
    try:
        now, a, b, c, digest = str(token).strip().split("-")
        pol = {"keep_all_days": int(a), "daily_until_days": int(b), "snapshot_days": int(c)}
        if len(digest) != 32 or not all(_valid_days(v) for v in pol.values()):
            raise ValueError
        return int(now), pol
    except ValueError:
        raise ProjectError(_STALE) from None


def plan_thin(path: str, policy: dict | None = None) -> dict:
    """What thinning would do now (changes nothing).
    -> {"token": str (valid until the history changes), "policy": {...},
        "keep": n versions kept with contents, "thin": [{"id", "short", "message", "date"}],
        "frees_bytes": estimated bytes freed, "snapshots_removed": n,
        "summary": one plain line for the user}"""
    with project._open(path) as p:
        pol = _policy(p.gd, policy)
        a = _Analysis(p, pol, int(time.time()), p.disk())
        thin = [{k: d[k] for k in ("id", "short", "message", "date")}
                for d in (p.describe(a.commits[cid]) for cid in a.thin)]
    n, snaps, days = len(thin), len(a.expiring), pol["keep_all_days"]
    kept_text = (f"Approvals, the latest version of each option and everything from the last "
                 f"{_plural(days, 'day')} stay complete.")
    if n:
        summary = (f"Thin {n} old in-between version{'' if n == 1 else 's'} (frees about "
                   f"{_human(a.frees)}). {kept_text}")
        if snaps:
            summary += (f" Also clears {_plural(snaps, 'undo step')} older than "
                        f"{_plural(pol['snapshot_days'], 'day')}.")
    elif snaps:
        summary = (f"No versions need thinning; {_plural(snaps, 'undo step')} older than "
                   f"{_plural(pol['snapshot_days'], 'day')} can be cleared (frees about "
                   f"{_human(a.frees)}).")
    else:
        summary = f"Nothing to thin right now. {kept_text}"
    return {"token": a.token, "policy": pol, "keep": a.complete, "thin": thin,
            "frees_bytes": a.frees, "snapshots_removed": snaps, "summary": summary}


def apply_thin(path: str, token: str) -> dict:
    """Do the planned thinning (only after the user agreed).
    -> {"thinned": n versions, "freed_bytes": n, "snapshots_removed": n}
    Errors: token unknown or stale (history changed since the plan: plan again)."""
    now, pol = _parse_token(token)
    with project._open(path, write=True) as p:
        disk = p.disk()
        used = project._read_json(p.gd / _USED_FILE, [])
        used = used if isinstance(used, list) else []
        if token in used:
            raise ProjectError(_STALE)
        a = _Analysis(p, pol, now, disk)
        if a.token != token:
            raise ProjectError(_STALE)
        project._write_json(p.gd / _USED_FILE, ([token] + used)[:20])
        if not a.dropped and not a.expiring:
            return {"thinned": 0, "freed_bytes": 0, "snapshots_removed": 0}
        before = p.snapshot(disk)  # the thin entry's own snapshot (its blobs are all survivors)
        size_before = _dir_size(p.objdir)
        fmt = p.repo.object_format
        p.repo.close()  # Windows: no pack may stay mapped while it is deleted
        loosened = False
        try:
            for stem, members in sorted(a.pack_members.items()):
                if members & a.dropped:
                    _loosen_pack(p.objdir, stem, members & a.dropped, fmt)
                    loosened = True
            for h in sorted(a.dropped):
                loose = p._loose(h)
                with contextlib.suppress(FileNotFoundError):
                    loose.unlink()
                with contextlib.suppress(OSError):
                    loose.parent.rmdir()  # only when empty
        finally:
            p.repo = Repo(str(p.gd))
        if loosened:  # pack what stays again, with fresh differences (same lock)
            with contextlib.suppress(ProjectError):  # if not now, the next compact does it
                storage_pack.compact_open(p)
        # the real change (the operation's own few-hundred-byte undo record aside)
        freed = size_before - _dir_size(p.objdir)

        expire = {e["n"] for e in a.expiring}
        ops = p.ops()
        for e in ops:
            if e.get("n") in expire and e.get("snapshot") and not e.get("expired"):
                with contextlib.suppress(KeyError):
                    del p.repo.refs[f"refs/archgit/ops/{e['n']}".encode()]
                e["expired"] = True
        p.save_ops(ops)

        old = project._read_json(p.gd / _THINNED_FILE, [])
        old = [x for x in old if isinstance(x, str)] if isinstance(old, list) else []
        new = [cid.decode() for cid in a.thin]
        project._write_json(p.gd / _THINNED_FILE, new + [x for x in old if x not in set(new)])

        n = len(a.thin)
        change = f"freed {_human(freed)}" if freed >= 0 else f"took {_human(-freed)} more"
        summary = f"Thinned {_plural(n, 'old version')} ({change})"
        if expire:
            summary += f", cleared {_plural(len(expire), 'old undo step')}"
        p.record("thin", summary, before, disk)
        return {"thinned": n, "freed_bytes": freed, "snapshots_removed": len(expire)}


def thinned(path: str) -> list[str]:
    """Full ids of versions whose contents were thinned (newest first)."""
    with project._open(path) as p:
        ids = project._read_json(p.gd / _THINNED_FILE, [])
        if not isinstance(ids, list):
            return []
        found = []
        for h in dict.fromkeys(x for x in ids if isinstance(x, str)
                               and re.fullmatch(r"[0-9a-f]{40}", x)):
            try:
                c = p.obj(h.encode())
            except KeyError:
                continue
            if isinstance(c, Commit) and any(not p.has(b)
                                             for b in p.tree_files(c.tree).values()):
                found.append((c.commit_time, h))
        return [h for _, h in sorted(found, reverse=True)]
