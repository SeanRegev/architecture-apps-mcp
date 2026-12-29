"""Tests for thinning old versions (storage_thin.py), on real temporary projects with faked time.

The scenario spans 200 days: options (one deleted long ago), approvals, automatic versions, a
put-aside change and the undo log. Every version changes `plan.dwg` (unique contents), `site.3dm`
never changes (shared by every version), so we know exactly which contents can go.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import random
import time
import zlib
from pathlib import Path

import pytest
from arch_apps_mcp.versions import project as pj
from arch_apps_mcp.versions import storage
from arch_apps_mcp.versions import storage_thin as st
from arch_apps_mcp.versions.sync import AUTO_AUTHOR, AUTO_MESSAGE
from arch_apps_mcp.versions.project import ProjectError
from dulwich.objects import Blob
from dulwich.pack import (
    OFS_DELTA,
    REF_DELTA,
    Pack,
    UnpackedObject,
    create_delta,
    write_pack,
    write_pack_data,
    write_pack_index,
)
from dulwich.repo import Repo

TODAY = dt.datetime(2026, 6, 1, 12, 0)  # local time, a Monday
BASE = random.Random(7).randbytes(40_000)
SITE = random.Random(8).randbytes(30_000)


class Clock:
    def __init__(self):
        self.t = TODAY.timestamp()

    def at(self, days_ago: int, hour: int, minute: int = 0) -> None:
        day = (TODAY - dt.timedelta(days=days_ago)).date()
        self.t = dt.datetime(day.year, day.month, day.day, hour, minute).timestamp()

    def today(self) -> None:
        self.t = TODAY.timestamp()


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(time, "time", lambda: c.t)
    return c


def dwg(label: str) -> bytes:
    """Half shared with every other version (packs store it as a difference), half unique."""
    return BASE[:20_000] + random.Random(label).randbytes(20_000)


def outside(d: Path) -> dict:
    """Every file outside .archgit: contents and modification time."""
    out = {}
    for f in sorted(d.rglob("*")):
        rel = f.relative_to(d)
        if f.is_file() and pj.REPO_DIR not in rel.parts:
            out[rel.as_posix()] = (f.read_bytes(), f.stat().st_mtime_ns)
    return out


def files_now(d: Path) -> dict:
    return {k: v[0] for k, v in outside(d).items()}


class Scenario:
    def __init__(self, d: Path, clock: Clock):
        self.d, self.clock = d, clock
        self.ids: dict[str, str] = {}
        self.files: dict[str, dict] = {}

    def save(self, label, days, hour, minute=0, auto=False):
        self.clock.at(days, hour, minute)
        (self.d / "plan.dwg").write_bytes(dwg(label))
        if auto:
            r = pj.commit(str(self.d), AUTO_MESSAGE, author=AUTO_AUTHOR)
        else:
            r = pj.commit(str(self.d), f"version {label}")
        self.ids[label] = r["id"]
        self.files[label] = files_now(self.d)
        return r["id"]


def build(tmp_path: Path, clock: Clock) -> Scenario:
    d = tmp_path / "villa"
    d.mkdir()
    (d / "site.3dm").write_bytes(SITE)
    pj.init(str(d), "Villa")
    s = Scenario(d, clock)
    s.save("first", 200, 9)
    s.save("w180a", 180, 9)
    s.save("w180b", 180, 15)
    s.save("w122", 122, 10)          # Fri 30 Jan 2026 \ same ISO week
    s.save("w121", 121, 10)          # Sat 31 Jan 2026 /
    clock.at(100, 9)
    pj.create_branch(str(d), "Option C")
    s.save("c100a", 100, 10)
    s.save("c100b", 100, 11)
    clock.at(100, 12)
    pj.switch(str(d), "main")
    clock.at(95, 9)
    pj.delete_branch(str(d), "Option C")
    s.save("d60a", 60, 9)
    s.save("d60b", 60, 12)
    s.save("d60c", 60, 18)
    s.save("auto60", 60, 19, auto=True)
    clock.at(55, 9)
    pj.create_branch(str(d), "Option B", from_ref=s.ids["d60b"])
    s.save("b50a", 50, 9)
    s.save("b50b", 50, 10)
    clock.at(50, 11)
    pj.switch(str(d), "main")
    s.save("s31a", 31, 10)
    clock.at(31, 10, 30)
    (d / "notes.txt").write_bytes(b"an idea put aside")
    pj.stash_save(str(d), "idea")
    s.save("s31b", 31, 11)
    s.save("t30a", 30, 10)
    s.save("t30b", 30, 11)
    s.old_ops = len(pj.operations(str(d), 1000))
    clock.at(20, 9)
    pj.tag(str(d), "client approved", ref=s.ids["t30a"])
    s.save("r10a", 10, 9)
    s.save("auto10", 10, 10, auto=True)
    s.save("r10b", 10, 11)
    s.save("latest", 1, 9)
    clock.today()
    return s


THIN = {"w180a", "w122", "c100a", "d60a", "auto60", "b50a"}


def pack_everything(d: Path) -> None:
    """Move every loose object into one pack with deltas (like storage_pack would)."""
    gd = d / pj.REPO_DIR
    repo = Repo(str(gd))
    try:
        store = repo.object_store
        objs = [store[sha] for sha in list(store._iter_loose_objects())]
        write_pack(str(gd / "objects" / "pack" / "pack-test"), objs, repo.object_format,
                   deltify=True)
    finally:
        repo.close()
    for sub in (gd / "objects").iterdir():
        if len(sub.name) == 2:
            for f in sub.iterdir():
                f.unlink()
            sub.rmdir()


def check_kept_and_thinned(s: Scenario, thin: set[str]) -> None:
    d = str(s.d)
    for label, cid in s.ids.items():
        if label in thin:
            with pytest.raises(ProjectError) as e:
                pj.restore(d, cid)
            assert str(e.value) == pj.CONTENT_THINNED
            assert files_now(s.d) == s.files["latest"]  # nothing half-written
            continue
        r = pj.restore(d, cid)
        assert files_now(s.d) == s.files[label], label
        if r["restored"] or r["deleted"]:
            pj.undo_last_operation(d)
    assert files_now(s.d) == s.files["latest"]
    assert pj.status(d)["clean"]


@pytest.mark.parametrize("packed", [False, True])
def test_thin_whole_scenario(tmp_path, clock, packed):
    s = build(tmp_path, clock)
    d = str(s.d)
    gd = s.d / pj.REPO_DIR
    if packed:
        pack_everything(s.d)
        r = Repo(str(gd))
        fmt = r.object_format
        r.close()
        with Pack(str(gd / "objects" / "pack" / "pack-test"), object_format=fmt) as pk:
            assert any(u.pack_type_num == OFS_DELTA for u in pk.iter_unpacked())

    plan = st.plan_thin(d)
    by_id = {v: k for k, v in s.ids.items()}
    assert {by_id[t["id"]] for t in plan["thin"]} == THIN
    assert [t["id"] for t in plan["thin"]] == sorted(
        (t["id"] for t in plan["thin"]), key=lambda i: list(s.ids.values()).index(i),
        reverse=True)  # newest first
    assert set(plan["thin"][0]) == {"id", "short", "message", "date"}
    # versions of the deleted Option C don't count as kept (c100a is thinned, c100b complete)
    assert plan["keep"] == len(s.ids) - len(THIN) - 1
    assert plan["policy"] == st.DEFAULT_POLICY
    assert plan["snapshots_removed"] == s.old_ops
    assert plan["frees_bytes"] > 0
    assert plan["summary"].startswith("Thin 6 old in-between versions (frees about ")
    assert "everything from the last 14 days stay complete" in plan["summary"]
    assert f"Also clears {s.old_ops} undo steps older than 30 days." in plan["summary"]
    assert st.thinned(d) == []
    assert st.plan_thin(d)["token"] == plan["token"]  # planning changes nothing

    before_files = outside(s.d)
    objects_before = st._dir_size(gd / "objects")
    done = st.apply_thin(d, plan["token"])
    assert done["thinned"] == 6 and done["snapshots_removed"] == s.old_ops
    assert done["freed_bytes"] > 0
    assert st._dir_size(gd / "objects") < objects_before
    assert outside(s.d) == before_files  # nothing outside .archgit touched

    assert st.thinned(d) == [t["id"] for t in plan["thin"]]
    ops = pj.operations(d, 1)
    assert ops[0]["op"] == "thin"
    assert ops[0]["summary"].startswith("Thinned 6 old versions (freed ")
    assert f"cleared {s.old_ops} old undo steps" in ops[0]["summary"]
    with pytest.raises(ProjectError, match="too old to undo"):
        pj.undo_last_operation(d)
    # old undo steps: refs gone, entries marked
    raw = [json.loads(x) for x in (gd / "oplog.jsonl").read_text().splitlines()]
    expired = [e for e in raw if e.get("expired")]
    assert len(expired) == s.old_ops
    refs = Repo(str(gd))
    try:
        for e in raw:
            ref = f"refs/archgit/ops/{e['n']}".encode()
            if e.get("snapshot"):
                assert (ref in refs.refs) == (not e.get("expired"))
    finally:
        refs.close()

    if packed:
        packs = list((gd / "objects" / "pack").glob("*.pack"))
        assert [p.name for p in packs] != ["pack-test.pack"] and len(packs) == 1
        assert not list((gd / "objects" / "pack").glob("tmp_*"))

    # history and compare still work for thinned versions
    hist = pj.log(d, limit=100, ref=s.ids["d60a"])
    assert hist[0]["id"] == s.ids["d60a"] and hist[0]["changed"] == ["plan.dwg"]
    assert pj.diff(d, s.ids["d60a"], s.ids["latest"])["changed"] == ["plan.dwg"]
    assert len(pj.log(d, limit=100)) == 17

    check_kept_and_thinned(s, THIN)

    # the deleted option's newest version is still complete
    pj.restore(d, s.ids["c100b"])
    assert files_now(s.d) == s.files["c100b"]
    pj.undo_last_operation(d)
    # switching options works
    pj.switch(d, "Option B")
    assert files_now(s.d) == s.files["b50b"]
    pj.switch(d, "main")
    # the put-aside change comes back
    assert pj.stash_pop(d) == {"restored": ["notes.txt"], "conflicts": []}
    assert (s.d / "notes.txt").read_bytes() == b"an idea put aside"
    (s.d / "notes.txt").unlink()

    # a second plan has nothing left to do; the old token is stale
    with pytest.raises(ProjectError, match="history changed since the plan"):
        st.apply_thin(d, plan["token"])
    again = st.plan_thin(d)
    assert again["thin"] == [] and again["snapshots_removed"] == 0
    assert again["summary"].startswith("Nothing to thin right now.")
    assert again["keep"] == len(s.ids) - len(THIN) - 1
    n_ops = len(pj.operations(d, 1000))
    assert st.apply_thin(d, again["token"]) == {"thinned": 0, "freed_bytes": 0,
                                                "snapshots_removed": 0}
    assert len(pj.operations(d, 1000)) == n_ops  # nothing recorded
    with pytest.raises(ProjectError, match="make a new plan"):  # a token works once
        st.apply_thin(d, again["token"])

    u = storage.usage(d)
    assert u["thinned_versions"] == 6


def test_stale_and_bad_tokens(tmp_path, clock):
    s = build(tmp_path, clock)
    d = str(s.d)
    plan = st.plan_thin(d)
    s.save("newer", 0, 11)
    clock.today()
    with pytest.raises(ProjectError) as e:
        st.apply_thin(d, plan["token"])
    assert str(e.value) == "The history changed since the plan; make a new plan."
    for bad in ("", "nonsense", "1-2-3-4-short", "a-b-c-d-" + "0" * 32,
                "1-2-3--4-" + "0" * 32, plan["token"][:-1] + "x"):
        with pytest.raises(ProjectError, match="make a new plan"):
            st.apply_thin(d, bad)
    # a put-aside change also invalidates a plan
    plan = st.plan_thin(d)
    (s.d / "notes2.txt").write_text("x")
    pj.stash_save(d)
    with pytest.raises(ProjectError, match="make a new plan"):
        st.apply_thin(d, plan["token"])


def test_policy_overrides(tmp_path, clock):
    s = build(tmp_path, clock)
    d = str(s.d)
    gd = s.d / pj.REPO_DIR
    by_id = {v: k for k, v in s.ids.items()}
    # keep everything from the last 365 days: only automatic versions don't matter then
    plan = st.plan_thin(d, {"keep_all_days": 365, "snapshot_days": 365})
    assert plan["thin"] == [] and plan["policy"]["keep_all_days"] == 365
    assert "last 365 days" in plan["summary"] and plan["summary"].startswith("Nothing")
    # daily rule everywhere: w122 is now the newest of its own day
    plan = st.plan_thin(d, {"daily_until_days": 365})
    assert {by_id[t["id"]] for t in plan["thin"]} == THIN - {"w122"}
    # project file, flat or under "thin"; bad values there are ignored
    (gd / "storage.json").write_text(json.dumps({"thin": {"keep_all_days": 365,
                                                          "snapshot_days": "x"}}))
    plan = st.plan_thin(d)
    assert plan["policy"] == {**st.DEFAULT_POLICY, "keep_all_days": 365}
    (gd / "storage.json").write_text(json.dumps({"snapshot_days": 1000, "keep_all_days": -1}))
    plan = st.plan_thin(d)
    assert plan["policy"] == {**st.DEFAULT_POLICY, "snapshot_days": 1000}
    assert plan["snapshots_removed"] == 0
    assert plan["thin"] == []  # every undo snapshot holds the contents saved at that step
    (gd / "storage.json").write_text("not json")
    assert st.plan_thin(d)["policy"] == st.DEFAULT_POLICY
    # bad policies from the caller are refused plainly
    with pytest.raises(ProjectError, match="Unknown thinning rule: keep_months"):
        st.plan_thin(d, {"keep_months": 3})
    for bad in (-1, 1.5, True, "7"):
        with pytest.raises(ProjectError, match="whole number of days"):
            st.plan_thin(d, {"keep_all_days": bad})
    with pytest.raises(ProjectError, match="names and numbers"):
        st.plan_thin(d, [14])  # type: ignore[arg-type]
    # a custom policy travels in the token
    plan = st.plan_thin(d, {"daily_until_days": 365, "snapshot_days": 30})
    done = st.apply_thin(d, plan["token"])
    assert done["thinned"] == 5 and done["snapshots_removed"] == s.old_ops
    assert pj.operations(d, 1)[0]["summary"].startswith("Thinned 5 old versions (freed ")
    check_kept_and_thinned(s, THIN - {"w122"})


def test_only_snapshots_to_clear(tmp_path, clock):
    d = tmp_path / "small"
    d.mkdir()
    (d / "a.dwg").write_bytes(b"one")
    pj.init(str(d), "Small")
    clock.at(60, 9)
    pj.commit(str(d), "first")
    clock.at(59, 9)
    (d / "a.dwg").write_bytes(b"uncommitted work")
    pj.stash_save(str(d), "x")          # snapshot holds the uncommitted work
    pj.stash_pop(str(d))
    (d / "a.dwg").write_bytes(b"one")   # back to the saved version; the work is gone from disk
    clock.today()
    plan = st.plan_thin(str(d))
    assert plan["thin"] == [] and plan["snapshots_removed"] == 3
    assert plan["summary"].startswith("No versions need thinning; 3 undo steps older than "
                                      "30 days can be cleared (frees about ")
    assert plan["frees_bytes"] > 0  # the put-aside contents are no longer needed
    done = st.apply_thin(str(d), plan["token"])
    assert done == {"thinned": 0, "freed_bytes": done["freed_bytes"], "snapshots_removed": 3}
    assert pj.operations(str(d), 1)[0]["summary"].startswith(
        "Thinned 0 old versions (freed ")
    assert st.thinned(str(d)) == []
    # the engine refuses an expired undo step (drop the thin entry to reach it)
    s_lines = (d / pj.REPO_DIR / "oplog.jsonl").read_text().splitlines()
    (d / pj.REPO_DIR / "oplog.jsonl").write_text("\n".join(s_lines[:-1]) + "\n")
    with pytest.raises(ProjectError, match="too old to undo"):
        pj.undo_last_operation(str(d))


def test_recent_undo_keeps_deleted_option_and_snapshots(tmp_path, clock):
    """A recent undo step can bring back an option deleted 20 days ago: its newest version stays
    complete even though nothing else names it."""
    d = tmp_path / "p"
    d.mkdir()
    (d / "a.dwg").write_bytes(b"main 0")
    pj.init(str(d), "P")
    clock.at(100, 9)
    pj.commit(str(d), "first")
    pj.create_branch(str(d), "Idea")
    clock.at(99, 9)
    (d / "a.dwg").write_bytes(b"idea 1")
    idea1 = pj.commit(str(d), "idea 1")["id"]
    clock.at(99, 10)
    (d / "a.dwg").write_bytes(b"idea 2")
    idea2 = pj.commit(str(d), "idea 2")["id"]
    clock.at(99, 11)
    pj.switch(str(d), "main")
    clock.at(20, 9)
    pj.delete_branch(str(d), "Idea")
    clock.today()
    plan = st.plan_thin(str(d), {"daily_until_days": 0})
    assert [t["id"] for t in plan["thin"]] == [idea1]
    st.apply_thin(str(d), plan["token"])
    # pretend the deletion is undoable again: the option comes back complete
    gd = d / pj.REPO_DIR
    lines = (gd / "oplog.jsonl").read_text().splitlines()
    (gd / "oplog.jsonl").write_text("\n".join(lines[:-1]) + "\n")
    pj.undo_last_operation(str(d))
    pj.switch(str(d), "Idea")
    assert (d / "a.dwg").read_bytes() == b"idea 2"
    assert pj.branches(str(d))["current"] == "Idea" and idea2


def test_thinned_list_is_robust(tmp_path, clock):
    s = build(tmp_path, clock)
    d = str(s.d)
    gd = s.d / pj.REPO_DIR
    (gd / "thinned.json").write_text(json.dumps({"not": "a list"}))
    assert st.thinned(d) == []
    plan = st.plan_thin(d)
    st.apply_thin(d, plan["token"])
    ids = json.loads((gd / "thinned.json").read_text())
    (gd / "thinned.json").write_text(json.dumps(
        ids + [s.ids["latest"], "f" * 40, 5, "zz", ids[0]]))
    assert st.thinned(d) == [t["id"] for t in plan["thin"]]  # complete/unknown ids dropped
    # a version whose contents come back (same file saved again) is no longer thinned
    target = s.files["d60a"]["plan.dwg"]
    (s.d / "plan.dwg").write_bytes(target)
    pj.commit(d, "same as d60a again")
    assert s.ids["d60a"] not in st.thinned(d)
    pj.restore(d, s.ids["d60a"])
    assert files_now(s.d) == s.files["d60a"]


def test_not_a_project_and_empty_project(tmp_path, clock):
    with pytest.raises(ProjectError, match="not a tracked project"):
        st.plan_thin(str(tmp_path))
    with pytest.raises(ProjectError, match="not a tracked project"):
        st.thinned(str(tmp_path))
    d = tmp_path / "empty"
    d.mkdir()
    pj.init(str(d), "Empty")
    plan = st.plan_thin(str(d))
    assert plan["thin"] == [] and plan["keep"] == 0 and plan["frees_bytes"] == 0
    assert st.apply_thin(str(d), plan["token"])["thinned"] == 0
    assert st.thinned(str(d)) == []


def test_lock_is_taken(tmp_path, clock, monkeypatch):
    s = build(tmp_path, clock)
    plan = st.plan_thin(str(s.d))
    (s.d / pj.REPO_DIR / "lock").write_text("busy")
    monkeypatch.setattr(pj, "_LOCK_WAIT", 0.0)
    with pytest.raises(ProjectError, match="still in progress"):
        st.apply_thin(str(s.d), plan["token"])


def test_human_sizes():
    assert st._human(12) == "12 bytes"
    assert st._human(2048) == "2.0 KB"
    assert st._human(5 * 1024 * 1024) == "5.0 MB"
    assert st._human(int(1.25 * 1024 ** 3)) == "1.2 GB"


# ------------------------------------------------------------------ pack rewriting in detail

def _blob(data: bytes) -> Blob:
    return Blob.from_string(data)


def _make_pack(pdir: Path, fmt) -> dict[str, Blob]:
    """A pack with a REF delta whose base comes later, and an OFS delta on top of it:
    x = delta(y) [REF], y full, z = delta(x) [OFS], w full."""
    pdir.mkdir(parents=True, exist_ok=True)
    y = _blob(BASE + b"y")
    x = _blob(BASE + b"xx")
    z = _blob(BASE + b"xxz")
    w = _blob(b"standalone")
    recs = [
        UnpackedObject(REF_DELTA, delta_base=y.sha().digest(),
                       decomp_chunks=list(create_delta(y.as_raw_string(), x.as_raw_string())),
                       sha=x.sha().digest()),
        UnpackedObject(y.type_num, decomp_chunks=[y.as_raw_string()], sha=y.sha().digest()),
        UnpackedObject(REF_DELTA, delta_base=x.sha().digest(),
                       decomp_chunks=list(create_delta(x.as_raw_string(), z.as_raw_string())),
                       sha=z.sha().digest()),
        UnpackedObject(w.type_num, decomp_chunks=[w.as_raw_string()], sha=w.sha().digest()),
    ]
    with open(pdir / "pack-hand.pack", "wb") as f:
        entries, checksum = write_pack_data(f.write, iter(recs), fmt, num_records=4)
    with open(pdir / "pack-hand.idx", "wb") as f:
        write_pack_index(f, sorted((k, v[0], v[1]) for k, v in entries.items()), checksum)
    return {"x": x, "y": y, "z": z, "w": w}


def _read_pack(pdir: Path, fmt) -> dict[bytes, bytes]:
    out = {}
    for f in pdir.glob("*.pack"):
        with Pack(str(f.with_suffix("")), object_format=fmt) as pk:
            for sha in pk:
                out[sha] = pk[sha].as_raw_string()
    return out


@pytest.fixture
def fmt(tmp_path):
    Repo.init_bare(str(tmp_path / "r"), mkdir=True).close()
    r = Repo(str(tmp_path / "r"))
    try:
        return r.object_format
    finally:
        r.close()


def _read_loose(objdir: Path) -> dict[bytes, bytes]:
    out = {}
    for sub in objdir.iterdir():
        if len(sub.name) == 2:
            for f in sub.iterdir():
                raw = zlib.decompress(f.read_bytes())
                out[(sub.name + f.name).encode()] = raw[raw.index(b"\0") + 1:]
    return out


def test_loosen_pack_drops_a_delta_base(tmp_path, fmt):
    objdir = tmp_path / "objects"
    objs = _make_pack(objdir / "pack", fmt)
    st._loosen_pack(objdir, "pack-hand", {objs["y"].id.decode()}, fmt)
    got = _read_loose(objdir)
    assert set(got) == {objs[k].id for k in "xzw"}  # y (a delta base) is gone, x and z resolved
    assert all(got[objs[k].id] == objs[k].as_raw_string() for k in "xzw")
    assert list((objdir / "pack").iterdir()) == []


def test_loosen_pack_ref_deltas_and_dropping_everything(tmp_path, fmt):
    objdir = tmp_path / "objects"
    objs = _make_pack(objdir / "pack", fmt)
    st._loosen_pack(objdir, "pack-hand", {objs["z"].id.decode()}, fmt)
    got = _read_loose(objdir)
    assert set(got) == {objs[k].id for k in "xyw"}
    assert got[objs["x"].id] == objs["x"].as_raw_string()
    objdir2 = tmp_path / "o2"
    _make_pack(objdir2 / "pack", fmt)
    st._loosen_pack(objdir2, "pack-hand", {objs[k].id.decode() for k in "xyzw"}, fmt)
    assert _read_loose(objdir2) == {} and list((objdir2 / "pack").iterdir()) == []
    # a loose copy already there is kept as it is
    objdir3 = tmp_path / "o3"
    _make_pack(objdir3 / "pack", fmt)
    st._write_loose(objdir3, 3, objs["w"].as_raw_string(), objs["w"].id.decode())
    assert st._write_loose(objdir3, 3, objs["w"].as_raw_string(), objs["w"].id.decode()) is None
    st._loosen_pack(objdir3, "pack-hand", set(), fmt)
    assert len(_read_loose(objdir3)) == 4


def test_loosen_pack_failure_keeps_the_pack(tmp_path, fmt, monkeypatch):
    objdir = tmp_path / "objects"
    objs = _make_pack(objdir / "pack", fmt)
    real, calls = st._write_loose, []

    def broken(*a, **k):
        calls.append(1)
        if len(calls) == 2:
            raise OSError("disk full")
        return real(*a, **k)

    monkeypatch.setattr(st, "_write_loose", broken)
    with pytest.raises(ProjectError, match="didn't check out"):
        st._loosen_pack(objdir, "pack-hand", {objs["y"].id.decode()}, fmt)
    assert sorted(f.name for f in (objdir / "pack").iterdir()) == ["pack-hand.idx", "pack-hand.pack"]
    assert _read_loose(objdir) == {}  # what was written before the failure is gone again
    assert len(_read_pack(objdir / "pack", fmt)) == 4


def test_loosen_pack_catches_wrong_contents(tmp_path, fmt):
    objdir = tmp_path / "objects"
    (objdir / "pack").mkdir(parents=True)
    a, b = _blob(b"aaa"), _blob(b"bbb")
    rec = UnpackedObject(a.type_num, decomp_chunks=[a.as_raw_string()], sha=b.sha().digest())
    with open(objdir / "pack" / "pack-bad.pack", "wb") as f:
        entries, checksum = write_pack_data(f.write, iter([rec]), fmt, num_records=1)
    with open(objdir / "pack" / "pack-bad.idx", "wb") as f:
        write_pack_index(f, sorted((k, v[0], v[1]) for k, v in entries.items()), checksum)
    with pytest.raises(ProjectError):
        st._loosen_pack(objdir, "pack-bad", set(), fmt)
    assert (objdir / "pack" / "pack-bad.pack").exists() and _read_loose(objdir) == {}


def test_failed_pack_rewrite_leaves_project_intact(tmp_path, clock, monkeypatch):
    s = build(tmp_path, clock)
    pack_everything(s.d)
    plan = st.plan_thin(str(s.d))

    def broken(*a, **k):
        raise AssertionError("disk full")

    monkeypatch.setattr(st, "_write_loose", broken)
    with pytest.raises(ProjectError, match="didn't check out"):
        st.apply_thin(str(s.d), plan["token"])
    monkeypatch.undo()
    assert st.thinned(str(s.d)) == []
    assert pj.operations(str(s.d), 1)[0]["op"] != "thin"
    check_kept_and_thinned(s, set())
    assert sorted(os.listdir(s.d / pj.REPO_DIR / "objects" / "pack")) == ["pack-test.idx",
                                                                         "pack-test.pack"]


# ------------------------------------------------------------------ regressions (benchmark findings)

def _edit(data: bytes, r: random.Random) -> bytes:
    b = bytearray(data)
    for _ in range(3):
        p = r.randrange(len(b) - 3000)
        b[p:p + 1500] = r.randbytes(1500)
    p = r.randrange(len(b))
    b[p:p] = r.randbytes(3000)
    return bytes(b)


def test_thinning_a_compacted_history_never_makes_it_bigger(tmp_path, clock):
    """Finding 1+2: thinning packed contents grew the history (deltas rebuilt against far
    bases) and reported 0 freed. Now: smaller, and freed_bytes is exactly the real change."""
    from arch_apps_mcp.versions import storage_pack
    d = tmp_path / "p"
    d.mkdir()
    r = random.Random(5)
    data = r.randbytes(400_000)
    pj.init(str(d), "P")
    saved = {}
    for days in range(200, 0, -10):  # three versions a day: old in-between ones get thinned
        for hour in (9, 12, 15):
            clock.at(days, hour)
            data = _edit(data, r)
            (d / "model.3dm").write_bytes(data)
            saved[pj.commit(str(d), f"day {days} {hour}h")["id"]] = data
    clock.today()
    storage_pack.compact(str(d))
    objects = d / pj.REPO_DIR / "objects"
    before = st._dir_size(objects)
    plan = st.plan_thin(str(d))
    assert plan["thin"]
    done = st.apply_thin(str(d), plan["token"])
    after = st._dir_size(objects)
    assert after < before
    # the real change, give or take the operation's own small undo record (snapshot, tree)
    assert abs(done["freed_bytes"] - (before - after)) < 1024 and done["freed_bytes"] > 0
    assert storage_pack.loose_bytes(str(d)) < 1000  # what stays was packed again (the log adds a tree)
    gone = {t["id"] for t in plan["thin"]}
    for cid, content in saved.items():
        if cid in gone:
            with pytest.raises(ProjectError):
                pj.restore(str(d), cid)
        else:
            done_r = pj.restore(str(d), cid)
            assert (d / "model.3dm").read_bytes() == content
            if done_r["restored"]:
                pj.undo_last_operation(str(d))


def test_thin_reports_growth_honestly(tmp_path, clock, monkeypatch):
    s = build(tmp_path, clock)
    pack_everything(s.d)
    plan = st.plan_thin(str(s.d))
    sizes = iter([1000, 5000])
    monkeypatch.setattr(st, "_dir_size", lambda d: next(sizes))
    done = st.apply_thin(str(s.d), plan["token"])
    assert done["freed_bytes"] == -4000
    assert "took 3.9 KB more" in pj.operations(str(s.d), 1)[0]["summary"]
