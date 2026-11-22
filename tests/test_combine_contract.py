"""Independent black-box tests for combining design options (Phase 5), written from the contract
only (commit 0e93343): combine.plan / combine.apply, the project_combine tool and the guide line.
Real projects (project.py), real Rhino (rhino3dm) and DXF (ezdxf) drawings, fake apps."""
from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

r = pytest.importorskip("rhino3dm")
ezdxf = pytest.importorskip("ezdxf")

from arch_apps_mcp import (  # noqa: E402
    apps_sync, combine, drawing_compare as dc, drawing_merge as dm, project as pj, server,
    storage_pack, timeline, util, version_pictures,
)
from arch_apps_mcp.project import ProjectError  # noqa: E402
from arch_apps_mcp.util import BridgeError  # noqa: E402

from test_merge_contract import (  # noqa: E402
    dedit, dread, dxf_base, handles, move, redit, rhino_base,
)

MAIN = pj.MAIN_BRANCH


# ------------------------------------------------------------------ project helpers

def write(root: Path, rel: str, data: bytes | None):
    p = root / rel
    if data is None:
        p.unlink()
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)


def disk(root: Path) -> dict[str, bytes]:
    out = {}
    for p in root.rglob("*"):
        rel = p.relative_to(root).as_posix()
        if p.is_file() and not rel.startswith(pj.REPO_DIR + "/"):
            out[rel] = p.read_bytes()
    return out


def on(root: Path, option: str, changes: dict, msg: str) -> dict:
    pj.switch(str(root), option)
    for rel, data in changes.items():
        write(root, rel, data)
    return pj.commit(str(root), msg)


def head_id(root: Path) -> str:
    return pj.files_at(str(root), "HEAD")["id"]


def plan_file(root: Path) -> Path:
    return root / pj.REPO_DIR / combine.PLAN_FILE


def newest(root: Path) -> dict:
    return timeline.timeline(str(root))["versions"][0]


@pytest.fixture
def base_project(tmp_path):
    root = tmp_path / "פרויקט וילה"
    root.mkdir()
    files = {"plan.3dm": rhino_base(), "site.dxf": dxf_base(), "notes.txt": b"notes v1",
             "facade.dwg": b"AC1032 facade v1", "docs/brief.pdf": b"%PDF-1.4 brief",
             "stair.txt": b"stair v1"}
    for rel, data in files.items():
        write(root, rel, data)
    pj.init(str(root), "Villa")
    first = pj.commit(str(root), "first")
    return root, first, files


@pytest.fixture
def full(base_project):
    """Option B and main both worked since 'first':
    B: notes.txt changed, B-new.txt added, docs/brief.pdf deleted, door moved in plan.3dm,
       facade.dwg changed, wall moved +5 in site.dxf.
    main: wall moved in plan.3dm, facade.dwg changed, wall moved +9 in site.dxf."""
    root, first, files = base_project
    wall = handles(dread(files["site.dxf"]))["wall"]
    pj.create_branch(str(root), "B")
    b_files = {"notes.txt": b"notes B", "B-new.txt": b"new in B", "docs/brief.pdf": None,
               "plan.3dm": redit(files["plan.3dm"], lambda f: move(f, "door", 30)),
               "facade.dwg": b"AC1032 facade B",
               "site.dxf": dedit(files["site.dxf"], lambda d, h: d.entitydb[h["wall"]].translate(0, 5, 0))}
    b = on(root, "B", b_files, "B work")
    m_files = {"plan.3dm": redit(files["plan.3dm"], lambda f: move(f, "wall", 20)),
               "facade.dwg": b"AC1032 facade main",
               "site.dxf": dedit(files["site.dxf"], lambda d, h: d.entitydb[h["wall"]].translate(0, 9, 0))}
    m = on(root, MAIN, m_files, "main work")
    return {"root": root, "first": first, "b": b, "m": m, "files": files, "b_files": b_files,
            "m_files": m_files, "wall": wall, "obj_key": f"site.dxf#obj:{wall}"}


def full_choices(s) -> dict:
    return {"facade.dwg": "both", s["obj_key"]: "theirs"}


# ------------------------------------------------------------------ plan: option mode

def test_plan_option_lists(full):
    s = full
    p = combine.plan(str(s["root"]), "B")
    assert set(p) >= {"token", "mode", "into", "from", "base", "already_included", "take",
                      "merged", "conflicts", "summary"}
    assert p["mode"] == "option" and p["into"] == MAIN and p["already_included"] is False
    assert p["from"] == {"name": "B", "version": s["b"]["short"], "message": "B work"}
    assert p["base"] == s["first"]["short"]
    assert sorted(p["take"]) == ["B-new.txt", "docs/brief.pdf", "notes.txt"]
    (mg,) = p["merged"]
    assert mg["file"] == "plan.3dm" and set(mg) >= {"file", "applied", "layers"}
    assert mg["applied"] == {"added": 0, "removed": 0, "changed": 0, "moved": 1}
    conf = {c["key"]: c for c in p["conflicts"]}
    assert set(conf) == {"facade.dwg", s["obj_key"]}
    f = conf["facade.dwg"]
    assert f["file"] == "facade.dwg" and f["level"] == "file" and f["note"] is None
    assert f["options"] == ["ours", "theirs", "both"]
    assert isinstance(f["description"], str) and f["description"].strip()
    o = conf[s["obj_key"]]
    assert o["file"] == "site.dxf" and o["level"] == "object" and o["note"] is None
    assert o["options"] == ["ours", "theirs"]
    assert o["what"] == "object" and o["type"] == "line" and o["layer"] == "A-WALL"
    assert o["name"] == "" and o["ours"] == "moved" and o["theirs"] == "moved"
    assert o["description"] == "Line on A-WALL: moved in this option, moved in the other."


def test_plan_summary_first_line_and_conflict_lines(full):
    p = combine.plan(str(full["root"]), "B")
    assert p["summary"][0] == ("Combining option 'B' into 'main': 3 files come in, 1 drawing "
                               "combined object by object, 2 things to decide.")
    assert set(p["summary"][1:]) == {c["description"] for c in p["conflicts"]}
    assert len(p["summary"]) == 3


def test_plan_changes_nothing_but_the_plan_file(full):
    root = full["root"]
    before = (disk(root), pj.status(str(root)), len(pj.operations(str(root), 1000)),
              head_id(root), pj.branches(str(root)))
    assert not plan_file(root).exists()
    p = combine.plan(str(root), "B")
    after = (disk(root), pj.status(str(root)), len(pj.operations(str(root), 1000)),
             head_id(root), pj.branches(str(root)))
    assert before == after
    assert plan_file(root).is_file() and p["token"] in plan_file(root).read_text(encoding="utf-8")
    json.loads(plan_file(root).read_text(encoding="utf-8"))


def test_token_rules(full):
    root = str(full["root"])
    a = combine.plan(root, "B")
    b = combine.plan(root, "B")
    assert re.fullmatch(r"[0-9a-f]{12}", a["token"]) and a["token"] == b["token"]
    v = combine.plan(root, "B", mode="version")
    assert v["token"] != a["token"]
    assert v["token"] in plan_file(full["root"]).read_text(encoding="utf-8")   # one plan at a time
    assert a["token"] not in plan_file(full["root"]).read_text(encoding="utf-8")
    with pytest.raises(ProjectError, match="(?i)new plan"):
        combine.apply(root, a["token"], full_choices(full))


def test_token_changes_when_ours_moves(full):
    root = full["root"]
    a = combine.plan(str(root), "B")
    on(root, MAIN, {"stair.txt": b"stair main"}, "more main")
    assert combine.plan(str(root), "B")["token"] != a["token"]


def test_plan_file_level_note_after_object_merge_was_tried(base_project):
    root, first, files = base_project

    def material(f):
        m = r.Material()
        m.Name = "Concrete"
        f.Materials.Add(m)
        move(f, "door", 3)
    pj.create_branch(str(root), "B")
    on(root, "B", {"plan.3dm": redit(files["plan.3dm"], material)}, "B")
    on(root, MAIN, {"plan.3dm": redit(files["plan.3dm"], lambda f: move(f, "wall", 4))}, "m")
    p = combine.plan(str(root), "B")
    (c,) = p["conflicts"]
    assert c["key"] == "plan.3dm" and c["level"] == "file" and c["note"] == dm.NOTE_UNSUPPORTED
    assert c["options"] == ["ours", "theirs", "both"]
    assert p["merged"] == [] and p["take"] == []


def test_plan_summary_at_most_8_lines(base_project):
    root, first, _ = base_project
    for i in range(9):
        write(root, f"d{i}.dwg", b"AC1032 base")
    pj.commit(str(root), "nine drawings")
    pj.create_branch(str(root), "B")
    on(root, "B", {f"d{i}.dwg": b"AC1032 B" for i in range(9)}, "B")
    on(root, MAIN, {f"d{i}.dwg": b"AC1032 main" for i in range(9)}, "m")
    p = combine.plan(str(root), "B")
    assert len(p["conflicts"]) == 9
    sm = p["summary"]
    assert len(sm) <= 8
    assert sm[0].endswith("9 things to decide.")
    m = re.fullmatch(r"and (\d+) more to decide\.", sm[-1])
    assert m, sm
    shown = sm[1:-1]
    assert len(shown) + int(m.group(1)) == 9
    assert set(shown) <= {c["description"] for c in p["conflicts"]}


def test_plan_already_included(base_project):
    root, first, _ = base_project
    pj.create_branch(str(root), "B", switch=False)
    on(root, MAIN, {"notes.txt": b"later"}, "later on main")
    p = combine.plan(str(root), "B")
    assert p["already_included"] is True
    assert p["take"] == [] and p["merged"] == [] and p["conflicts"] == []
    assert p["base"] == first["short"] == p["from"]["version"]


def test_plan_and_apply_when_ours_is_part_of_theirs(base_project):
    root, first, files = base_project
    pj.create_branch(str(root), "B")
    new_plan = redit(files["plan.3dm"], lambda f: move(f, "door", 5))
    b = on(root, "B", {"plan.3dm": new_plan, "notes.txt": b"B notes"}, "B only")
    pj.switch(str(root), MAIN)
    p = combine.plan(str(root), "B")
    assert p["base"] == first["short"] and p["already_included"] is False
    assert sorted(p["take"]) == ["notes.txt", "plan.3dm"]
    assert p["merged"] == [] and p["conflicts"] == []
    out = combine.apply(str(root), p["token"])
    assert (root / "plan.3dm").read_bytes() == new_plan
    assert (root / "notes.txt").read_bytes() == b"B notes"
    assert newest(root)["parents"] == [first["short"], b["short"]]    # a combined version
    assert out["commit"]["message"] == 'Combined option "B" into "main"'


def test_plan_hebrew_option_name(base_project):
    root, first, _ = base_project
    pj.create_branch(str(root), "אופציה ב")
    on(root, "אופציה ב", {"notes.txt": b"heb"}, "עבודה")
    pj.switch(str(root), MAIN)
    p = combine.plan(str(root), "אופציה ב")
    assert p["from"]["name"] == "אופציה ב" and p["take"] == ["notes.txt"]
    assert p["summary"][0].startswith("Combining option 'אופציה ב' into 'main': ")
    out = combine.apply(str(root), p["token"])
    assert out["commit"]["message"] == 'Combined option "אופציה ב" into "main"'


# ------------------------------------------------------------------ plan: version mode

@pytest.fixture
def steps(base_project):
    root, first, files = base_project
    pj.create_branch(str(root), "B")
    c1 = on(root, "B", {"stair.txt": b"stair B"}, "stair moved")
    c2 = on(root, "B", {"notes.txt": b"notes B"}, "notes changed")
    m = on(root, MAIN, {"facade.dwg": b"AC1032 main"}, "facade main")
    return {"root": root, "first": first, "c1": c1, "c2": c2, "m": m}


def test_plan_version_mode_only_that_versions_change(steps):
    s = steps
    p = combine.plan(str(s["root"]), s["c1"]["short"], mode="version")
    assert p["mode"] == "version" and p["take"] == ["stair.txt"]
    assert p["base"] == s["first"]["short"]
    assert p["from"]["version"] == s["c1"]["short"] and p["from"]["message"] == "stair moved"
    assert p["conflicts"] == [] and p["merged"] == []
    out = combine.apply(str(s["root"]), p["token"])
    assert (s["root"] / "stair.txt").read_bytes() == b"stair B"
    assert (s["root"] / "notes.txt").read_bytes() == b"notes v1"
    assert newest(s["root"])["parents"] == [s["m"]["short"]]           # one parent
    assert out["commit"]["message"].startswith('Took "stair moved" from ')


def test_version_mode_default_message_with_option(steps):
    s = steps
    p = combine.plan(str(s["root"]), "B", mode="version")
    assert p["take"] == ["notes.txt"] and p["from"]["name"] == "B"
    assert p["base"] == s["c1"]["short"]
    out = combine.apply(str(s["root"]), p["token"])
    assert out["commit"]["message"] == 'Took "notes changed" from option "B"'
    assert out["commit"]["branch"] == MAIN


def test_option_mode_with_a_version_source(steps):
    s = steps
    p = combine.plan(str(s["root"]), s["c1"]["short"])
    assert p["from"]["name"] is None and p["take"] == ["stair.txt"]
    out = combine.apply(str(s["root"]), p["token"])
    assert out["commit"]["message"] == f'Combined version {s["c1"]["short"]} into "main"'
    assert newest(s["root"])["parents"] == [s["m"]["short"], s["c1"]["short"]]


def test_custom_message(steps):
    s = steps
    p = combine.plan(str(s["root"]), "B")
    out = combine.apply(str(s["root"]), p["token"], message="הבאנו את המדרגות")
    assert out["commit"]["message"] == "הבאנו את המדרגות"


# ------------------------------------------------------------------ plan: errors

def test_plan_first_version_error(base_project):
    root, first, _ = base_project
    with pytest.raises(ProjectError) as e:
        combine.plan(str(root), first["short"], mode="version")
    assert "That is the first version, so there is no change to take from it." in str(e.value)


def test_plan_same_option_error(full):
    with pytest.raises(ProjectError) as e:
        combine.plan(str(full["root"]), MAIN)
    assert "That is the option you're on already." in str(e.value)


def test_plan_unknown_source(full):
    with pytest.raises(ProjectError):
        combine.plan(str(full["root"]), "no-such-option")
    assert not plan_file(full["root"]).exists()


def test_plan_not_a_project_and_no_versions(tmp_path):
    (tmp_path / "x").mkdir()
    with pytest.raises(ProjectError):
        combine.plan(str(tmp_path / "x"), "B")
    pj.init(str(tmp_path / "x"), "X")
    with pytest.raises(ProjectError):
        combine.plan(str(tmp_path / "x"), "B")


def test_plan_from_a_file_path_inside_project(full):
    p = combine.plan(str(full["root"] / "docs"), "B")
    assert p["into"] == MAIN


# ------------------------------------------------------------------ apply: refusals

def test_apply_without_plan(base_project):
    root, *_ = base_project
    with pytest.raises(ProjectError):
        combine.apply(str(root), "0123456789ab")


def test_apply_wrong_token(full):
    combine.plan(str(full["root"]), "B")
    with pytest.raises(ProjectError, match="(?i)new plan"):
        combine.apply(str(full["root"]), "0123456789ab", full_choices(full))


def test_apply_refused_when_ours_changed(full):
    root = full["root"]
    p = combine.plan(str(root), "B")
    on(root, MAIN, {"stair.txt": b"stair main"}, "more")
    with pytest.raises(ProjectError) as e:
        combine.apply(str(root), p["token"], full_choices(full))
    assert "Something changed since the plan: make a new one." in str(e.value)


def test_apply_refused_when_theirs_changed(full):
    root = full["root"]
    p = combine.plan(str(root), "B")
    on(root, "B", {"stair.txt": b"stair B2"}, "more B")
    pj.switch(str(root), MAIN)
    with pytest.raises(ProjectError) as e:
        combine.apply(str(root), p["token"], full_choices(full))
    assert "Something changed since the plan: make a new one." in str(e.value)


def test_apply_refused_with_missing_or_bad_choices(full):
    root = full["root"]
    p = combine.plan(str(root), "B")
    conf = {c["key"]: c for c in p["conflicts"]}
    before = (disk(root), head_id(root))
    with pytest.raises(ProjectError) as e:
        combine.apply(str(root), p["token"])
    for c in p["conflicts"]:
        assert c["description"] in str(e.value)
    with pytest.raises(ProjectError) as e:
        combine.apply(str(root), p["token"], {"facade.dwg": "ours"})
    assert conf[full["obj_key"]]["description"] in str(e.value)
    for bad in ({"facade.dwg": "maybe", full["obj_key"]: "ours"},
                {"facade.dwg": "ours", full["obj_key"]: "both"}):
        with pytest.raises(ProjectError):
            combine.apply(str(root), p["token"], bad)
    assert (disk(root), head_id(root)) == before
    assert plan_file(root).exists()


def test_apply_refused_with_unsaved_changes_then_put_aside(full):
    root = full["root"]
    p = combine.plan(str(root), "B")
    write(root, "notes.txt", b"unsaved local notes")
    with pytest.raises(ProjectError) as e:
        combine.apply(str(root), p["token"], full_choices(full))
    assert "notes.txt" in str(e.value) and "aren't saved" in str(e.value)
    assert (root / "notes.txt").read_bytes() == b"unsaved local notes"
    out = combine.apply(str(root), p["token"], full_choices(full), put_aside=True)
    assert out["put_aside"] and "notes.txt" in out["put_aside"]["files"]
    assert (root / "notes.txt").read_bytes() == b"notes B"
    (st,) = pj.stash_list(str(root))
    assert "notes.txt" in st["files"]


def test_apply_put_aside_none_when_clean(steps):
    p = combine.plan(str(steps["root"]), "B")
    assert combine.apply(str(steps["root"]), p["token"])["put_aside"] is None


# ------------------------------------------------------------------ apply: writing

def test_apply_full(full):
    s = full
    root = s["root"]
    p = combine.plan(str(root), "B")
    out = combine.apply(str(root), p["token"], full_choices(s))
    assert set(out) >= {"commit", "written", "deleted", "copies", "merged", "put_aside"}
    now = disk(root)
    # take
    assert now["notes.txt"] == b"notes B" and now["B-new.txt"] == b"new in B"
    assert "docs/brief.pdf" not in now
    # file conflict "both": ours stays, theirs saved next to it
    assert now["facade.dwg"] == b"AC1032 facade main"
    assert now["facade (B).dwg"] == b"AC1032 facade B"
    assert out["copies"] == ["facade (B).dwg"]
    # merged drawing: both moves are in
    d = dc.load("rhino", now["plan.3dm"])
    by = {o.name: o for o in d.objects.values()}
    assert by["wall"].bbox[1] == pytest.approx(20) and by["door"].bbox[1] == pytest.approx(30)
    # object conflict decided "theirs"
    site = dc.load("dxf", now["site.dxf"])
    assert site.objects[s["wall"]].bbox[1] == pytest.approx(5)
    assert {"notes.txt", "B-new.txt", "plan.3dm", "site.dxf"} <= set(out["written"])
    assert out["deleted"] == ["docs/brief.pdf"]
    mg = {m["file"]: m for m in out["merged"]}
    assert set(mg["plan.3dm"]) >= {"file", "applied", "layers", "renumbered"}
    assert mg["plan.3dm"]["applied"]["moved"] == 1
    # the new version
    c = out["commit"]
    assert set(c) >= {"id", "short", "message", "date", "author", "branch", "added", "changed",
                      "deleted"}
    assert c["message"] == 'Combined option "B" into "main"' and c["branch"] == MAIN
    assert {"B-new.txt", "facade (B).dwg"} <= set(c["added"])
    assert c["deleted"] == ["docs/brief.pdf"]
    assert {"notes.txt", "plan.3dm", "site.dxf"} <= set(c["changed"])
    assert pj.status(str(root))["clean"] is True
    assert head_id(root) == c["id"]
    stored = pj.files_at(str(root), "HEAD")["files"]
    assert set(stored) == set(now)
    assert pj.read_file(str(root), "HEAD", "plan.3dm") == now["plan.3dm"]
    assert not plan_file(root).exists()


def test_apply_two_parents_in_timeline_and_log(full):
    s = full
    root = s["root"]
    p = combine.plan(str(root), "B")
    out = combine.apply(str(root), p["token"], full_choices(s))
    v = newest(root)
    assert v["short"] == out["commit"]["short"]
    assert v["parents"] == [s["m"]["short"], s["b"]["short"]]
    lg = pj.log(str(root), limit=20)
    assert lg[0]["short"] == out["commit"]["short"]
    shorts = [e["short"] for e in lg]
    assert s["b"]["short"] in shorts and s["m"]["short"] in shorts
    assert "B-new.txt" in lg[0]["added"]                 # changes vs first parent (ours)
    # now B is part of main
    again = combine.plan(str(root), "B")
    assert again["already_included"] is True


def test_apply_choices_ours_and_theirs_for_file(full):
    s = full
    root = s["root"]
    p = combine.plan(str(root), "B")
    combine.apply(str(root), p["token"], {"facade.dwg": "theirs", s["obj_key"]: "ours"})
    now = disk(root)
    assert now["facade.dwg"] == b"AC1032 facade B" and "facade (B).dwg" not in now
    assert dc.load("dxf", now["site.dxf"]).objects[s["wall"]].bbox[1] == pytest.approx(9)


def test_apply_choice_ours_for_file_keeps_it(full):
    s = full
    root = s["root"]
    p = combine.plan(str(root), "B")
    out = combine.apply(str(root), p["token"], {"facade.dwg": "ours", s["obj_key"]: "ours"})
    assert (root / "facade.dwg").read_bytes() == b"AC1032 facade main"
    assert out["copies"] == []


def test_both_copy_never_overwrites_and_works_in_subfolders(base_project):
    root, first, _ = base_project
    write(root, "drawings/elev.dwg", b"AC1032 elev")
    write(root, "facade (B).dwg", b"AC1032 an older copy")
    pj.commit(str(root), "more")
    pj.create_branch(str(root), "B")
    on(root, "B", {"facade.dwg": b"AC1032 B", "drawings/elev.dwg": b"AC1032 elev B"}, "B")
    on(root, MAIN, {"facade.dwg": b"AC1032 M", "drawings/elev.dwg": b"AC1032 elev M"}, "M")
    p = combine.plan(str(root), "B")
    out = combine.apply(str(root), p["token"], {"facade.dwg": "both",
                                                "drawings/elev.dwg": "both"})
    now = disk(root)
    assert sorted(out["copies"]) == ["drawings/elev (B).dwg", "facade (B) 2.dwg"]
    assert now["facade (B).dwg"] == b"AC1032 an older copy"
    assert now["facade (B) 2.dwg"] == b"AC1032 B" and now["facade.dwg"] == b"AC1032 M"
    assert now["drawings/elev (B).dwg"] == b"AC1032 elev B"


def test_apply_object_conflict_in_rhino(base_project):
    root, first, files = base_project
    pj.create_branch(str(root), "B")
    b_plan = redit(files["plan.3dm"], lambda f: move(f, "wall", 7))
    on(root, "B", {"plan.3dm": b_plan}, "B")
    on(root, MAIN, {"plan.3dm": redit(files["plan.3dm"], lambda f: move(f, "wall", 3))}, "M")
    p = combine.plan(str(root), "B")
    (c,) = p["conflicts"]
    wall = {o.name: o.id for o in dc.load("rhino", files["plan.3dm"]).objects.values()}["wall"]
    assert c["key"] == f"plan.3dm#obj:{wall}" and c["level"] == "object"
    assert c["type"] == "line" and c["layer"] == "A-WALL" and c["name"] == "wall"
    combine.apply(str(root), p["token"], {c["key"]: "theirs"})
    by = {o.name: o for o in dc.load("rhino", (root / "plan.3dm").read_bytes()).objects.values()}
    assert by["wall"].bbox[1] == pytest.approx(7)


def test_apply_records_operation_and_undo_restores_exactly(full):
    s = full
    root = s["root"]
    before_disk = disk(root)
    before_head = head_id(root)
    before_branches = pj.branches(str(root))
    p = combine.plan(str(root), "B")
    out = combine.apply(str(root), p["token"], full_choices(s))
    op = pj.operations(str(root), 1)[0]
    assert op["op"] == "combine" and not op["undone"]
    assert out["commit"]["short"] in op["summary"] or op["summary"]
    u = pj.undo_last_operation(str(root))
    assert u["undone"]["op"] == "combine"
    assert disk(root) == before_disk
    assert head_id(root) == before_head
    assert pj.branches(str(root)) == before_branches
    assert pj.status(str(root))["clean"] is True


def test_undo_after_put_aside_brings_back_the_unsaved_file(full):
    root = full["root"]
    p = combine.plan(str(root), "B")
    write(root, "notes.txt", b"unsaved local notes")
    before = disk(root)
    combine.apply(str(root), p["token"], full_choices(full), put_aside=True)
    pj.undo_last_operation(str(root))
    assert disk(root) == before
    assert pj.stash_list(str(root)) == []


# ------------------------------------------------------------------ the project_combine tool

@pytest.fixture
def apps(tmp_path, monkeypatch):
    monkeypatch.setattr(util, "HOME", tmp_path / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_READ_ONLY", raising=False)
    state = {"unsaved": [], "reloaded": []}
    monkeypatch.setattr(apps_sync, "save_documents",
                        lambda root, files=None: {"saved": [], "failed": [], "skipped": []})
    monkeypatch.setattr(apps_sync, "unsaved_documents", lambda root, files=None: list(state["unsaved"]))

    def reload(root, files):
        state["reloaded"].append(list(files))
        return {"reloaded": [], "closed": [], "failed": [], "skipped": []}
    monkeypatch.setattr(apps_sync, "reload_documents", reload)
    monkeypatch.setattr(version_pictures, "capture_for_version",
                        lambda root, cid, files: {"pictures": [], "skipped": []})
    monkeypatch.setattr(storage_pack, "maybe_compact", lambda path, *a, **k: None)
    return state


def activity() -> str:
    f = util.HOME / "logs" / "activity.log"
    return f.read_text(encoding="utf-8") if f.exists() else ""


def test_tool_plan_and_apply(full, apps):
    s = full
    root = str(s["root"])
    p = server.project_combine(root, action="plan", source="B")
    assert p["token"] and p["take"] and p["conflicts"]
    out = server.project_combine(root, action="apply", plan_id=p["token"], choices=full_choices(s))
    assert out["commit"]["message"] == 'Combined option "B" into "main"'
    assert "apps" in out
    touched = set(apps["reloaded"][0])
    assert {"notes.txt", "B-new.txt", "plan.3dm", "facade (B).dwg"} <= touched
    assert "combine" in activity()


def test_tool_version_mode(steps, apps):
    p = server.project_combine(str(steps["root"]), action="plan", source="B", mode="version")
    assert p["mode"] == "version" and p["take"] == ["notes.txt"]


def test_tool_input_errors(full, apps):
    root = str(full["root"])
    with pytest.raises(BridgeError):
        server.project_combine(root, action="plan", source="  ")
    with pytest.raises(BridgeError, match="Unknown action"):
        server.project_combine(root, action="bogus", source="B")
    with pytest.raises(BridgeError, match="plan"):
        server.project_combine(root, action="apply")
    with pytest.raises(BridgeError) as e:
        server.project_combine(root, action="plan", source=MAIN)
    assert "That is the option you're on already." in str(e.value)


def test_tool_apply_refused_while_app_has_unsaved_document(full, apps):
    root = full["root"]
    p = server.project_combine(str(root), action="plan", source="B")
    before = (disk(root), head_id(root))
    apps["unsaved"] = [{"path": "plan.3dm", "app": "rhino"}]
    with pytest.raises(BridgeError) as e:
        server.project_combine(str(root), action="apply", plan_id=p["token"],
                               choices=full_choices(full))
    assert "plan.3dm" in str(e.value) and "unsaved" in str(e.value)
    assert (disk(root), head_id(root)) == before and plan_file(root).exists()
    apps["unsaved"] = []
    server.project_combine(str(root), action="apply", plan_id=p["token"], choices=full_choices(full))


def test_tool_apply_blocked_in_read_only_mode(full, apps, monkeypatch):
    root = full["root"]
    p = server.project_combine(str(root), action="plan", source="B")
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError, match="read-only"):
        server.project_combine(str(root), action="apply", plan_id=p["token"],
                               choices=full_choices(full))
    assert head_id(root) == full["m"]["id"]


def _call(name: str, args: dict):
    try:
        res = asyncio.run(server.mcp.call_tool(name, args))
    except Exception as e:  # the SDK raises ToolError in-process
        return True, str(e)
    if hasattr(res, "content"):
        return bool(getattr(res, "isError", False)), " ".join(getattr(c, "text", "") for c in res.content)
    content = res[0] if isinstance(res, tuple) else res
    return False, " ".join(getattr(c, "text", "") or "" for c in content)


def test_tool_errors_are_readable_messages(full, apps):
    root = str(full["root"])
    err, text = _call("project_combine", {"path": root, "action": "plan", "source": "nosuchoption"})
    assert err and "Traceback" not in text and text.strip()
    err, text = _call("project_combine", {"path": root, "action": "apply",
                                          "plan_id": "0123456789ab"})
    assert err and "Traceback" not in text and "NotImplementedError" not in text
    err, text = _call("project_combine", {"path": root, "action": "plan", "source": "B"})
    assert not err and "token" in text


def test_tool_registered_count_39_and_hints():
    listed = {t.name: t for t in asyncio.run(server.mcp.list_tools())}
    assert len(listed) == 39 and "project_combine" in listed
    t = listed["project_combine"]
    assert t.annotations.read_only_hint is not True
    assert t.annotations.title == "Combine design options"
    props = (t.input_schema if hasattr(t, "input_schema") else t.inputSchema)["properties"]
    assert {"path", "action", "source", "mode", "plan_id", "choices", "message",
            "put_aside"} <= set(props)
    assert "undo" in (t.description or "").lower()


def test_guide_has_combining_options_line():
    core = (ROOT / "server" / "src" / "arch_apps_mcp" / "guides" / "core.md").read_text(encoding="utf-8")
    (line,) = [ln for ln in core.splitlines() if ln.startswith("- **Combining options:**")]
    for needed in ("project_combine", 'action="plan"', 'action="apply"', "plan_id", "choices",
                   'mode="option"', 'mode="version"', "Never combine without asking"):
        assert needed in line
    for word in ("merge", "cherry", "rebase", "branch", "commit"):
        assert word not in line.lower()
