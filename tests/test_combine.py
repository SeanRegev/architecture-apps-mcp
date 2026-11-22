"""Tests for combining design options (combine.py, Phase 5), on real temporary projects.

Most tests replace drawing_merge.merge3 with a small stand-in that merges JSON "drawings"
({object id: value}) by the same three-way rules, so combine's own rules are tested on their own.
The tests at the end use real DXF and Rhino files with the real merge3 (skipped while it is a
stub)."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from arch_apps_mcp import apps_sync, combine, drawing_compare, drawing_merge, server, storage_pack
from arch_apps_mcp import project as pj
from arch_apps_mcp import storage_thin, timeline, util
from arch_apps_mcp.project import ProjectError
from arch_apps_mcp.util import BridgeError

DXF = "model/בניין.dxf"
OPT = "חזית"


# ------------------------------------------------------------------ the stand-in merge3

def fake_merge3(kind, base, ours, theirs, choices=None):
    """Object-by-object merge of JSON drawings, by merge3's rules (ids are dict keys)."""
    empty = {"added": 0, "removed": 0, "changed": 0, "moved": 0}
    out = {"status": "file_only", "data": None, "conflicts": [], "applied": dict(empty),
           "layers": {"added": [], "removed": [], "changed": []}, "renumbered": [],
           "note": drawing_merge.NOTE_NOT_THREE}
    if None in (base, ours, theirs):
        return out
    b, o, t = (json.loads(x) for x in (base, ours, theirs))
    if "unsupported" in o or "unsupported" in t:
        return {**out, "note": drawing_merge.NOTE_UNSUPPORTED}
    res, conflicts, applied = dict(o), [], dict(empty)
    choices = choices or {}

    def word(side):
        return "removed" if side is None else "changed"

    def bring(k):
        if k in t:
            res[k] = t[k]
            applied["added" if k not in b else "changed"] += 1
        else:
            res.pop(k, None)
            applied["removed"] += 1

    for k in sorted(set(b) | set(o) | set(t)):
        bo, oo, to = b.get(k), o.get(k), t.get(k)
        if oo == to or to == bo:
            continue
        if oo == bo:
            bring(k)
            continue
        cid = f"obj:{k}"
        chosen = choices.get(cid)
        conflicts.append({"id": cid, "what": "object", "type": "line", "layer": "A-WALL",
                          "name": k, "ours": word(oo), "theirs": word(to),
                          "description": f"Line on A-WALL: {word(oo)} in this option, "
                                         f"{word(to)} in the other.",
                          "chosen": chosen})
        if chosen == "theirs":
            bring(k)
    out.update(conflicts=conflicts, applied=applied, note=None)
    if any(c["chosen"] is None for c in conflicts):
        return {**out, "status": "conflicts"}
    return {**out, "status": "merged", "data": json.dumps(res, sort_keys=True).encode()}


@pytest.fixture(autouse=True)
def fake_merge(request, monkeypatch):
    if not request.node.name.startswith("test_real_"):
        monkeypatch.setattr(drawing_merge, "merge3", fake_merge3)


# ------------------------------------------------------------------ helpers

def put(root: Path, rel: str, data) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))


def drawing(**objs) -> bytes:
    return json.dumps(objs, sort_keys=True).encode()


def read(root: Path, rel: str) -> bytes:
    return (root / rel).read_bytes()


def refs(root: Path) -> dict:
    with pj._open(str(root)) as p:
        return {k: v for k, v in p.repo.refs.as_dict().items()
                if k.startswith((b"refs/heads/", b"refs/tags/"))} | {
            b"HEAD": p.branch_ref()}


def files_now(root: Path) -> dict:
    return {str(f.relative_to(root)).replace("\\", "/"): f.read_bytes()
            for f in root.rglob("*") if f.is_file() and ".archgit" not in f.parts}


@pytest.fixture
def proj(tmp_path) -> Path:
    """main: first version; option "חזית" (facade) and main both changed things since."""
    root = tmp_path / "פרויקט דירה"
    root.mkdir()
    put(root, "plan.dwg", b"dwg v0")
    put(root, "spec.pdf", b"pdf v0")
    put(root, "notes.txt", "n0")
    put(root, "old.txt", "old")
    put(root, DXF, drawing(a=1, b=1, c=1))
    pj.init(str(root), "דירה")
    pj.commit(str(root), "גרסה ראשונה")
    pj.create_branch(str(root), OPT)
    put(root, "facade.txt", "new facade")
    put(root, DXF, drawing(a=2, b=1, c=1))
    put(root, "plan.dwg", b"dwg facade")
    put(root, "spec.pdf", b"pdf facade")
    (root / "old.txt").unlink()
    pj.commit(str(root), "חזית חדשה")
    pj.switch(str(root), "main")
    put(root, DXF, drawing(a=1, b=3, c=1))
    put(root, "plan.dwg", b"dwg main")
    put(root, "spec.pdf", b"pdf main")
    pj.commit(str(root), "stair")
    return root


ALL_CHOICES = {"plan.dwg": "ours", "spec.pdf": "theirs"}


# ------------------------------------------------------------------ plan: option mode

def test_plan_option(proj):
    plan = combine.plan(str(proj), OPT)
    assert plan["mode"] == "option" and plan["into"] == "main"
    assert plan["from"]["name"] == OPT and plan["from"]["message"] == "חזית חדשה"
    head = pj.log(str(proj), 1)[0]
    first = pj.log(str(proj), 5)[-1]
    assert plan["base"] == first["short"]
    assert plan["already_included"] is False
    assert plan["take"] == ["facade.txt", "old.txt"]
    assert plan["merged"] == [{"file": DXF, "applied": {"added": 0, "removed": 0, "changed": 1,
                                                        "moved": 0},
                               "layers": {"added": [], "removed": [], "changed": []}}]
    keys = [c["key"] for c in plan["conflicts"]]
    assert keys == ["plan.dwg", "spec.pdf"]
    c = plan["conflicts"][0]
    assert c["level"] == "file" and c["options"] == ["ours", "theirs", "both"] and c["note"] is None
    assert c["description"] == "plan.dwg: changed in this option, changed in the other option."
    assert plan["summary"][0] == ("Combining option 'חזית' into 'main': 2 files come in, "
                                  "1 drawing combined object by object, 2 things to decide.")
    assert plan["summary"][1:] == [x["description"] for x in plan["conflicts"]]
    assert len(plan["token"]) == 12 and int(plan["token"], 16) >= 0
    stored = json.loads((proj / ".archgit" / combine.PLAN_FILE).read_text(encoding="utf-8"))
    assert stored["token"] == plan["token"] and stored["ours"].startswith(head["short"])
    # nothing else changed
    assert pj.status(str(proj))["clean"] and pj.log(str(proj), 1)[0]["id"] == head["id"]


def test_plan_token_is_stable_and_new_plan_replaces_old(proj):
    a = combine.plan(str(proj), OPT)
    b = combine.plan(str(proj), OPT)
    assert a["token"] == b["token"]
    c = combine.plan(str(proj), pj.log(str(proj), 1, ref=OPT)[0]["short"], mode="version")
    assert c["token"] != a["token"]
    with pytest.raises(ProjectError, match="make a new plan"):
        combine.apply(str(proj), a["token"], ALL_CHOICES)


def test_plan_errors(proj, tmp_path):
    with pytest.raises(ProjectError, match="not a tracked project"):
        combine.plan(str(tmp_path), OPT)
    with pytest.raises(ProjectError, match="I can't find"):
        combine.plan(str(proj), "nosuch")
    with pytest.raises(ProjectError, match="the option you're on already"):
        combine.plan(str(proj), "MAIN")
    with pytest.raises(ProjectError, match="the option you're on already"):
        combine.plan(str(proj), "HEAD")
    with pytest.raises(ProjectError, match="Unknown way"):
        combine.plan(str(proj), OPT, mode="rebase")
    with pytest.raises(ProjectError, match="Say which"):
        combine.plan(str(proj), "  ")
    first = pj.log(str(proj), 5)[-1]["short"]
    with pytest.raises(ProjectError, match="That is the first version, so there is no change"):
        combine.plan(str(proj), first, mode="version")
    empty = tmp_path / "empty"
    empty.mkdir()
    pj.init(str(empty), "e")
    with pytest.raises(ProjectError, match="no saved versions"):
        combine.plan(str(empty), "x")


def test_already_included(proj):
    pj.create_branch(str(proj), "B", switch=False)  # B = main's last version
    put(proj, "notes.txt", "n1")
    pj.commit(str(proj), "more")
    plan = combine.plan(str(proj), "B")
    assert plan["already_included"] is True
    assert plan["take"] == plan["merged"] == plan["conflicts"] == []
    assert "nothing to combine" in plan["summary"][0] and len(plan["summary"]) == 1
    with pytest.raises(ProjectError, match="nothing to combine"):
        combine.apply(str(proj), plan["token"])
    # an approval at the current version: also already included
    pj.tag(str(proj), "אושר")
    assert combine.plan(str(proj), "אושר")["already_included"] is True


def test_ours_is_part_of_theirs_everything_comes_in(proj):
    pj.create_branch(str(proj), "B", from_ref=pj.log(str(proj), 5)[-1]["short"])  # on B now
    plan = combine.plan(str(proj), "main")
    assert plan["base"] == pj.log(str(proj), 1)[0]["short"]
    assert plan["take"] == [DXF, "plan.dwg", "spec.pdf"] and not plan["conflicts"]
    assert plan["merged"] == []
    done = combine.apply(str(proj), plan["token"])
    assert read(proj, "plan.dwg") == b"dwg main"
    with pj._open(str(proj)) as p:
        c = p.obj(p.head())
        assert len(c.parents) == 2
        assert p.commit_files(p.head()) == p.commit_files(p.resolve("main"))
    assert done["commit"]["message"] == 'Combined option "main" into "B"'
    assert done["commit"]["branch"] == "B"


# ------------------------------------------------------------------ apply: option mode

def test_apply_option_full(proj):
    plan = combine.plan(str(proj), OPT)
    before_main = pj.log(str(proj), 1)[0]["id"]
    opt_tip = pj.log(str(proj), 1, ref=OPT)[0]["id"]
    done = combine.apply(str(proj), plan["token"], {"plan.dwg": "both", "spec.pdf": "Theirs "})
    assert read(proj, "facade.txt") == b"new facade"
    assert not (proj / "old.txt").exists()
    assert read(proj, "plan.dwg") == b"dwg main"
    assert read(proj, "plan (חזית).dwg") == b"dwg facade"
    assert read(proj, "spec.pdf") == b"pdf facade"
    assert json.loads(read(proj, DXF)) == {"a": 2, "b": 3, "c": 1}
    assert done["written"] == sorted([DXF, "facade.txt", "spec.pdf"])
    assert done["deleted"] == ["old.txt"]
    assert done["copies"] == ["plan (חזית).dwg"]
    assert done["merged"][0]["file"] == DXF and done["merged"][0]["renumbered"] == []
    assert done["put_aside"] is None
    cm = done["commit"]
    assert cm["message"] == 'Combined option "חזית" into "main"' and cm["branch"] == "main"
    assert cm["added"] == ["facade.txt", "plan (חזית).dwg"]
    assert cm["changed"] == sorted([DXF, "spec.pdf"]) and cm["deleted"] == ["old.txt"]
    with pj._open(str(proj)) as p:
        c = p.obj(p.head())
        assert [x.decode() for x in c.parents] == [before_main, opt_tip]
        files = p.commit_files(p.head())
        for sha in files.values():  # every content of the new version is in the repo
            assert p.has(sha)
        assert files == p.disk()
    assert pj.status(str(proj))["clean"]
    assert not (proj / ".archgit" / combine.PLAN_FILE).exists()
    ops = pj.operations(str(proj), 1)
    assert ops[0]["op"] == "combine" and "Combined option" in ops[0]["summary"]
    # now the option is part of main
    assert combine.plan(str(proj), OPT)["already_included"] is True


def test_apply_custom_message_and_ours(proj):
    plan = combine.plan(str(proj), OPT)
    done = combine.apply(str(proj), plan["token"], {"plan.dwg": "ours", "spec.pdf": "ours"},
                         message="  שילוב החזית  ")
    assert done["commit"]["message"] == "שילוב החזית"
    assert read(proj, "plan.dwg") == b"dwg main" and read(proj, "spec.pdf") == b"pdf main"
    assert done["copies"] == []


def test_both_copy_name_never_overwrites(proj):
    put(proj, "plan (חזית).dwg", b"already here")
    put(proj, "plan (חזית) 2.DWG", b"also here")
    pj.commit(str(proj), "copies exist")
    plan = combine.plan(str(proj), OPT)
    done = combine.apply(str(proj), plan["token"], {"plan.dwg": "both", "spec.pdf": "both"})
    assert done["copies"] == ["plan (חזית) 3.dwg", "spec (חזית).pdf"]
    assert read(proj, "plan (חזית).dwg") == b"already here"
    assert read(proj, "plan (חזית) 3.dwg") == b"dwg facade"


def test_copy_name_cleans_option_name_and_no_extension(proj):
    pj.create_branch(str(proj), "a/b", from_ref=pj.log(str(proj), 5)[-1]["short"])
    put(proj, "README", "theirs")
    pj.commit(str(proj), "readme b")
    pj.switch(str(proj), "main")
    put(proj, "README", "ours")
    pj.commit(str(proj), "readme main")
    plan = combine.plan(str(proj), "a/b")
    assert [c["key"] for c in plan["conflicts"]] == ["README"]
    done = combine.apply(str(proj), plan["token"], {"README": "both"})
    assert done["copies"] == ["README (a-b)"]


def test_conflict_where_one_side_removed_has_no_both(proj):
    pj.create_branch(str(proj), "B", from_ref=pj.log(str(proj), 5)[-1]["short"])
    (proj / "notes.txt").unlink()
    pj.commit(str(proj), "notes gone")
    pj.switch(str(proj), "main")
    put(proj, "notes.txt", "n main")
    pj.commit(str(proj), "notes main")
    plan = combine.plan(str(proj), "B")
    c = next(x for x in plan["conflicts"] if x["key"] == "notes.txt")
    assert c["options"] == ["ours", "theirs"]
    assert c["description"] == "notes.txt: changed in this option, removed in the other option."
    with pytest.raises(ProjectError, match="decide"):
        combine.apply(str(proj), plan["token"], {**{x["key"]: "ours" for x in plan["conflicts"]},
                                                 "notes.txt": "both"})
    done = combine.apply(str(proj), plan["token"], {x["key"]: "theirs" for x in plan["conflicts"]})
    assert not (proj / "notes.txt").exists() and "notes.txt" in done["deleted"]


def test_both_added_differently_is_a_file_conflict(proj):
    pj.create_branch(str(proj), "B", from_ref=pj.log(str(proj), 5)[-1]["short"])
    put(proj, "new.dxf", drawing(x=1))
    pj.commit(str(proj), "new b")
    pj.switch(str(proj), "main")
    put(proj, "new.dxf", drawing(x=2))
    pj.commit(str(proj), "new main")
    plan = combine.plan(str(proj), "B")
    c = next(x for x in plan["conflicts"] if x["key"] == "new.dxf")
    assert c["level"] == "file" and c["note"] == drawing_merge.NOTE_NOT_THREE
    assert c["description"] == "new.dxf: added in this option, added in the other option."


# ------------------------------------------------------------------ object conflicts

@pytest.fixture
def objconf(proj):
    """Both sides changed object "a" of the drawing differently."""
    pj.switch(str(proj), OPT)
    put(proj, DXF, drawing(a=5, b=1, c=1, d=9))
    pj.commit(str(proj), "facade a again")
    pj.switch(str(proj), "main")
    put(proj, DXF, drawing(a=7, b=3))
    pj.commit(str(proj), "main a")
    return proj


def test_object_conflicts(objconf):
    plan = combine.plan(str(objconf), OPT)
    oc = [c for c in plan["conflicts"] if c["level"] == "object"]
    assert [c["key"] for c in oc] == [f"{DXF}#obj:a"]
    c = oc[0]
    assert c["file"] == DXF and c["options"] == ["ours", "theirs"] and c["note"] is None
    assert (c["what"], c["type"], c["layer"], c["name"], c["ours"], c["theirs"]) == (
        "object", "line", "A-WALL", "a", "changed", "changed")
    assert c["description"] == f"{DXF}: Line on A-WALL: changed in this option, changed in the other."
    assert plan["merged"] == []
    assert "1 drawing combined object by object, 3 things to decide." in plan["summary"][0]
    with pytest.raises(ProjectError) as e:
        combine.apply(str(objconf), plan["token"], ALL_CHOICES)
    assert "Please decide these first" in str(e.value) and "Line on A-WALL" in str(e.value)
    assert "ours / theirs" in str(e.value)
    done = combine.apply(str(objconf), plan["token"], {**ALL_CHOICES, f"{DXF}#obj:a": "theirs"})
    assert json.loads(read(objconf, DXF)) == {"a": 5, "b": 3, "d": 9}
    assert done["merged"][0]["applied"]["changed"] == 1
    assert done["merged"][0]["applied"]["added"] == 1


def test_object_choice_ours(objconf):
    plan = combine.plan(str(objconf), OPT)
    combine.apply(str(objconf), plan["token"], {**ALL_CHOICES, f"{DXF}#obj:a": "ours"})
    assert json.loads(read(objconf, DXF)) == {"a": 7, "b": 3, "d": 9}


def test_choice_errors(proj):
    plan = combine.plan(str(proj), OPT)
    with pytest.raises(ProjectError, match="Please decide these first: plan.dwg"):
        combine.apply(str(proj), plan["token"])
    with pytest.raises(ProjectError, match="Please decide these first: spec.pdf"):
        combine.apply(str(proj), plan["token"], {"plan.dwg": "ours", "spec.pdf": "maybe"})
    with pytest.raises(ProjectError, match="aren't things to decide"):
        combine.apply(str(proj), plan["token"], {**ALL_CHOICES, "plan.dwgg": "ours"})
    assert pj.status(str(proj))["clean"]


def test_many_conflicts_summary_is_cut(proj):
    pj.create_branch(str(proj), "B", from_ref=pj.log(str(proj), 5)[-1]["short"])
    for i in range(9):
        put(proj, f"f{i}.pdf", f"b{i}")
    pj.commit(str(proj), "b pdfs")
    pj.switch(str(proj), "main")
    for i in range(9):
        put(proj, f"f{i}.pdf", f"m{i}")
    pj.commit(str(proj), "main pdfs")
    plan = combine.plan(str(proj), "B")
    n = len(plan["conflicts"])
    assert n == 9  # f0..f8 (B started at the first version: nothing else both changed)
    assert len(plan["summary"]) == 8
    assert plan["summary"][-1] == f"and {n - 6} more to decide."
    with pytest.raises(ProjectError, match=r"\(ours / theirs / both\) and 1 more\.$"):
        combine.apply(str(proj), plan["token"])


def test_summary_singular_and_exactly_seven(proj):
    pj.create_branch(str(proj), "B", from_ref=pj.log(str(proj), 5)[-1]["short"])
    for i in range(7):
        put(proj, f"f{i}.pdf", f"b{i}")
    pj.commit(str(proj), "b pdfs")
    pj.switch(str(proj), "main")
    for i in range(7):
        put(proj, f"f{i}.pdf", f"m{i}")
    pj.commit(str(proj), "main pdfs")
    plan = combine.plan(str(proj), "B")
    assert len(plan["conflicts"]) == 7 and len(plan["summary"]) == 8
    assert "0 files come in" in plan["summary"][0]


# ------------------------------------------------------------------ drawings as whole files

def test_unsupported_drawing_is_a_file_conflict_with_note(proj):
    pj.switch(str(proj), OPT)
    put(proj, DXF, drawing(a=2, unsupported=1))
    pj.commit(str(proj), "block")
    pj.switch(str(proj), "main")
    plan = combine.plan(str(proj), OPT)
    c = next(x for x in plan["conflicts"] if x["key"] == DXF)
    assert c["level"] == "file" and c["note"] == drawing_merge.NOTE_UNSUPPORTED
    assert plan["merged"] == []
    combine.apply(str(proj), plan["token"], {**ALL_CHOICES, DXF: "theirs"})
    assert json.loads(read(proj, DXF)) == {"a": 2, "unsupported": 1}


def test_merge3_failing_or_too_big(proj, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("crash")
    monkeypatch.setattr(drawing_merge, "merge3", boom)
    c = next(x for x in combine.plan(str(proj), OPT)["conflicts"] if x["key"] == DXF)
    assert c["level"] == "file" and "whole file" in c["note"]
    monkeypatch.setattr(drawing_merge, "merge3", fake_merge3)
    monkeypatch.setattr(drawing_compare, "MAX_BYTES", 5)
    c = next(x for x in combine.plan(str(proj), OPT)["conflicts"] if x["key"] == DXF)
    assert c["note"] == drawing_compare.NOTE_TOO_BIG


def test_merge_that_no_longer_works_is_refused(proj, monkeypatch):
    plan = combine.plan(str(proj), OPT)
    monkeypatch.setattr(drawing_merge, "merge3",
                        lambda *a, **k: {"status": "file_only", "note": "x"})
    with pytest.raises(ProjectError, match="couldn't be combined as planned"):
        combine.apply(str(proj), plan["token"], ALL_CHOICES)
    assert pj.status(str(proj))["clean"] and read(proj, "plan.dwg") == b"dwg main"


def test_thinned_base_falls_back_to_none(proj, monkeypatch):
    orig = combine._read
    base_sha = pj.files_at(str(proj), pj.log(str(proj), 5)[-1]["short"])["files"][DXF]

    def read_(p, sha, limit=None):
        if sha == base_sha:
            raise ProjectError(pj.CONTENT_THINNED)
        return orig(p, sha, limit)
    monkeypatch.setattr(combine, "_read", read_)
    c = next(x for x in combine.plan(str(proj), OPT)["conflicts"] if x["key"] == DXF)
    assert c["note"] == drawing_merge.NOTE_NOT_THREE


def test_thinned_theirs_refused_before_touching(proj, monkeypatch):
    plan = combine.plan(str(proj), OPT)
    sha = pj.files_at(str(proj), OPT)["files"]["facade.txt"]
    orig = pj._Proj.has
    monkeypatch.setattr(pj._Proj, "has", lambda self, s: s != sha and orig(self, s))
    with pytest.raises(ProjectError, match="thinned"):
        combine.apply(str(proj), plan["token"], ALL_CHOICES)
    assert pj.operations(str(proj), 1)[0]["op"] != "combine"
    assert pj.status(str(proj))["clean"]


# ------------------------------------------------------------------ stale plans, tokens

def test_token_and_stale_plan(proj):
    with pytest.raises(ProjectError, match="no plan"):
        combine.apply(str(proj), "abc")
    plan = combine.plan(str(proj), OPT)
    with pytest.raises(ProjectError, match="make a new plan"):
        combine.apply(str(proj), "0" * 12, ALL_CHOICES)
    put(proj, "notes.txt", "n2")
    pj.commit(str(proj), "moved on")
    with pytest.raises(ProjectError, match="Something changed since the plan"):
        combine.apply(str(proj), plan["token"], ALL_CHOICES)


def test_stale_when_their_option_moves_or_option_switched(proj):
    plan = combine.plan(str(proj), OPT)
    pj.switch(str(proj), OPT)
    put(proj, "notes.txt", "n opt")
    pj.commit(str(proj), "facade more")
    with pytest.raises(ProjectError, match="Something changed"):
        combine.apply(str(proj), plan["token"], ALL_CHOICES)  # on another option now
    pj.switch(str(proj), "main")
    with pytest.raises(ProjectError, match="Something changed"):
        combine.apply(str(proj), plan["token"], ALL_CHOICES)  # their option moved


def test_plan_from_version_id_doesnt_watch_option(proj):
    tip = pj.log(str(proj), 1, ref=OPT)[0]["short"]
    plan = combine.plan(str(proj), tip)
    assert plan["from"]["name"] is None
    assert plan["summary"][0].startswith(f"Combining version {tip} into 'main'")
    pj.switch(str(proj), OPT)
    put(proj, "notes.txt", "n opt")
    pj.commit(str(proj), "facade more")
    pj.switch(str(proj), "main")
    done = combine.apply(str(proj), plan["token"], ALL_CHOICES)
    assert done["commit"]["message"] == f'Combined version {tip} into "main"'
    with pj._open(str(proj)) as p:
        assert len(p.obj(p.head()).parents) == 2


# ------------------------------------------------------------------ unsaved work

def test_unsaved_changes_refused_then_put_aside(proj):
    plan = combine.plan(str(proj), OPT)
    put(proj, DXF, drawing(a=1, b=3, c=1, z=0))   # unsaved, and the combine writes this file
    put(proj, "notes.txt", "unsaved notes")       # unsaved, untouched by the combine
    with pytest.raises(ProjectError, match="aren't saved in a version yet") as e:
        combine.apply(str(proj), plan["token"], ALL_CHOICES)
    assert DXF in str(e.value) and "notes.txt" not in str(e.value)
    assert json.loads(read(proj, DXF))["z"] == 0
    done = combine.apply(str(proj), plan["token"], ALL_CHOICES, put_aside=True)
    assert done["put_aside"]["files"] == [DXF]
    assert json.loads(read(proj, DXF)) == {"a": 2, "b": 3, "c": 1}
    assert read(proj, "notes.txt") == b"unsaved notes"            # still there, still unsaved
    assert pj.status(str(proj))["changed"] == ["notes.txt"]
    assert pj.stash_list(str(proj))[0]["files"] == [DXF]


def test_ignored_files_untouched(proj):
    put(proj, ".archignore", "*.log\n")
    pj.commit(str(proj), "ignore logs")
    put(proj, "render.log", "local log")
    put(proj, "plan.bak", "backup")
    plan = combine.plan(str(proj), OPT)
    combine.apply(str(proj), plan["token"], ALL_CHOICES)
    assert read(proj, "render.log") == b"local log" and read(proj, "plan.bak") == b"backup"
    assert "render.log" not in pj.files_at(str(proj), "HEAD")["files"]


def test_ignored_file_in_their_version_never_comes_in(proj):
    with pj._open(str(proj), write=True) as p:  # a version made elsewhere holding a backup file
        tip = p.resolve(OPT)
        files = p.commit_files(tip)
        blob = __import__("dulwich.objects", fromlist=["Blob"]).Blob.from_string(b"bak")
        p.repo.object_store.add_object(blob)
        files["x.bak"] = blob.id.decode()
        c = p.make_commit(p.build_tree(files), [tip], "with backup")
        p.repo.refs[b"refs/heads/" + pj._enc_name(OPT).encode()] = c.id
    plan = combine.plan(str(proj), OPT)
    assert "x.bak" not in plan["take"]
    combine.apply(str(proj), plan["token"], ALL_CHOICES)
    assert not (proj / "x.bak").exists()


# ------------------------------------------------------------------ undo

def test_undo_restores_files_and_refs_exactly(proj):
    put(proj, "notes.txt", "unsaved notes")
    put(proj, DXF, drawing(a=1, b=3, c=1, z=0))
    plan = combine.plan(str(proj), OPT)
    before_files, before_refs = files_now(proj), refs(proj)
    stash_before = pj.stash_list(str(proj))
    combine.apply(str(proj), plan["token"], {"plan.dwg": "both", "spec.pdf": "theirs"},
                  put_aside=True)
    assert files_now(proj) != before_files and refs(proj) != before_refs
    out = pj.undo_last_operation(str(proj))
    assert out["undone"]["op"] == "combine"
    assert files_now(proj) == before_files
    assert refs(proj) == before_refs
    assert pj.stash_list(str(proj)) == stash_before


# ------------------------------------------------------------------ mode "version"

@pytest.fixture
def two_changes(proj):
    """Option חזית gets two more versions: the stair, then the roof."""
    pj.switch(str(proj), OPT)
    put(proj, "stair.txt", "stair v1")
    pj.commit(str(proj), "מדרגות")
    put(proj, "roof.txt", "roof v1")
    pj.commit(str(proj), "roof")
    pj.switch(str(proj), "main")
    return proj


def test_version_mode_takes_only_that_change(two_changes):
    proj = two_changes
    stair = pj.log(str(proj), 2, ref=OPT)[1]
    plan = combine.plan(str(proj), f"{OPT}~1", mode="version")
    assert plan["from"] == {"name": OPT, "version": stair["short"], "message": "מדרגות"}
    assert plan["take"] == ["stair.txt"] and plan["conflicts"] == [] and plan["merged"] == []
    assert plan["summary"][0] == (f"Taking version {stair['short']} (\"מדרגות\") from option "
                                  "'חזית' into 'main': 1 file comes in, 0 drawings combined object "
                                  "by object, 0 things to decide.")
    head = pj.log(str(proj), 1)[0]["id"]
    done = combine.apply(str(proj), plan["token"])
    assert done["commit"]["message"] == 'Took "מדרגות" from option "חזית"'
    assert done["commit"]["added"] == ["stair.txt"] and done["written"] == ["stair.txt"]
    assert not (proj / "roof.txt").exists() and not (proj / "facade.txt").exists()
    with pj._open(str(proj)) as p:
        assert [x.decode() for x in p.obj(p.head()).parents] == [head]


def test_version_mode_by_id_finds_its_option(two_changes):
    proj = two_changes
    stair = pj.log(str(proj), 2, ref=OPT)[1]["short"]
    plan = combine.plan(str(proj), stair, mode="version")
    assert plan["from"]["name"] == OPT


def test_version_mode_without_option(two_changes):
    proj = two_changes
    stair = pj.log(str(proj), 2, ref=OPT)[1]["short"]
    pj.delete_branch(str(proj), OPT)
    plan = combine.plan(str(proj), stair, mode="version")
    assert plan["from"]["name"] is None
    assert " from option" not in plan["summary"][0]
    done = combine.apply(str(proj), plan["token"])
    assert done["commit"]["message"] == f'Took "מדרגות" from version {stair}'


def test_version_mode_already_included(two_changes):
    proj = two_changes
    first_stair = pj.log(str(proj), 1)[0]["short"]
    plan = combine.plan(str(proj), "HEAD", mode="version")
    assert plan["already_included"] is True and "nothing to take" in plan["summary"][0]
    plan = combine.plan(str(proj), "main", mode="version")
    assert plan["already_included"] is True
    # same change already made here by hand: nothing to take either
    put(proj, "stair.txt", "stair v1")
    pj.commit(str(proj), "stair by hand")
    plan = combine.plan(str(proj), f"{OPT}~1", mode="version")
    assert plan["already_included"] is True
    with pytest.raises(ProjectError, match="nothing to combine"):
        combine.apply(str(proj), plan["token"])
    assert first_stair


def test_version_mode_conflict_all_ours_saves_nothing(two_changes):
    proj = two_changes
    put(proj, "stair.txt", "stair main")
    pj.commit(str(proj), "main stair")
    plan = combine.plan(str(proj), f"{OPT}~1", mode="version")
    assert [c["key"] for c in plan["conflicts"]] == ["stair.txt"]
    assert plan["conflicts"][0]["description"] == ("stair.txt: added in this option, added in "
                                                   "that version.")
    with pytest.raises(ProjectError, match="nothing would change"):
        combine.apply(str(proj), plan["token"], {"stair.txt": "ours"})
    done = combine.apply(str(proj), plan["token"], {"stair.txt": "both"})
    assert done["copies"] == ["stair (חזית).txt"]


# ------------------------------------------------------------------ no common version

def test_no_common_version(proj):
    with pj._open(str(proj), write=True) as p:  # an option with a history of its own
        files = p.commit_files(p.head())
        c = p.make_commit(p.build_tree({"plan.dwg": files["plan.dwg"]}), [], "orphan")
        p.repo.refs[b"refs/heads/orphan"] = c.id
    plan = combine.plan(str(proj), "orphan")
    assert plan["base"] is None and plan["take"] == [] and plan["conflicts"] == []
    done = combine.apply(str(proj), plan["token"])  # nothing changes, but it is recorded
    assert done["commit"]["added"] == done["commit"]["changed"] == done["commit"]["deleted"] == []


# ------------------------------------------------------------------ two-parent versions elsewhere

def test_history_tools_with_combined_version(proj):
    plan = combine.plan(str(proj), OPT)
    done = combine.apply(str(proj), plan["token"], ALL_CHOICES)
    short = done["commit"]["short"]
    log = pj.log(str(proj), 10)
    assert log[0]["short"] == short and log[0]["message"] == 'Combined option "חזית" into "main"'
    assert log[0]["added"] == ["facade.txt"] and log[0]["deleted"] == ["old.txt"]
    assert {e["message"] for e in log} >= {"stair", "חזית חדשה", "גרסה ראשונה"}
    assert len(log) == 4  # each version once
    assert pj.log(str(proj), 10, file="facade.txt")[0]["short"] == short
    br = pj.branches(str(proj))
    assert {b["name"]: b["head"] for b in br["branches"]}["main"] == short
    t = timeline.timeline(str(proj))
    top = next(v for v in t["versions"] if v["short"] == short)
    assert len(top["parents"]) == 2
    assert len(t["versions"]) == 4
    # compact and thin keep working
    storage_pack.compact(str(proj))
    assert read(proj, "facade.txt") == b"new facade"
    thin = storage_thin.plan_thin(str(proj))
    storage_thin.apply_thin(str(proj), thin["token"])
    assert pj.status(str(proj))["clean"]
    with pj._open(str(proj)) as p:
        for sha in p.commit_files(p.head()).values():
            assert b"".join(p._blob_chunks(sha))
    pj.restore(str(proj), f"{short}~1")  # first parent = main before
    assert read(proj, "spec.pdf") == b"pdf main"


# ------------------------------------------------------------------ the server tool

@pytest.fixture
def tool_env(tmp_path, monkeypatch):
    monkeypatch.setattr(util, "HOME", tmp_path / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_READ_ONLY", raising=False)
    reloads = []
    monkeypatch.setattr(apps_sync, "unsaved_documents", lambda root, files=None: [])
    monkeypatch.setattr(apps_sync, "reload_documents",
                        lambda root, files: reloads.append(files) or {"reloaded": []})
    return reloads


def test_server_tool_end_to_end(proj, tool_env):
    with pytest.raises(BridgeError, match="Say which option"):
        server.project_combine(str(proj))
    with pytest.raises(BridgeError, match="Unknown action"):
        server.project_combine(str(proj), action="go")
    with pytest.raises(BridgeError, match="plan's id"):
        server.project_combine(str(proj), action="apply")
    plan = server.project_combine(str(proj), source=OPT)
    assert plan["conflicts"]
    with pytest.raises(BridgeError, match="Please decide"):
        server.project_combine(str(proj), action="apply", plan_id=plan["token"])
    out = server.project_combine(str(proj), action="apply", plan_id=plan["token"],
                                 choices={"plan.dwg": "both", "spec.pdf": "theirs"})
    assert out["copies"] == ["plan (חזית).dwg"] and out["apps"] == {"reloaded": []}
    assert set(tool_env[0]) >= {"facade.txt", "old.txt", "spec.pdf", DXF, "plan (חזית).dwg"}
    log = (util.HOME / "logs" / "activity.log").read_text(encoding="utf-8")
    assert "combine" in log
    undone = server.project_versions(str(proj), action="undo_last")
    assert undone["undone"]["op"] == "combine"
    assert read(proj, "spec.pdf") == b"pdf main" and not (proj / "plan (חזית).dwg").exists()
    assert server.project_combine(str(proj), source="HEAD", mode="version")["mode"] == "version"


def test_server_tool_refuses_open_unsaved_documents(proj, tool_env, monkeypatch):
    plan = server.project_combine(str(proj), source=OPT)
    monkeypatch.setattr(apps_sync, "unsaved_documents",
                        lambda root, files=None: [{"app": "rhino", "path": DXF}])
    with pytest.raises(BridgeError, match="unsaved changes"):
        server.project_combine(str(proj), action="apply", plan_id=plan["token"],
                               choices=ALL_CHOICES)
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError, match="read-only"):
        server.project_combine(str(proj), action="apply", plan_id=plan["token"])


# ------------------------------------------------------------------ real drawings, real merge3

def _real_merge_or_skip():
    try:
        drawing_merge.merge3("dxf", None, None, None)
    except NotImplementedError:
        pytest.skip("drawing_merge.merge3 is not built yet")


def test_real_dxf_combined_object_by_object(tmp_path):
    _real_merge_or_skip()
    ezdxf = pytest.importorskip("ezdxf")
    root = tmp_path / "דירה"
    root.mkdir()
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 5
    doc.layers.add("FACADE")
    doc.layers.add("STAIR")
    msp = doc.modelspace()
    facade = msp.add_line((0, 0), (1000, 0), dxfattribs={"layer": "FACADE"})
    stair = msp.add_lwpolyline([(100, 100), (200, 100), (200, 300)], dxfattribs={"layer": "STAIR"})
    fh, sh = facade.dxf.handle, stair.dxf.handle
    doc.saveas(root / "plan.dxf")
    pj.init(str(root), "דירה")
    pj.commit(str(root), "first")
    pj.create_branch(str(root), OPT)
    d = ezdxf.readfile(root / "plan.dxf")
    d.entitydb[fh].translate(0, 50, 0)
    d.saveas(root / "plan.dxf")
    pj.commit(str(root), "facade moved")
    pj.switch(str(root), "main")
    d = ezdxf.readfile(root / "plan.dxf")
    d.entitydb[sh].translate(30, 0, 0)
    d.saveas(root / "plan.dxf")
    pj.commit(str(root), "stair moved")
    plan = combine.plan(str(root), OPT)
    assert [m["file"] for m in plan["merged"]] == ["plan.dxf"], plan
    done = combine.apply(str(root), plan["token"])
    got = ezdxf.readfile(root / "plan.dxf")
    assert got.entitydb[fh].dxf.start.y == pytest.approx(50)
    assert got.entitydb[sh].get_points()[0][0] == pytest.approx(130)
    assert done["merged"][0]["file"] == "plan.dxf"
    assert pj.status(str(root))["clean"]


def test_real_rhino_object_conflict(tmp_path):
    _real_merge_or_skip()
    r3 = pytest.importorskip("rhino3dm")
    root = tmp_path / "דירה"
    root.mkdir()
    ids = {k: uuid.uuid4() for k in ("wall", "stair", "layer")}

    def write(wall_y, stair_x):
        f = r3.File3dm()
        f.Settings.ModelUnitSystem = r3.UnitSystem.Centimeters
        la = r3.Layer()
        la.Name = "Walls"
        la.Id = ids["layer"]  # Rhino keeps layer ids between saves
        f.Layers.Add(la)
        for key, a, b in (("wall", (0, wall_y), (1000, wall_y)),
                          ("stair", (stair_x, 0), (stair_x, 300))):
            at = r3.ObjectAttributes()
            at.LayerIndex = 0
            at.Id = ids[key]
            f.Objects.AddLine(r3.Point3d(*a, 0), r3.Point3d(*b, 0), at)
        p = root / "model.3dm"
        if p.exists():
            p.unlink()
        assert f.Write(str(p), 7)

    write(0, 100)
    pj.init(str(root), "דירה")
    pj.commit(str(root), "first")
    pj.create_branch(str(root), OPT)
    write(40, 100)
    pj.commit(str(root), "wall here")
    pj.switch(str(root), "main")
    write(80, 150)
    pj.commit(str(root), "wall and stair there")
    plan = combine.plan(str(root), OPT)
    keys = [c["key"] for c in plan["conflicts"]]
    assert keys == [f"model.3dm#obj:{ids['wall']}"], plan  # only the wall: both moved it
    choices = {k: "theirs" for k in keys}
    combine.apply(str(root), plan["token"], choices)
    f = r3.File3dm.FromByteArray((root / "model.3dm").read_bytes())
    by_id = {o.Attributes.Id: o.Geometry for o in f.Objects}
    assert by_id[ids["wall"]].PointAtStart.Y == pytest.approx(40)
    assert by_id[ids["stair"]].PointAtStart.X == pytest.approx(150)


def test_option_mode_older_version_of_option_has_no_name(two_changes):
    proj = two_changes
    plan = combine.plan(str(proj), f"{OPT}~1")
    assert plan["from"]["name"] is None
    assert plan["take"] == sorted(["facade.txt", "old.txt", "stair.txt"])
