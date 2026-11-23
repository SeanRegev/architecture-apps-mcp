"""Tests for the project version-control engine (project.py), on real temporary folders."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from arch_apps_mcp import project as pj
from arch_apps_mcp.project import ProjectError

DWG = b"AC1032\x00\x01\x02drawing\x00\xff"
RHINO = b"3D Geometry\x00\x00\x07model"


def make(tmp_path: Path, name: str = "proj") -> Path:
    d = tmp_path / name
    (d / "sub").mkdir(parents=True)
    (d / "plan.dwg").write_bytes(DWG)
    (d / "sub" / "model.3dm").write_bytes(RHINO)
    (d / "plan.bak").write_bytes(b"backup")
    return d


@pytest.fixture
def proj(tmp_path):
    d = make(tmp_path)
    pj.init(str(d), "Villa")
    pj.commit(str(d), "first")
    return d


# ------------------------------------------------------------------ init / find_project

def test_init_and_find(tmp_path):
    d = make(tmp_path)
    assert pj.find_project(str(d)) is None
    r = pj.init(str(d), "  Villa ")
    assert r == {"project": "Villa", "root": str(d.resolve()), "branch": "main",
                 "files": ["plan.dwg", "sub/model.3dm"]}
    assert pj.find_project(str(d / "sub" / "model.3dm")) == str(d.resolve())
    assert pj.find_project(str(d / "sub" / "gone" / "deleted.dwg")) == str(d.resolve())
    assert (d / ".archgit" / "HEAD").is_file()
    assert pj.operations(str(d)) == []
    with pytest.raises(ProjectError, match="nothing to undo"):
        pj.undo_last_operation(str(d))


def test_init_default_name_and_errors(tmp_path):
    d = make(tmp_path)
    assert pj.init(str(d), "")["project"] == "proj"
    with pytest.raises(ProjectError, match="already the project 'proj'"):
        pj.init(str(d), "x")
    with pytest.raises(ProjectError, match="inside the project 'proj'"):
        pj.init(str(d / "sub"), "x")
    with pytest.raises(ProjectError, match="doesn't exist"):
        pj.init(str(tmp_path / "missing"), "x")
    with pytest.raises(ProjectError, match="not a folder"):
        pj.init(str(d / "plan.dwg"), "x")


def test_sync_warning(tmp_path):
    d = make(tmp_path / "OneDrive - Studio")
    r = pj.init(str(d), "Synced")
    assert "OneDrive - Studio" in r["warning"]
    assert "warning" in pj.status(str(d))
    plain = make(tmp_path, "plain")
    assert "warning" not in pj.init(str(plain), "p")
    assert "warning" not in pj.status(str(plain))
    assert pj._sync_warning(Path("/Users/a/Dropbox/x"))


def test_not_a_project(tmp_path):
    with pytest.raises(ProjectError, match="not a tracked project"):
        pj.status(str(tmp_path))


# ------------------------------------------------------------------ ignore rules

def test_ignores_and_archignore(tmp_path):
    d = make(tmp_path)
    (d / "renders").mkdir()
    (d / "renders" / "r1.png").write_bytes(b"png")
    (d / "sub" / "renders").mkdir()
    (d / "sub" / "renders" / "r2.png").write_bytes(b"png")
    (d / "export").mkdir()
    (d / "export" / "a.pdf").write_bytes(b"pdf")
    (d / "sub" / "export").mkdir()
    (d / "sub" / "export" / "b.pdf").write_bytes(b"pdf")
    (d / "Thumbs.db").write_bytes(b"t")
    (d / "~$plan.dwg").write_bytes(b"lock")
    (d / "house.0001.rvt").write_bytes(b"rvt")
    (d / "house.rvt").write_bytes(b"rvt")
    (d / "notes.TMP").write_bytes(b"tmp")
    (d / "x.bak").mkdir()
    (d / "x.bak" / "inside.txt").write_bytes(b"i")
    (d / ".archignore").write_text("# comment\n\nrenders/\n/export/*.pdf\n!keep.png\n*.LOG\n")
    (d / "a.log").write_text("log")
    files = pj.init(str(d), "x")["files"]
    assert files == [".archignore", "house.rvt", "plan.dwg", "sub/export/b.pdf",
                     "sub/model.3dm"]
    pats = pj._load_patterns(d)
    assert pj._ignored("renders", True, pats)
    assert not pj._ignored("renders", False, pats)


def test_nested_project_and_symlink_skipped(tmp_path):
    d = make(tmp_path)
    inner = d / "inner"
    inner.mkdir()
    (inner / "i.dwg").write_bytes(b"i")
    pj.init(str(inner), "inner")
    try:
        os.symlink(d / "plan.dwg", d / "link.dwg")
    except (OSError, NotImplementedError):  # pragma: no cover - no symlinks on this system
        pass
    pj.init(str(d), "outer")
    assert pj.status(str(d))["added"] == ["plan.dwg", "sub/model.3dm"]


# ------------------------------------------------------------------ status / commit

def test_status_and_commit(tmp_path):
    d = make(tmp_path)
    pj.init(str(d), "Villa")
    s = pj.status(str(d))
    assert s["head"] is None and not s["clean"] and s["put_aside"] == 0
    assert s["added"] == ["plan.dwg", "sub/model.3dm"] and s["large"] == []
    c = pj.commit(str(d), "  first  ", author="Dana")
    assert set(c) == {"id", "short", "message", "branch", "date", "author", "added",
                      "changed", "deleted"}
    assert c["message"] == "first" and c["author"] == "Dana" and c["branch"] == "main"
    assert len(c["id"]) == 40 and c["short"] == c["id"][:8]
    assert c["date"][19] in "+-Z"
    assert pj.status(str(d))["clean"]
    with pytest.raises(ProjectError, match="nothing to save"):
        pj.commit(str(d), "again")
    with pytest.raises(ProjectError, match="describe"):
        pj.commit(str(d), "   ")
    (d / "plan.dwg").write_bytes(DWG + b"\x00more")
    (d / "sub" / "model.3dm").unlink()
    (d / "new.pdf").write_bytes(b"%PDF\x00")
    s = pj.status(str(d))
    assert (s["added"], s["changed"], s["deleted"]) == (["new.pdf"], ["plan.dwg"],
                                                        ["sub/model.3dm"])
    c = pj.commit(str(d), "partial", files=["sub\\model.3dm", str(d / "plan.dwg")])
    assert (c["added"], c["changed"], c["deleted"]) == ([], ["plan.dwg"], ["sub/model.3dm"])
    assert pj.status(str(d))["added"] == ["new.pdf"]
    assert c["author"]  # computer user name


def test_commit_files_errors_and_folder(proj):
    (proj / "sub" / "model.3dm").write_bytes(b"changed\x00")
    with pytest.raises(ProjectError, match="ignored"):
        pj.commit(str(proj), "m", files=["plan.bak"])
    with pytest.raises(ProjectError, match="no changes"):
        pj.commit(str(proj), "m", files=["plan.dwg"])
    with pytest.raises(ProjectError, match="can't find"):
        pj.commit(str(proj), "m", files=["nope.dwg"])
    with pytest.raises(ProjectError, match="can't find"):
        pj.commit(str(proj), "m", files=[""])
    with pytest.raises(ProjectError, match="not inside"):
        pj.commit(str(proj), "m", files=["../other.dwg"])
    with pytest.raises(ProjectError, match="not inside"):
        pj.commit(str(proj), "m", files=[str(proj.parent / "x.dwg")])
    c = pj.commit(str(proj), "folder", files=["sub"])
    assert c["changed"] == ["sub/model.3dm"]


def test_large_files_listed(proj, monkeypatch):
    monkeypatch.setattr(pj, "LARGE_FILE_BYTES", 5)
    assert pj.status(str(proj))["large"] == ["plan.dwg", "sub/model.3dm"]


def test_big_file_streaming_roundtrip(proj, monkeypatch):
    monkeypatch.setattr(pj, "_CHUNK", 1000)
    big = bytes(range(256)) * 400 + b"\x00" * 300_000  # compressible: exercises tail loop
    (proj / "big.dwg").write_bytes(big)
    pj.commit(str(proj), "big")
    (proj / "big.dwg").write_bytes(b"small")
    pj.restore(str(proj), "HEAD", files=["big.dwg"], put_aside=True)
    assert (proj / "big.dwg").read_bytes() == big


def test_stat_cache_used(proj, monkeypatch):
    old = time.time() - 100
    os.utime(proj / "plan.dwg", (old, old))
    pj.status(str(proj))
    cache = json.loads((proj / ".archgit" / "cache.json").read_text())
    assert "plan.dwg" in cache
    calls = []
    real = pj._Proj.hash_file
    monkeypatch.setattr(pj._Proj, "hash_file",
                        lambda self, rel, p: calls.append(rel) or real(self, rel, p))
    pj.status(str(proj))
    assert "plan.dwg" not in calls


def test_file_changing_while_read(proj, monkeypatch):
    monkeypatch.setattr(pj.os, "fstat", lambda fd: _Fake())
    (proj / "plan.dwg").write_bytes(b"different\x00")
    with pytest.raises(ProjectError, match="being changed"):
        pj.status(str(proj))


class _Fake:
    st_size = 10**9


def test_store_detects_change(proj):
    with pj._open(str(proj), write=True) as p:
        (proj / "plan.dwg").write_bytes(b"new content")
        with pytest.raises(ProjectError, match="being changed"):
            p.store("plan.dwg", "0" * 40)
        (proj / "gone.dwg").write_bytes(b"x")
        sha = p.hash_file("gone.dwg", proj / "gone.dwg")
        (proj / "gone.dwg").unlink()
        with pytest.raises(ProjectError, match="being changed"):
            p.store("gone.dwg", sha)


def test_unreadable_file(proj, monkeypatch):
    real_open = open

    def fake_open(p, *a, **k):
        if str(p).endswith("plan.dwg"):
            raise PermissionError("locked")
        return real_open(p, *a, **k)

    (proj / "plan.dwg").write_bytes(b"edited")
    monkeypatch.setattr("builtins.open", fake_open)
    with pytest.raises(ProjectError, match="couldn't read"):
        pj.status(str(proj))


# ------------------------------------------------------------------ log / diff

def test_log_and_diff(proj):
    (proj / "plan.dwg").write_bytes(b"v2\x00")
    c2 = pj.commit(str(proj), "second")
    (proj / "sub" / "extra.dwg").write_bytes(b"e")
    c3 = pj.commit(str(proj), "third")
    pj.tag(str(proj), "approved")
    entries = pj.log(str(proj))
    assert [e["message"] for e in entries] == ["third", "second", "first"]
    assert entries[0]["branch_heads"] == ["main"] and entries[0]["tags"] == ["approved"]
    assert entries[2]["added"] == ["plan.dwg", "sub/model.3dm"]
    assert set(entries[0]) == {"id", "short", "message", "date", "author", "branch_heads",
                               "tags", "added", "changed", "deleted"}
    assert [e["message"] for e in pj.log(str(proj), limit=1)] == ["third"]
    assert [e["message"] for e in pj.log(str(proj), file="plan.dwg")] == ["second", "first"]
    assert [e["message"] for e in pj.log(str(proj), file="sub")] == ["third", "first"]
    assert [e["message"] for e in pj.log(str(proj), ref="HEAD~1")] == ["second", "first"]
    assert [e["message"] for e in pj.log(str(proj), ref=c2["short"][:5])] == ["second", "first"]
    d = pj.diff(str(proj), "HEAD~2", "HEAD")
    assert d == {"old": entries[2]["short"], "new": c3["short"], "added": ["sub/extra.dwg"],
                 "changed": ["plan.dwg"], "deleted": []}
    (proj / "plan.dwg").unlink()
    assert pj.diff(str(proj), "approved")["deleted"] == ["plan.dwg"]
    assert pj.diff(str(proj), "HEAD")["new"] == "disk"
    (proj / "sub" / "extra.dwg").unlink()
    entries2 = pj.log(str(proj), ref="main~")
    assert entries2[0]["message"] == "second"


def test_log_diff_without_versions(tmp_path):
    d = make(tmp_path)
    pj.init(str(d), "x")
    assert pj.log(str(d)) == []
    with pytest.raises(ProjectError, match="no saved versions"):
        pj.diff(str(d), "HEAD")
    with pytest.raises(ProjectError, match="no saved versions"):
        pj.log(str(d), ref="main")


def test_resolve_errors(proj):
    with pytest.raises(ProjectError, match="can't find a version called 'zzz'"):
        pj.diff(str(proj), "zzz")
    with pytest.raises(ProjectError, match="further than the first"):
        pj.diff(str(proj), "HEAD~5")
    head = pj.status(str(proj))["head"]
    with pytest.raises(ProjectError, match="can't find"):
        pj.diff(str(proj), head[:3])
    assert pj.diff(str(proj), head.upper())["old"] == head
    with pytest.raises(ProjectError, match="can't find"):
        pj.diff(str(proj), "ffff")


def test_resolve_ambiguous_prefix(proj, monkeypatch):
    head = pj.status(str(proj))["head"]
    with pj._open(str(proj)) as p:
        commit_id = p.head()
        cls = type(p.repo.object_store)
    monkeypatch.setattr(cls, "iter_prefix", lambda self, pre: iter([commit_id, commit_id]))
    with pytest.raises(ProjectError, match="more than one version"):
        pj.diff(str(proj), head[:6])


# ------------------------------------------------------------------ restore

def test_restore_whole_and_files(proj):
    first = pj.status(str(proj))["head"]
    (proj / "plan.dwg").write_bytes(b"v2")
    (proj / "sub" / "deep").mkdir()
    (proj / "sub" / "deep" / "d.dwg").write_bytes(b"d")
    pj.commit(str(proj), "second")
    r = pj.restore(str(proj), first)
    assert r == {"restored": ["plan.dwg"], "deleted": ["sub/deep/d.dwg"], "from": first,
                 "put_aside": None}
    assert (proj / "plan.dwg").read_bytes() == DWG
    assert not (proj / "sub" / "deep").exists()
    assert (proj / "plan.bak").read_bytes() == b"backup"  # ignored file untouched
    assert pj.status(str(proj))["head"] != first  # branch not moved
    assert pj.restore(str(proj), first)["restored"] == []  # nothing to do, not logged
    pj.commit(str(proj), "back to first")
    r = pj.restore(str(proj), "HEAD~1", files=["sub"])
    assert r["restored"] == ["sub/deep/d.dwg"] and r["deleted"] == []
    with pytest.raises(ProjectError, match="isn't in version"):
        pj.restore(str(proj), first, files=["sub/deep/d.dwg"])
    with pytest.raises(ProjectError, match="ignored"):
        pj.restore(str(proj), first, files=["plan.bak"])


def test_restore_safety_and_put_aside(proj):
    first = pj.status(str(proj))["head"]
    (proj / "plan.dwg").write_bytes(b"v2")
    pj.commit(str(proj), "second")
    (proj / "plan.dwg").write_bytes(b"unsaved work\x00")
    (proj / "brand-new.dwg").write_bytes(b"never committed")
    with pytest.raises(ProjectError, match="brand-new.dwg, plan.dwg"):
        pj.restore(str(proj), first)
    r = pj.restore(str(proj), first, put_aside=True)
    assert r["put_aside"]["files"] == ["brand-new.dwg", "plan.dwg"]
    assert set(r["put_aside"]) == {"index", "message", "files"}
    assert r["restored"] == ["plan.dwg"] and r["deleted"] == []
    assert not (proj / "brand-new.dwg").exists()
    assert (proj / "plan.dwg").read_bytes() == DWG
    # undo brings the unsaved work back and drops the stash entry
    u = pj.undo_last_operation(str(proj))
    assert u["undone"]["op"] == "restore"
    assert (proj / "plan.dwg").read_bytes() == b"unsaved work\x00"
    assert (proj / "brand-new.dwg").read_bytes() == b"never committed"
    assert pj.stash_list(str(proj)) == []


def test_restore_put_aside_not_needed(proj):
    (proj / "other.dwg").write_bytes(b"o")
    first = pj.status(str(proj))["head"]
    r = pj.restore(str(proj), first, files=["plan.dwg"], put_aside=True)
    assert r["put_aside"] is None and r["restored"] == []


# ------------------------------------------------------------------ revert

def test_revert(proj):
    (proj / "plan.dwg").write_bytes(b"v2")
    (proj / "added.dwg").write_bytes(b"a")
    c2 = pj.commit(str(proj), "second")
    (proj / "sub" / "model.3dm").write_bytes(b"later")
    pj.commit(str(proj), "third")
    r = pj.revert(str(proj), c2["short"])
    assert set(r) == {"commit", "conflicts", "reverted"}
    assert r["conflicts"] == [] and r["reverted"] == c2["short"]
    assert r["commit"]["message"] == 'Undo "second"'
    assert r["commit"]["changed"] == ["plan.dwg"] and r["commit"]["deleted"] == ["added.dwg"]
    assert (proj / "plan.dwg").read_bytes() == DWG and not (proj / "added.dwg").exists()
    assert (proj / "sub" / "model.3dm").read_bytes() == b"later"
    ops = pj.operations(str(proj))
    assert ops[0]["op"] == "revert" and ops[1]["op"] == "commit"
    pj.undo_last_operation(str(proj))
    assert (proj / "plan.dwg").read_bytes() == b"v2"
    assert pj.log(str(proj))[0]["message"] == "third"


def test_revert_conflicts_and_errors(proj):
    with pytest.raises(ProjectError, match="first version"):
        pj.revert(str(proj), "HEAD")
    (proj / "plan.dwg").write_bytes(b"v2")
    (proj / "new.dwg").write_bytes(b"n")
    c2 = pj.commit(str(proj), "second")
    (proj / "plan.dwg").write_bytes(b"v3")
    pj.commit(str(proj), "third")
    r = pj.revert(str(proj), c2["id"])
    assert r["conflicts"] == ["plan.dwg"] and r["commit"]["deleted"] == ["new.dwg"]
    (proj / "plan.dwg").write_bytes(b"v4")
    c4 = pj.commit(str(proj), "fourth")
    r = pj.revert(str(proj), c2["id"])  # everything conflicts now
    assert r == {"commit": None, "conflicts": ["new.dwg", "plan.dwg"], "reverted": c2["short"]}
    (proj / "plan.dwg").write_bytes(b"dirty")
    with pytest.raises(ProjectError, match="plan.dwg"):
        pj.revert(str(proj), c4["id"])
    r = pj.revert(str(proj), c4["id"], put_aside=True)
    assert (proj / "plan.dwg").read_bytes() == b"v3"
    assert pj.stash_list(str(proj))[0]["files"] == ["plan.dwg"]
    assert r["commit"]["changed"] == ["plan.dwg"]
    with pytest.raises(ProjectError, match="can't find"):
        pj.revert(str(proj), "nothing")


# ------------------------------------------------------------------ options (branches)

def test_branches_flow(proj):
    b = pj.branches(str(proj))
    assert b["current"] == "main" and b["branches"][0]["name"] == "main"
    (proj / "plan.dwg").write_bytes(b"uncommitted")
    r = pj.create_branch(str(proj), "Option B")
    assert r == {"branch": "Option B", "from": b["branches"][0]["head"], "switched": True}
    assert (proj / "plan.dwg").read_bytes() == b"uncommitted"  # carried over
    pj.commit(str(proj), "curved roof")
    with pytest.raises(ProjectError, match="already an option"):
        pj.create_branch(str(proj), "option b")
    s = pj.switch(str(proj), "MAIN")
    assert s["branch"] == "main" and s["written"] == ["plan.dwg"] and s["put_aside"] is None
    assert (proj / "plan.dwg").read_bytes() == DWG
    assert pj.switch(str(proj), "main")["written"] == []  # already there
    names = [x["name"] for x in pj.branches(str(proj))["branches"]]
    assert names == ["main", "Option B"]
    assert pj.log(str(proj), ref="Option B")[0]["message"] == "curved roof"
    with pytest.raises(ProjectError, match="no option called 'zzz'"):
        pj.switch(str(proj), "zzz")
    (proj / "plan.dwg").write_bytes(b"dirty")
    with pytest.raises(ProjectError, match="plan.dwg"):
        pj.switch(str(proj), "Option B")
    s = pj.switch(str(proj), "Option B", put_aside=True)
    assert s["put_aside"]["files"] == ["plan.dwg"]
    assert (proj / "plan.dwg").read_bytes() == b"uncommitted"
    with pytest.raises(ProjectError, match="right now"):
        pj.delete_branch(str(proj), "Option B")
    pj.switch(str(proj), "main")
    with pytest.raises(ProjectError, match="main option"):
        pj.delete_branch(str(proj), "main")
    with pytest.raises(ProjectError, match="no option"):
        pj.delete_branch(str(proj), "nope")
    d = pj.delete_branch(str(proj), "option b")
    assert d["deleted"] == "Option B"
    pj.undo_last_operation(str(proj))
    assert "Option B" in [x["name"] for x in pj.branches(str(proj))["branches"]]


def test_create_branch_variants(proj):
    first = pj.status(str(proj))["head"]
    (proj / "plan.dwg").write_bytes(b"v2")
    (proj / "x.dwg").write_bytes(b"x")
    pj.commit(str(proj), "second")
    r = pj.create_branch(str(proj), "later", switch=False)
    assert r["switched"] is False and pj.branches(str(proj))["current"] == "main"
    (proj / "plan.dwg").write_bytes(b"dirty")
    with pytest.raises(ProjectError, match="aren.t saved in a version"):
        pj.create_branch(str(proj), "old", from_ref=first)
    (proj / "plan.dwg").write_bytes(b"v2")
    r = pj.create_branch(str(proj), "old", from_ref=first)
    assert r["from"] == first and (proj / "plan.dwg").read_bytes() == DWG
    assert not (proj / "x.dwg").exists()
    for bad in ["", "a..b", "a:b", "/x", "../x", "HEAD", "tab\tname", "a~1", "x" * 101]:
        with pytest.raises(ProjectError, match="can't be used"):
            pj.create_branch(str(proj), bad)


def test_branch_without_versions(tmp_path):
    d = make(tmp_path)
    pj.init(str(d), "x")
    b = pj.branches(str(d))
    assert b == {"current": "main", "branches": [{"name": "main", "head": None,
                                                  "message": "", "date": None}]}
    with pytest.raises(ProjectError, match="first version"):
        pj.create_branch(str(d), "b")
    with pytest.raises(ProjectError, match="no saved versions"):
        pj.tag(str(d), "t")


def test_unicode_branch_name(proj):
    pj.create_branch(str(proj), "חלופה ב' / 2%")
    assert pj.branches(str(proj))["current"] == "חלופה ב' / 2%"


# ------------------------------------------------------------------ approvals (tags)

def test_tags(proj):
    t = pj.tag(str(proj), "client approved 3 Dec", message="Signed off")
    assert set(t) == {"tag", "id", "short", "message"} and t["message"] == "Signed off"
    (proj / "plan.dwg").write_bytes(b"v2")
    pj.commit(str(proj), "second")
    t2 = pj.tag(str(proj), "permit set", ref="HEAD~1")
    assert t2["id"] == t["id"] and t2["message"] == "permit set"
    listed = pj.tags(str(proj))
    assert [x["name"] for x in listed] == ["permit set", "client approved 3 Dec"]
    assert set(listed[0]) == {"name", "id", "short", "message", "date"}
    assert pj.diff(str(proj), "client approved 3 Dec")["changed"] == ["plan.dwg"]
    with pytest.raises(ProjectError, match="already an approval"):
        pj.tag(str(proj), "Permit Set")
    with pytest.raises(ProjectError, match="can't find"):
        pj.tag(str(proj), "x", ref="nope")
    pj.undo_last_operation(str(proj))
    assert [x["name"] for x in pj.tags(str(proj))] == ["client approved 3 Dec"]


def test_lightweight_tag_from_other_tool(proj):
    with pj._open(str(proj)) as p:
        p.repo.refs[b"refs/tags/light"] = p.head()
    lt = [x for x in pj.tags(str(proj)) if x["name"] == "light"][0]
    assert lt["message"] == ""


# ------------------------------------------------------------------ put aside (stash)

def test_stash_cycle(proj):
    with pytest.raises(ProjectError, match="no unsaved changes"):
        pj.stash_save(str(proj))
    with pytest.raises(ProjectError, match="Nothing has been put aside"):
        pj.stash_pop(str(proj))
    (proj / "plan.dwg").write_bytes(b"edit\x00")
    (proj / "sub" / "model.3dm").unlink()
    (proj / "sub" / "deep").mkdir()
    (proj / "sub" / "deep" / "new.dwg").write_bytes(b"new\x00")
    s = pj.stash_save(str(proj), "half-done roof")
    assert s == {"index": 0, "message": "half-done roof",
                 "files": ["plan.dwg", "sub/deep/new.dwg", "sub/model.3dm"]}
    assert pj.status(str(proj))["clean"] and pj.status(str(proj))["put_aside"] == 1
    assert (proj / "sub" / "model.3dm").read_bytes() == RHINO
    assert not (proj / "sub" / "deep").exists()
    (proj / "plan.dwg").write_bytes(b"second edit")
    s2 = pj.stash_save(str(proj))
    assert s2["message"].startswith("Changes put aside")
    lst = pj.stash_list(str(proj))
    assert [x["index"] for x in lst] == [0, 1] and lst[1]["message"] == "half-done roof"
    assert lst[0]["branch"] == "main"
    with pytest.raises(ProjectError, match="no put-aside entry number 5"):
        pj.stash_pop(str(proj), 5)
    r = pj.stash_pop(str(proj), 1)
    assert r == {"restored": ["plan.dwg", "sub/deep/new.dwg", "sub/model.3dm"],
                 "conflicts": []}
    assert (proj / "plan.dwg").read_bytes() == b"edit\x00"
    assert (proj / "sub" / "deep" / "new.dwg").read_bytes() == b"new\x00"
    assert not (proj / "sub" / "model.3dm").exists()
    r = pj.stash_pop(str(proj))  # conflicts: plan.dwg changed since
    assert r == {"restored": [], "conflicts": ["plan.dwg"]}
    assert len(pj.stash_list(str(proj))) == 1


def test_stash_without_versions(tmp_path):
    d = make(tmp_path)
    pj.init(str(d), "x")
    with pytest.raises(ProjectError, match="first version"):
        pj.stash_save(str(d))


# ------------------------------------------------------------------ operation log + undo

def test_undo_commit_and_multi_step(proj):
    (proj / "plan.dwg").write_bytes(b"v2")
    pj.commit(str(proj), "second")
    pj.create_branch(str(proj), "opt")
    ops = pj.operations(str(proj))
    assert [o["op"] for o in ops] == ["create_branch", "commit", "commit"]
    assert set(ops[0]) == {"n", "op", "summary", "date", "undone"}
    assert len(pj.operations(str(proj), limit=1)) == 1
    u = pj.undo_last_operation(str(proj))
    assert u == {"undone": {"n": 3, "op": "create_branch", "summary": ops[0]["summary"]},
                 "files_changed": []}
    assert [x["name"] for x in pj.branches(str(proj))["branches"]] == ["main"]
    u = pj.undo_last_operation(str(proj))
    assert u["undone"]["op"] == "commit"
    s = pj.status(str(proj))
    assert s["changed"] == ["plan.dwg"]  # changes now uncommitted
    ops = pj.operations(str(proj))
    assert [(o["op"], o["undone"]) for o in ops] == [
        ("undo", False), ("undo", False), ("create_branch", True), ("commit", True),
        ("commit", False)]
    with pytest.raises(ProjectError, match="plan.dwg"):
        pj.undo_last_operation(str(proj))  # v2 is now unsaved work: never lost
    (proj / "plan.dwg").write_bytes(DWG)
    pj.undo_last_operation(str(proj))
    assert pj.status(str(proj))["head"] is None
    with pytest.raises(ProjectError, match="nothing to undo"):
        pj.undo_last_operation(str(proj))


def test_undo_refuses_when_files_changed(proj):
    (proj / "plan.dwg").write_bytes(b"v2")
    pj.commit(str(proj), "second")
    (proj / "plan.dwg").write_bytes(b"v3 unsaved")
    with pytest.raises(ProjectError, match="plan.dwg"):
        pj.undo_last_operation(str(proj))
    assert (proj / "plan.dwg").read_bytes() == b"v3 unsaved"


def test_undo_switch_and_stash_ops(proj):
    pj.create_branch(str(proj), "b", switch=False)
    (proj / "plan.dwg").write_bytes(b"work")
    pj.switch(str(proj), "b", put_aside=True)
    pj.undo_last_operation(str(proj))
    assert pj.branches(str(proj))["current"] == "main"
    assert (proj / "plan.dwg").read_bytes() == b"work"
    assert pj.stash_list(str(proj)) == []
    pj.stash_save(str(proj))
    pj.stash_pop(str(proj))
    pj.undo_last_operation(str(proj))  # undo pop: stash is back, files reset
    assert len(pj.stash_list(str(proj))) == 1 and (proj / "plan.dwg").read_bytes() == DWG
    pj.undo_last_operation(str(proj))  # undo save: edits back on disk, list empty
    assert pj.stash_list(str(proj)) == [] and (proj / "plan.dwg").read_bytes() == b"work"


# ------------------------------------------------------------------ robustness

def test_lock(proj, monkeypatch):
    monkeypatch.setattr(pj, "_LOCK_WAIT", 0.3)
    lock = proj / ".archgit" / "lock"
    lock.write_text("busy")
    (proj / "plan.dwg").write_bytes(b"v2")
    with pytest.raises(ProjectError, match="in progress"):
        pj.commit(str(proj), "x")
    old = time.time() - 3600
    os.utime(lock, (old, old))
    pj.commit(str(proj), "stale lock broken")
    assert not lock.exists()
    assert pj.status(str(proj))["clean"]  # read calls never need the lock


def test_lock_vanishes_while_waiting(proj, monkeypatch):
    lock = proj / ".archgit" / "lock"
    lock.write_text("busy")
    real_stat = Path.stat
    state = {"n": 0}

    def flaky_stat(self, *a, **k):
        if self == lock and state["n"] == 0:
            state["n"] += 1
            lock.unlink()
            raise FileNotFoundError
        return real_stat(self, *a, **k)

    monkeypatch.setattr(Path, "stat", flaky_stat)
    (proj / "plan.dwg").write_bytes(b"v2")
    pj.commit(str(proj), "ok")


def test_write_failure_rolls_back(proj, monkeypatch):
    first = pj.status(str(proj))["head"]
    (proj / "plan.dwg").write_bytes(b"v2")
    (proj / "sub" / "model.3dm").write_bytes(b"m2")
    (proj / "added.dwg").write_bytes(b"a")
    pj.commit(str(proj), "second")
    real = pj._Proj.write_file
    calls = {"n": 0}

    def failing(self, rel, sha):
        calls["n"] += 1
        if calls["n"] == 2:
            raise ProjectError(f"I couldn't write '{rel}'.")
        return real(self, rel, sha)

    monkeypatch.setattr(pj._Proj, "write_file", failing)
    with pytest.raises(ProjectError, match="couldn't write"):
        pj.restore(str(proj), first)
    assert (proj / "plan.dwg").read_bytes() == b"v2"
    assert (proj / "added.dwg").read_bytes() == b"a"
    assert pj.operations(str(proj))[0]["op"] == "commit"


def test_write_file_os_errors(proj, monkeypatch):
    with pj._open(str(proj), write=True) as p:
        sha = p.disk()["plan.dwg"]
        (proj / "blocker").write_bytes(b"file where a folder should be")
        with pytest.raises(ProjectError, match="in the way"):
            p.write_file("blocker/inner.dwg", sha)
        monkeypatch.setattr(pj.os, "replace", lambda a, b: (_ for _ in ()).throw(
            PermissionError("open in AutoCAD")))
        with pytest.raises(ProjectError, match="open in another program"):
            p.write_file("plan.dwg", sha)
        with pytest.raises(ProjectError, match="not a valid file name"):
            p.abs("../escape.dwg")
        with pytest.raises(ProjectError, match="not a valid file name"):
            p.abs("")


def test_abs_rejects_escape_via_symlink(proj):
    outside = proj.parent / "outside"
    outside.mkdir()
    try:
        os.symlink(outside, proj / "jump")
    except (OSError, NotImplementedError):  # pragma: no cover
        pytest.skip("no symlinks")
    with pj._open(str(proj)) as p:
        with pytest.raises(ProjectError, match="not inside"):
            p.abs("jump/x.dwg")


def test_delete_file_errors(proj, monkeypatch):
    with pj._open(str(proj), write=True) as p:
        p.delete_file("does/not/exist.dwg")  # already gone: fine
        monkeypatch.setattr(Path, "unlink", lambda self, *a, **k: (_ for _ in ()).throw(
            PermissionError("locked")))
        with pytest.raises(ProjectError, match="couldn't remove"):
            p.delete_file("plan.dwg")


def test_packed_objects_still_readable(proj):
    (proj / "plan.dwg").write_bytes(b"v2\x00")
    pj.commit(str(proj), "second")
    with pj._open(str(proj)) as p:
        p.repo.object_store.pack_loose_objects()
        for sub in p.objdir.iterdir():  # drop loose copies so only the pack has them
            if len(sub.name) == 2:
                for f in sub.iterdir():
                    f.unlink()
    pj.restore(str(proj), "HEAD~1")
    assert (proj / "plan.dwg").read_bytes() == DWG


def test_corrupt_support_files_tolerated(proj):
    gd = proj / ".archgit"
    (gd / "cache.json").write_text("[1, 2]")
    (gd / "stash.json").write_text("{}")
    with open(gd / "oplog.jsonl", "a", encoding="utf-8") as f:
        f.write("not json\n")
    assert pj.status(str(proj))["put_aside"] == 0
    assert len(pj.operations(str(proj))) == 1
    (gd / "oplog.jsonl").unlink()
    assert pj.operations(str(proj)) == []


def test_scan_unreadable_folder(proj, monkeypatch):
    real = os.scandir

    def fake(path):
        if str(path).endswith("sub"):
            raise PermissionError("no access")
        return real(path)

    monkeypatch.setattr(pj.os, "scandir", fake)
    with pj._open(str(proj)) as p:
        assert list(p.scan()) == ["plan.dwg"]


def test_file_vanishes_during_scan(proj, monkeypatch):
    real = pj._Proj.hash_file

    def vanish(self, rel, p):
        if rel == "plan.dwg":
            raise FileNotFoundError
        return real(self, rel, p)

    (proj / "plan.dwg").write_bytes(b"changed")
    monkeypatch.setattr(pj._Proj, "hash_file", vanish)
    with pj._open(str(proj)) as p:
        assert "plan.dwg" not in p.disk()


def test_helpers():
    assert pj._list([str(i) for i in range(12)], 10).endswith("and 2 more")
    assert pj._short(None) is None
    assert pj._dec_name(pj._enc_name("Option B: 50%").encode()) == "Option B: 50%"
    assert pj._person(pj._ident("<Dana>")) == "Dana"


def test_user_fallback(monkeypatch):
    def boom():
        raise OSError("no user")

    monkeypatch.setattr(pj.getpass, "getuser", boom)
    monkeypatch.setattr(pj, "_full_name", lambda: pj._user())  # and no full name either
    assert pj._user() == "architect"
    assert pj._ident("") == b"architect <architect@archapps.local>"
