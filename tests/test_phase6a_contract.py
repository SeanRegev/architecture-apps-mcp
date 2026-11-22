"""Independent black-box tests for Phase 6a (merge requests and git-like options), written from the
contract only (commit 7b2ed90): merge_requests.py, project.archived_options / archive_option,
timeline() PHASE 6a fields, compare_picture.render_drawing + INK, version_pictures PHASE 6a,
the server tools' screen binding and new actions, and the guide lines.
Real temp projects (project.py), real DXF drawings (ezdxf), fake apps."""
from __future__ import annotations

import asyncio
import inspect
import io
import json
import re
import struct
import sys
import zlib
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

ezdxf = pytest.importorskip("ezdxf")

from arch_apps_mcp import (  # noqa: E402
    adobe, apps_sync, autocad, compare_picture as cp, drawing_compare as dc, merge_requests as mr,
    project as pj, server, timeline, util, version_pictures as vp,
)
from arch_apps_mcp.drawing_compare import CompareError, Drawing, Layer, Obj  # noqa: E402
from arch_apps_mcp.project import ProjectError  # noqa: E402
from arch_apps_mcp.util import BridgeError  # noqa: E402

MAIN = pj.MAIN_BRANCH
GARDEN = "גינה"
UI = "ui://arch-apps/timeline.html"
CHECK_KEYS = ["on_target", "conflicts", "overlaps", "open_documents"]


# ------------------------------------------------------------------ fakes

@pytest.fixture(autouse=True)
def quiet_apps(monkeypatch, tmp_path):
    """No app is open (unless a test puts a document into UNSAVED)."""
    unsaved: list[dict] = []
    monkeypatch.setattr(util, "HOME", tmp_path / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_READ_ONLY", raising=False)
    monkeypatch.setattr(apps_sync, "unsaved_documents", lambda root, files=None: list(unsaved))
    monkeypatch.setattr(apps_sync, "save_documents",
                        lambda root, files=None: {"saved": [], "failed": [], "skipped": []})
    monkeypatch.setattr(apps_sync, "reload_documents",
                        lambda root, files: {"reloaded": [], "closed": [], "failed": [], "skipped": []})
    monkeypatch.setattr(apps_sync, "open_documents", lambda root: {"documents": [], "skipped": []})
    return unsaved


# ------------------------------------------------------------------ DXF helpers

def dbytes(doc) -> bytes:
    s = io.StringIO()
    doc.write(s)
    return s.getvalue().encode("utf-8")


def dread(data: bytes):
    return ezdxf.read(io.StringIO(data.decode("utf-8")))


def dxf_base() -> bytes:
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 6
    for name, col in (("A-WALL", 1), ("POOL", 5), ("GARDEN", 3), ("קירות", 2)):
        doc.layers.add(name, color=col)
    msp = doc.modelspace()
    msp.add_line((0, -50), (200, -50), dxfattribs={"layer": "A-WALL"})        # the wall
    msp.add_circle((300, 300), 1, dxfattribs={"layer": "A-WALL"})             # a column
    return dbytes(doc)


def wall_handle(data: bytes) -> str:
    return next(e.dxf.handle for e in dread(data).modelspace() if e.dxftype() == "LINE")


def column_handle(data: bytes) -> str:
    return next(e.dxf.handle for e in dread(data).modelspace() if e.dxftype() == "CIRCLE")


def square(msp, x0, y0, x1, y1, layer):
    return msp.add_lwpolyline([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], close=True,
                              dxfattribs={"layer": layer})


def edit(data: bytes, fn, skip: int = 0) -> tuple[bytes, list[str]]:
    """Apply fn(msp, doc) -> list of new entities; returns (bytes, their handles). `skip` handles
    are used up first so the other side's new objects get different ids."""
    doc = dread(data)
    for _ in range(skip):
        doc.entitydb.handles.next()
    made = fn(doc.modelspace(), doc) or []
    return dbytes(doc), [e.dxf.handle for e in made]


# ------------------------------------------------------------------ project helpers

def write(root: Path, rel: str, data: bytes):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)


def on(root: Path, option: str, changes: dict, msg: str) -> dict:
    pj.switch(str(root), option)
    for rel, data in changes.items():
        write(root, rel, data)
    return pj.commit(str(root), msg)


def make_project(tmp_path, files: dict | None = None) -> Path:
    root = tmp_path / "פרויקט וילה"
    root.mkdir()
    for rel, data in (files or {"site.dxf": dxf_base(), "notes.txt": b"notes v1"}).items():
        write(root, rel, data)
    pj.init(str(root), "Villa")
    pj.commit(str(root), "first")
    return root


def req_file(root: Path, rid: str) -> Path:
    return root / pj.REPO_DIR / mr.REQUESTS_DIR / f"{rid}.json"


@pytest.fixture
def overlap_project(tmp_path):
    """main adds a POOL square (0,0)-(10,10); option גינה adds a GARDEN circle at (5,5) r 2."""
    root = make_project(tmp_path)
    base = (root / "site.dxf").read_bytes()
    pj.create_branch(str(root), GARDEN)
    theirs, (hc,) = edit(base, lambda m, d: [m.add_circle((5, 5), 2, dxfattribs={"layer": "GARDEN"})],
                         skip=100)
    g = on(root, GARDEN, {"site.dxf": theirs}, "garden")
    ours, (hp,) = edit(base, lambda m, d: [square(m, 0, 0, 10, 10, "POOL")])
    m = on(root, MAIN, {"site.dxf": ours}, "pool")
    assert hp != hc
    key = f"overlap:site.dxf#{hp}|{hc}"
    return {"root": root, "g": g, "m": m, "hp": hp, "hc": hc, "key": key}


@pytest.fixture
def conflict_project(tmp_path):
    """Both sides moved the same wall (collinear, overlapping places) and both changed notes.txt."""
    root = make_project(tmp_path)
    base = (root / "site.dxf").read_bytes()
    wall = wall_handle(base)
    pj.create_branch(str(root), GARDEN)

    def mover(dx):
        def fn(m, d):
            d.entitydb[wall].translate(dx, 0, 0)
        return fn
    g = on(root, GARDEN, {"site.dxf": edit(base, mover(2))[0], "notes.txt": b"notes garden"}, "garden")
    m = on(root, MAIN, {"site.dxf": edit(base, mover(1))[0], "notes.txt": b"notes main"}, "main work")
    return {"root": root, "g": g, "m": m, "wall": wall,
            "obj_key": f"site.dxf#obj:{wall}", "file_key": "notes.txt"}


def checks(v) -> dict:
    return {c["key"]: c for c in v["checks"]}


# ================================================================== open_request + store

def test_open_request_store_format(overlap_project):
    s = overlap_project
    v = mr.open_request(str(s["root"]), GARDEN)
    assert v["id"] == "m1"
    f = req_file(s["root"], "m1")
    assert f.is_file()
    data = json.loads(f.read_text(encoding="utf-8"))
    assert {k for k in data if not k.startswith("_")} == {"id", "title", "from", "into", "state", "created", "author",
                         "merged_version", "closed", "choices", "acknowledged"}
    assert data["id"] == "m1" and data["from"] == GARDEN and data["into"] == MAIN
    assert data["state"] == "open" and data["merged_version"] is None and data["closed"] is None
    assert data["choices"] == {} and data["acknowledged"] == []
    assert data["author"] == pj._full_name()
    datetime.fromisoformat(data["created"])
    assert data["title"] == f'Merge "{GARDEN}" into "{MAIN}"'


def test_open_request_custom_title_and_path_inside_project(overlap_project):
    s = overlap_project
    v = mr.open_request(str(s["root"] / "site.dxf"), GARDEN, title="בריכה וגינה")
    assert v["title"] == "בריכה וגינה"


def test_open_request_ids_count_up(overlap_project):
    s = overlap_project
    root = s["root"]
    pj.create_branch(str(root), "B", from_ref=MAIN)
    on(root, "B", {"b.txt": b"b"}, "b work")
    pj.switch(str(root), MAIN)
    assert mr.open_request(str(root), GARDEN)["id"] == "m1"
    assert mr.open_request(str(root), "B")["id"] == "m2"
    assert req_file(root, "m2").is_file()


def test_open_request_duplicate_returns_existing(overlap_project):
    s = overlap_project
    a = mr.open_request(str(s["root"]), GARDEN)
    b = mr.open_request(str(s["root"]), GARDEN, title="other")
    assert b["id"] == a["id"] == "m1" and b["title"] == a["title"]
    assert sorted(p.name for p in (s["root"] / pj.REPO_DIR / mr.REQUESTS_DIR).glob("*.json")) == ["m1.json"]


def test_open_request_after_close_makes_new(overlap_project):
    s = overlap_project
    mr.open_request(str(s["root"]), GARDEN)
    mr.close(str(s["root"]), "m1")
    assert mr.open_request(str(s["root"]), GARDEN)["id"] == "m2"


def test_open_request_refusals(overlap_project, tmp_path):
    s = overlap_project
    root = str(s["root"])
    with pytest.raises(ProjectError):
        mr.open_request(root, MAIN)                      # the current option
    with pytest.raises(ProjectError):
        mr.open_request(root, "no such option")
    pj.create_branch(root, "empty", from_ref=MAIN, switch=False)
    with pytest.raises(ProjectError) as e:
        mr.open_request(root, "empty")
    assert "Everything in 'empty' is already in 'main'." in str(e.value)
    assert not (s["root"] / pj.REPO_DIR / mr.REQUESTS_DIR / "m1.json").exists()


def test_into_is_current_option(overlap_project):
    s = overlap_project
    pj.switch(str(s["root"]), GARDEN)
    v = mr.open_request(str(s["root"]), MAIN)
    assert v["from"] == MAIN and v["into"] == GARDEN
    assert v["title"] == f'Merge "{MAIN}" into "{GARDEN}"'


# ================================================================== view

def test_view_fields_versions_and_checks_order(overlap_project):
    s = overlap_project
    mr.open_request(str(s["root"]), GARDEN)
    v = mr.view(str(s["root"]), "m1")
    for k in ("id", "title", "from", "into", "state", "created", "author", "merged_version", "closed",
              "choices", "acknowledged", "versions", "plan", "overlaps", "checks", "can_merge", "needs"):
        assert k in v, k
    fr, into = v["versions"]["from"], v["versions"]["into"]
    assert [x["short"] for x in fr] == [s["g"]["short"]]
    assert [x["short"] for x in into] == [s["m"]["short"]]
    for x in fr + into:
        assert set(x) >= {"short", "message", "date", "author"}
    assert fr[0]["message"] == "garden" and into[0]["message"] == "pool"
    assert [c["key"] for c in v["checks"]] == CHECK_KEYS
    for c in v["checks"]:
        assert isinstance(c["ok"], bool) and isinstance(c["text"], str) and c["text"].strip()
    assert isinstance(v["plan"], dict) and v["plan"]["into"] == MAIN
    assert v["plan"]["from"]["name"] == GARDEN


def test_view_versions_newest_first(overlap_project):
    s = overlap_project
    root = s["root"]
    g2 = on(root, GARDEN, {"g2.txt": b"x"}, "garden 2")
    pj.switch(str(root), MAIN)
    v = mr.open_request(str(root), GARDEN)
    assert [x["short"] for x in v["versions"]["from"]] == [g2["short"], s["g"]["short"]]


def test_view_versions_capped_at_50(tmp_path):
    root = make_project(tmp_path, {"a.txt": b"0"})
    pj.create_branch(str(root), "long")
    for i in range(53):
        write(root, "a.txt", f"v{i}".encode())
        pj.commit(str(root), f"step {i}")
    pj.switch(str(root), MAIN)
    v = mr.open_request(str(root), "long")
    assert len(v["versions"]["from"]) == 50
    assert v["versions"]["from"][0]["message"] == "step 52"
    assert v["versions"]["into"] == []


def test_overlap_found_and_described(overlap_project):
    s = overlap_project
    v = mr.open_request(str(s["root"]), GARDEN)
    (o,) = v["overlaps"]
    assert o["key"] == s["key"] and o["file"] == "site.dxf"
    assert o["ours"] == {"id": s["hp"], "type": "polyline", "layer": "POOL", "name": ""}
    assert o["theirs"] == {"id": s["hc"], "type": "circle", "layer": "GARDEN", "name": ""}
    assert "POOL" in o["description"] and "GARDEN" in o["description"]
    assert o["description"] == f'Polyline on POOL (this option) overlaps circle on GARDEN (option "{GARDEN}").'
    c = checks(v)
    assert c["on_target"]["ok"] and c["conflicts"]["ok"] and c["open_documents"]["ok"]
    assert not c["overlaps"]["ok"]
    assert v["can_merge"] is False and len(v["needs"]) == 1


def test_acknowledge_overlap_allows_merge(overlap_project):
    s = overlap_project
    mr.open_request(str(s["root"]), GARDEN)
    v = mr.decide(str(s["root"]), "m1", acknowledge=[s["key"]])
    assert v["acknowledged"] == [s["key"]]
    assert all(c["ok"] for c in v["checks"]) and v["can_merge"] is True and v["needs"] == []
    stored = json.loads(req_file(s["root"], "m1").read_text(encoding="utf-8"))
    assert stored["acknowledged"] == [s["key"]]


def test_decide_unknown_overlap_key(overlap_project):
    s = overlap_project
    mr.open_request(str(s["root"]), GARDEN)
    with pytest.raises(ProjectError) as e:
        mr.decide(str(s["root"]), "m1", acknowledge=["overlap:site.dxf#1|2"])
    assert "overlap:site.dxf#1|2" in str(e.value)


def test_open_documents_check(overlap_project, quiet_apps):
    s = overlap_project
    mr.open_request(str(s["root"]), GARDEN)
    mr.decide(str(s["root"]), "m1", acknowledge=[s["key"]])
    quiet_apps.append({"app": "autocad", "path": "site.dxf", "unsaved": True})
    v = mr.view(str(s["root"]), "m1")
    assert checks(v)["open_documents"]["ok"] is False
    assert v["can_merge"] is False and len(v["needs"]) == 1
    with pytest.raises(ProjectError):
        mr.merge(str(s["root"]), "m1")


def _two_sides(tmp_path, ours_fn, theirs_fn, extra_ours=None, extra_theirs=None):
    root = make_project(tmp_path)
    base = (root / "site.dxf").read_bytes()
    pj.create_branch(str(root), GARDEN)
    t, th = edit(base, theirs_fn, skip=100)
    on(root, GARDEN, {"site.dxf": t, **(extra_theirs or {})}, "garden")
    o, oh = edit(base, ours_fn)
    on(root, MAIN, {"site.dxf": o, **(extra_ours or {})}, "pool")
    return root, oh, th


def test_edge_touching_areas_are_not_overlaps(tmp_path):
    root, _, _ = _two_sides(tmp_path, lambda m, d: [square(m, 0, 0, 10, 10, "POOL")],
                            lambda m, d: [square(m, 10, 0, 20, 10, "GARDEN")])
    v = mr.open_request(str(root), GARDEN)
    assert v["overlaps"] == [] and checks(v)["overlaps"]["ok"]


def test_touching_lines_overlap_but_gap_does_not(tmp_path):
    def ours(m, d):
        return [m.add_line((0, 30), (10, 30), dxfattribs={"layer": "POOL"}),
                m.add_line((0, 40), (10, 40), dxfattribs={"layer": "POOL"})]

    def theirs(m, d):
        return [m.add_line((10, 30), (20, 30), dxfattribs={"layer": "GARDEN"}),
                m.add_line((10.5, 40), (20, 40), dxfattribs={"layer": "GARDEN"})]
    root, oh, th = _two_sides(tmp_path, ours, theirs)
    v = mr.open_request(str(root), GARDEN)
    assert [o["key"] for o in v["overlaps"]] == [f"overlap:site.dxf#{oh[0]}|{th[0]}"]
    o = v["overlaps"][0]
    assert o["ours"]["type"] == "line" and o["theirs"]["type"] == "line"


def test_line_crossing_area_overlaps(tmp_path):
    root, oh, th = _two_sides(tmp_path, lambda m, d: [square(m, 50, 0, 60, 10, "POOL")],
                              lambda m, d: [m.add_line((55, -5), (55, 15), dxfattribs={"layer": "GARDEN"})])
    v = mr.open_request(str(root), GARDEN)
    assert [o["key"] for o in v["overlaps"]] == [f"overlap:site.dxf#{oh[0]}|{th[0]}"]


def test_unchanged_objects_never_overlap(tmp_path):
    """Theirs adds a circle on top of the column (unchanged on our side); ours adds something far."""
    root, _, _ = _two_sides(tmp_path, lambda m, d: [square(m, 500, 500, 510, 510, "POOL")],
                            lambda m, d: [m.add_circle((300, 300), 3, dxfattribs={"layer": "GARDEN"})])
    assert mr.open_request(str(root), GARDEN)["overlaps"] == []


def test_moved_object_overlaps_added(tmp_path):
    root = make_project(tmp_path)
    base = (root / "site.dxf").read_bytes()
    col = column_handle(base)
    pj.create_branch(str(root), GARDEN)

    def mv(m, d):
        d.entitydb[col].translate(-295, -295, 0)   # the column moves to (5,5)
    on(root, GARDEN, {"site.dxf": edit(base, mv)[0]}, "garden")
    o, (hp,) = edit(base, lambda m, d: [square(m, 0, 0, 10, 10, "POOL")])
    on(root, MAIN, {"site.dxf": o}, "pool")
    v = mr.open_request(str(root), GARDEN)
    assert [x["key"] for x in v["overlaps"]] == [f"overlap:site.dxf#{hp}|{col}"]
    assert v["overlaps"][0]["theirs"]["layer"] == "A-WALL"


def test_only_files_both_sides_changed(tmp_path):
    root = make_project(tmp_path, {"a.dxf": dxf_base(), "b.dxf": dxf_base()})
    base = (root / "a.dxf").read_bytes()
    pj.create_branch(str(root), GARDEN)
    t, _ = edit(base, lambda m, d: [m.add_circle((5, 5), 2, dxfattribs={"layer": "GARDEN"})], skip=100)
    on(root, GARDEN, {"b.dxf": t}, "garden")
    o, _ = edit(base, lambda m, d: [square(m, 0, 0, 10, 10, "POOL")])
    on(root, MAIN, {"a.dxf": o}, "pool")
    assert mr.open_request(str(root), GARDEN)["overlaps"] == []


def test_overlaps_capped_at_50_and_sorted(tmp_path):
    root, oh, th = _two_sides(
        tmp_path,
        lambda m, d: [square(m, 100, 100, 110, 110, "POOL") for _ in range(8)],
        lambda m, d: [square(m, 105, 105, 115, 115, "GARDEN") for _ in range(8)])
    v = mr.open_request(str(root), GARDEN)
    ov = v["overlaps"]
    assert len(ov) == 50
    order = [(o["file"], o["ours"]["id"], o["theirs"]["id"]) for o in ov]
    assert order == sorted(order)
    assert len({o["key"] for o in ov}) == 50
    for o in ov:
        assert o["key"] == f"overlap:{o['file']}#{o['ours']['id']}|{o['theirs']['id']}"


def test_same_object_change_is_conflict_not_overlap(conflict_project):
    s = conflict_project
    v = mr.open_request(str(s["root"]), GARDEN)
    assert v["overlaps"] == []
    keys = {c["key"] for c in v["plan"]["conflicts"]}
    assert keys == {s["obj_key"], s["file_key"]}
    c = checks(v)
    assert c["conflicts"]["ok"] is False and c["overlaps"]["ok"] is True
    assert v["can_merge"] is False and len(v["needs"]) == 1


# ================================================================== decide

def test_decide_validation(conflict_project):
    s = conflict_project
    root = str(s["root"])
    mr.open_request(root, GARDEN)
    with pytest.raises(ProjectError) as e:
        mr.decide(root, "m1", choices={"bogus.txt": "ours"})
    assert "bogus.txt" in str(e.value)
    with pytest.raises(ProjectError) as e:
        mr.decide(root, "m1", choices={s["obj_key"]: "both"})     # not offered for an object
    assert s["obj_key"] in str(e.value)
    with pytest.raises(ProjectError):
        mr.decide(root, "m1", choices={s["file_key"]: "maybe"})
    assert json.loads(req_file(s["root"], "m1").read_text(encoding="utf-8"))["choices"] == {}


def test_decide_merges_choices(conflict_project):
    s = conflict_project
    root = str(s["root"])
    mr.open_request(root, GARDEN)
    v = mr.decide(root, "m1", choices={s["file_key"]: "theirs"})
    assert v["choices"] == {s["file_key"]: "theirs"} and checks(v)["conflicts"]["ok"] is False
    v = mr.decide(root, "m1", choices={s["obj_key"]: "ours"})
    assert v["choices"] == {s["file_key"]: "theirs", s["obj_key"]: "ours"}
    assert checks(v)["conflicts"]["ok"] is True and v["can_merge"] is True
    v = mr.decide(root, "m1", choices={s["file_key"]: "both"})
    assert v["choices"][s["file_key"]] == "both"
    stored = json.loads(req_file(s["root"], "m1").read_text(encoding="utf-8"))
    assert stored["choices"] == {s["file_key"]: "both", s["obj_key"]: "ours"}


def test_decide_only_open(conflict_project):
    s = conflict_project
    root = str(s["root"])
    mr.open_request(root, GARDEN)
    mr.close(root, "m1")
    with pytest.raises(ProjectError):
        mr.decide(root, "m1", choices={s["file_key"]: "ours"})


def test_unknown_request_id(conflict_project):
    with pytest.raises(ProjectError):
        mr.view(str(conflict_project["root"]), "m9")


# ================================================================== merge

def test_merge_refused_until_can_merge(conflict_project):
    s = conflict_project
    root = str(s["root"])
    v = mr.open_request(root, GARDEN)
    before = pj.log(root, limit=1)[0]["short"]
    with pytest.raises(ProjectError) as e:
        mr.merge(root, "m1")
    for line in v["needs"]:
        assert line in str(e.value)
    assert pj.log(root, limit=1)[0]["short"] == before


def test_merge_result_and_message_default(conflict_project):
    s = conflict_project
    root = str(s["root"])
    mr.open_request(root, GARDEN)
    mr.decide(root, "m1", choices={s["file_key"]: "theirs", s["obj_key"]: "theirs"})
    out = mr.merge(root, "m1")
    assert set(out) >= {"request", "result"}
    res = out["result"]
    assert "commit" in res and "written" in res
    req = out["request"]
    assert req["state"] == "merged" and req["merged_version"] == res["commit"]["short"]
    assert req["plan"] is None and req["overlaps"] == [] and req["checks"] == []
    assert req["can_merge"] is False
    last = pj.log(root, limit=1)[0]
    assert last["short"] == req["merged_version"]
    assert last["message"] == f'Merge request m1: "{GARDEN}" into "{MAIN}"'
    assert (s["root"] / "notes.txt").read_bytes() == b"notes garden"
    stored = json.loads(req_file(s["root"], "m1").read_text(encoding="utf-8"))
    assert stored["state"] == "merged" and stored["merged_version"] == req["merged_version"]
    assert mr.view(root, "m1")["state"] == "merged"


def test_merge_custom_message(overlap_project):
    s = overlap_project
    root = str(s["root"])
    mr.open_request(root, GARDEN)
    mr.decide(root, "m1", acknowledge=[s["key"]])
    mr.merge(root, "m1", message="בריכה וגינה יחד")
    assert pj.log(root, limit=1)[0]["message"] == "בריכה וגינה יחד"


def test_merge_refused_on_wrong_option(overlap_project):
    s = overlap_project
    root = str(s["root"])
    mr.open_request(root, GARDEN)
    mr.decide(root, "m1", acknowledge=[s["key"]])
    pj.switch(root, GARDEN)
    v = mr.view(root, "m1")
    c = checks(v)
    assert c["on_target"]["ok"] is False
    assert c["on_target"]["text"] == "Switch to option 'main' to merge."
    assert v["plan"] is None and isinstance(v.get("plan_note"), str) and v["plan_note"].strip()
    assert v["can_merge"] is False
    assert any("Switch to option 'main' to merge." in n for n in v["needs"])
    with pytest.raises(ProjectError):
        mr.merge(root, "m1")


def test_undo_reopens(overlap_project):
    s = overlap_project
    root = str(s["root"])
    mr.open_request(root, GARDEN)
    mr.decide(root, "m1", acknowledge=[s["key"]])
    mr.merge(root, "m1")
    pj.undo_last_operation(root)
    v = mr.view(root, "m1")
    assert v["state"] == "open"
    assert [r["id"] for r in mr.list_requests(root)] == ["m1"]
    assert v["can_merge"] is True           # the stored decisions are kept


def test_after_merge_everything_included(overlap_project):
    s = overlap_project
    root = str(s["root"])
    mr.open_request(root, GARDEN)
    mr.decide(root, "m1", acknowledge=[s["key"]])
    mr.merge(root, "m1")
    with pytest.raises(ProjectError) as e:
        mr.open_request(root, GARDEN)
    assert f"Everything in '{GARDEN}' is already in 'main'." in str(e.value)


# ================================================================== close / reopen / list

def test_close_and_reopen(overlap_project):
    s = overlap_project
    root = str(s["root"])
    mr.open_request(root, GARDEN)
    v = mr.close(root, "m1")
    assert v["state"] == "closed" and v["closed"] is not None
    datetime.fromisoformat(v["closed"])
    assert v["checks"] == [] and v["overlaps"] == [] and v["plan"] is None and v["can_merge"] is False
    assert v["needs"] == []
    v = mr.reopen(root, "m1")
    assert v["state"] == "open" and len(v["checks"]) == 4


def test_close_merged_refused(overlap_project):
    s = overlap_project
    root = str(s["root"])
    mr.open_request(root, GARDEN)
    mr.decide(root, "m1", acknowledge=[s["key"]])
    mr.merge(root, "m1")
    with pytest.raises(ProjectError):
        mr.close(root, "m1")
    assert mr.view(root, "m1")["state"] == "merged"


def test_list_requests_states(overlap_project):
    s = overlap_project
    root = s["root"]
    pj.create_branch(str(root), "B", from_ref=MAIN)
    on(root, "B", {"b.txt": b"b"}, "b work")
    pj.create_branch(str(root), "C", from_ref=MAIN)
    on(root, "C", {"c.txt": b"c"}, "c work")
    pj.switch(str(root), MAIN)
    mr.open_request(str(root), GARDEN)
    mr.open_request(str(root), "B")
    mr.open_request(str(root), "C")
    mr.close(str(root), "m2")
    mr.decide(str(root), "m1", acknowledge=[s["key"]])
    mr.merge(str(root), "m1")
    assert [r["id"] for r in mr.list_requests(str(root))] == ["m3"]
    every = mr.list_requests(str(root), "all")
    assert [r["id"] for r in every] == ["m3", "m2", "m1"]
    for r in every:
        assert set(r) == {"id", "title", "from", "into", "state", "created", "merged_version"}
    states = {r["id"]: r["state"] for r in every}
    assert states == {"m1": "merged", "m2": "closed", "m3": "open"}
    assert every[2]["merged_version"] == pj.log(str(root), limit=1)[0]["short"]
    assert mr.list_requests(str(root), "open") == mr.list_requests(str(root))


def test_list_requests_empty_project(tmp_path):
    root = make_project(tmp_path)
    assert mr.list_requests(str(root)) == [] and mr.list_requests(str(root), "all") == []


# ================================================================== archive

def test_archive_rules_and_undo(tmp_path):
    root = make_project(tmp_path, {"a.txt": b"a"})
    r = str(root)
    pj.create_branch(r, "idea", switch=False)          # nothing of its own: all in main
    pj.create_branch(r, "work")
    on(root, "work", {"w.txt": b"w"}, "work")
    pj.switch(r, MAIN)
    assert pj.archived_options(r) == []
    with pytest.raises(ProjectError) as e:
        pj.archive_option(r, "work")
    assert "Option 'work' has work that isn't in any other option yet. Merge it first." in str(e.value)
    with pytest.raises(ProjectError):
        pj.archive_option(r, MAIN)
    pj.switch(r, "idea")
    with pytest.raises(ProjectError):
        pj.archive_option(r, "idea")                   # the current option
    pj.switch(r, MAIN)
    out = pj.archive_option(r, "idea")
    assert out == {"option": "idea", "archived": True, "contained_in": MAIN}
    assert pj.archived_options(r) == ["idea"]
    pj.undo_last_operation(r)
    assert pj.archived_options(r) == []
    pj.archive_option(r, "idea")
    back = pj.archive_option(r, "idea", archive=False)
    assert back["option"] == "idea" and back["archived"] is False
    assert pj.archived_options(r) == []
    assert "idea" in [b["name"] if isinstance(b, dict) else b
                      for b in (pj.branches(r).get("options") or pj.branches(r).get("branches") or [])] \
        or "idea" in json.dumps(pj.branches(r), ensure_ascii=False)


def test_archived_sorted_and_contained_in_other_option(tmp_path):
    root = make_project(tmp_path, {"a.txt": b"a"})
    r = str(root)
    pj.create_branch(r, "big")
    on(root, "big", {"b.txt": b"b"}, "big")
    pj.create_branch(r, "small", from_ref="big", switch=False)  # all of it is in "big"
    pj.create_branch(r, "beta", from_ref=MAIN, switch=False)
    pj.switch(r, MAIN)
    out = pj.archive_option(r, "small")
    assert out["contained_in"] == "big" and out["archived"] is True
    pj.archive_option(r, "beta")
    assert pj.archived_options(r) == ["beta", "small"]


# ================================================================== timeline

def opt(tl, name) -> dict:
    return next(o for o in tl["options"] if o["name"] == name)


def test_timeline_option_fields_and_requests(overlap_project):
    s = overlap_project
    root = str(s["root"])
    mr.open_request(root, GARDEN)
    tl = timeline.timeline(root)
    g, m = opt(tl, GARDEN), opt(tl, MAIN)
    assert (g["ahead"], g["behind"]) == (1, 1)
    assert (m["ahead"], m["behind"]) == (0, 0)
    assert g["merged_into"] is None and m["merged_into"] is None
    assert g["archived"] is False and m["archived"] is False
    assert g["requests"] == ["m1"] and m["requests"] == []
    assert tl["requests"] == mr.list_requests(root, "all")
    assert all(v["request"] is None for v in tl["versions"])


def test_timeline_after_merge_and_archive(overlap_project):
    s = overlap_project
    root = str(s["root"])
    mr.open_request(root, GARDEN)
    mr.decide(root, "m1", acknowledge=[s["key"]])
    out = mr.merge(root, "m1")
    tl = timeline.timeline(root)
    g = opt(tl, GARDEN)
    assert g["merged_into"] == MAIN and g["requests"] == [] and g["ahead"] == 0
    assert g["behind"] == 2          # main's "pool" and the merge version
    merged = next(v for v in tl["versions"] if v["short"] == out["request"]["merged_version"])
    assert merged["request"] == "m1"
    assert [v for v in tl["versions"] if v["request"]] == [merged]
    assert tl["requests"][0]["state"] == "merged"
    pj.archive_option(root, GARDEN)
    tl = timeline.timeline(root)
    assert opt(tl, GARDEN)["archived"] is True       # still listed
    assert opt(tl, MAIN)["merged_into"] is None


def test_timeline_fresh_option_is_not_merged(tmp_path):
    """Contract detail (decided while implementing): merged_into needs a combined version, so an
    option just started from main, with no work of its own, is never "merged"."""
    root = make_project(tmp_path, {"a.txt": b"a"})
    pj.create_branch(str(root), "idea", switch=False)
    tl = timeline.timeline(str(root))
    i = opt(tl, "idea")
    assert i["merged_into"] is None and (i["ahead"], i["behind"]) == (0, 0)
    assert tl["requests"] == []


# ================================================================== render_drawing

def pil_open(data: bytes):
    from PIL import Image
    return Image.open(io.BytesIO(data)).convert("RGB")


def colours(img) -> set:
    return {c for _, c in img.getcolors(maxcolors=1 << 24)}


def obj(i, layer, bbox, lines=None, typ="line"):
    return Obj(id=i, type=typ, layer=layer, name="", shape=f"s{i}", bbox=bbox,
               lines=lines if lines is not None else [])


def drawing(objs, layers=()) -> Drawing:
    return Drawing(kind="dxf", units="m", objects={o.id: o for o in objs},
                   layers={la.id: la for la in layers})


def test_render_drawing_ink_default_size_and_margin():
    pytest.importorskip("PIL")
    d = drawing([obj("1", "X", (0, 0, 0, 100, 50, 0), [[(0, 0), (100, 50)]]),
                 obj("2", "X", (0, 0, 0, 100, 50, 0), [[(0, 50), (100, 0)]])])
    img = pil_open(cp.render_drawing(d))
    assert max(img.size) == 800
    cs = colours(img)
    assert cp.INK in cs and cp.BG in cs
    assert cp.INK == (40, 40, 40)
    w, h = img.size
    px = img.load()
    for x in range(w):
        for y in list(range(cp.MARGIN)) + list(range(h - cp.MARGIN, h)):
            assert px[x, y] == cp.BG
    for y in range(h):
        for x in list(range(cp.MARGIN)) + list(range(w - cp.MARGIN, w)):
            assert px[x, y] == cp.BG
    # the frame is all objects: ink spans most of the width
    xs = [x for x in range(w) for y in range(0, h, 4) if px[x, y] == cp.INK]
    assert max(xs) - min(xs) > 0.8 * (w - 2 * cp.MARGIN)


def test_render_drawing_size_argument():
    pytest.importorskip("PIL")
    d = drawing([obj("1", "X", (0, 0, 0, 100, 50, 0), [[(0, 0), (100, 50)]])])
    assert max(pil_open(cp.render_drawing(d, size=400)).size) == 400


def test_render_drawing_dark_layer_colour_kept():
    pytest.importorskip("PIL")
    d = drawing([obj("1", "DARK", (0, 0, 0, 100, 50, 0), [[(0, 0), (100, 50)]])],
                [Layer("L1", "DARK", "#0000c0", True, False)])
    cs = colours(pil_open(cp.render_drawing(d)))
    assert (0, 0, 192) in cs and cp.INK not in cs


@pytest.mark.parametrize("light", ["#ffffff", "#ffff00", "#f0f0f0"])
def test_render_drawing_light_layer_in_ink(light):
    pytest.importorskip("PIL")
    rgb = tuple(int(light[i:i + 2], 16) for i in (1, 3, 5))
    d = drawing([obj("1", "LIGHT", (0, 0, 0, 100, 50, 0), [[(0, 0), (100, 50)]])],
                [Layer("L1", "LIGHT", light, True, False)])
    cs = colours(pil_open(cp.render_drawing(d)))
    assert cp.INK in cs
    if rgb != cp.BG:
        assert rgb not in cs


def test_render_drawing_bbox_only_object():
    pytest.importorskip("PIL")
    d = drawing([obj("1", "X", (0, 0, 0, 100, 60, 0), [], typ="solid")])
    img = pil_open(cp.render_drawing(d))
    assert cp.INK in colours(img)


@pytest.mark.parametrize("objs", [[], [obj("1", "X", None, [])]])
def test_render_drawing_nothing_to_draw(objs):
    pytest.importorskip("PIL")
    with pytest.raises(CompareError) as e:
        cp.render_drawing(drawing(objs))
    assert str(e.value).endswith("There's nothing to draw in this drawing.") or \
        "There's nothing to draw in this drawing." in str(e.value)


def test_render_drawing_real_dxf_layer_colours():
    pytest.importorskip("PIL")
    doc = ezdxf.new("R2010")
    doc.layers.add("BLUE", color=5)       # #0000ff
    msp = doc.modelspace()
    msp.add_line((0, 0), (100, 0), dxfattribs={"layer": "BLUE"})
    msp.add_line((0, 10), (100, 10), dxfattribs={"layer": "0"})   # white layer -> INK
    cs = colours(pil_open(cp.render_drawing(dc.load("dxf", dbytes(doc)))))
    assert (0, 0, 255) in cs and cp.INK in cs and (255, 255, 255) in cs


# ================================================================== version pictures

def png(w: int, h: int) -> bytes:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    raw = b"".join(b"\x00" + b"\x00\x00\x00" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def index_of(root: Path, cid: str) -> list[dict]:
    return json.loads((root / pj.REPO_DIR / "pictures" / cid / "index.json").read_text(encoding="utf-8"))


def test_picture_of_dxf_needs_no_app(tmp_path):
    pytest.importorskip("PIL")
    root = make_project(tmp_path, {"a.txt": b"a"})
    write(root, "plan.dxf", dxf_base())
    saved = pj.commit(str(root), "plan")
    out = vp.capture_for_version(str(root), saved["id"], ["plan.dxf"])
    assert [p["file"] for p in out["pictures"]] == ["plan.dxf"]
    (e,) = index_of(root, saved["id"])
    assert e["file"] == "plan.dxf" and e["source"] == "drawing"
    data = vp.picture_bytes(str(root), saved["short"], "plan.dxf")
    assert data.startswith(b"\x89PNG")
    assert data == cp.render_drawing(dc.load("dxf", dxf_base()), vp.PICTURE_SIZE)


def test_picture_of_open_dxf_is_still_drawn(tmp_path, monkeypatch):
    pytest.importorskip("PIL")
    root = make_project(tmp_path, {"a.txt": b"a"})
    write(root, "plan.dxf", dxf_base())
    saved = pj.commit(str(root), "plan")
    calls = []
    monkeypatch.setattr(apps_sync, "open_documents", lambda r: {"documents": [
        {"app": "autocad", "path": "plan.dxf", "unsaved": False}], "skipped": []})
    monkeypatch.setattr(autocad, "IS_WIN", True)
    monkeypatch.setattr(autocad, "info", lambda: {"path": str(root / "plan.dxf")})
    monkeypatch.setattr(autocad, "capture", lambda *a, **k: calls.append("capture") or png(8, 6))
    vp.capture_for_version(str(root), saved["id"], ["plan.dxf"])
    (e,) = index_of(root, saved["id"])
    assert e["source"] == "drawing" and calls == []


def test_picture_of_unreadable_file_falls_back_to_app(tmp_path, monkeypatch):
    root = make_project(tmp_path, {"a.txt": b"a"})
    write(root, "board.ai", b"ai v2")
    saved = pj.commit(str(root), "board")
    full = str(root / "board.ai")
    monkeypatch.setattr(apps_sync, "open_documents", lambda r: {"documents": [
        {"app": "illustrator", "path": "board.ai", "unsaved": False}], "skipped": []})
    monkeypatch.setattr(adobe, "info", lambda app: {"path": full})
    monkeypatch.setattr(adobe, "capture", lambda app, *a, **k: (png(8, 6), {}))
    out = vp.capture_for_version(str(root), saved["id"], ["board.ai"])
    assert [p["file"] for p in out["pictures"]] == ["board.ai"]
    (e,) = index_of(root, saved["id"])
    assert e["source"] == "app" and e["app"] == "illustrator"


def test_unreadable_dxf_not_open_is_skipped(tmp_path):
    root = make_project(tmp_path, {"a.txt": b"a"})
    write(root, "broken.dxf", b"0\nSECTION\nnonsense")
    saved = pj.commit(str(root), "broken")
    out = vp.capture_for_version(str(root), saved["id"], ["broken.dxf"])
    assert out["pictures"] == [] and [s["file"] for s in out["skipped"]] == ["broken.dxf"]


def test_picture_of_rhino_file(tmp_path):
    pytest.importorskip("PIL")
    r = pytest.importorskip("rhino3dm")
    f = r.File3dm()
    f.Objects.AddLine(r.Point3d(0, 0, 0), r.Point3d(10, 5, 0))
    p = tmp_path / "m.3dm"
    assert f.Write(str(p), 7)
    root = make_project(tmp_path, {"a.txt": b"a"})
    write(root, "model.3dm", p.read_bytes())
    saved = pj.commit(str(root), "model")
    out = vp.capture_for_version(str(root), saved["id"], ["model.3dm"])
    assert [x["file"] for x in out["pictures"]] == ["model.3dm"]
    assert index_of(root, saved["id"])[0]["source"] == "drawing"


# ================================================================== server tools

def run(coro):
    return asyncio.run(coro)


def tools() -> dict:
    return {t.name: t for t in run(server.mcp.list_tools())}


def meta_of(t) -> dict:
    d = t.model_dump(by_alias=True)
    return d.get("_meta") or d.get("meta") or {}


def schema_text(t) -> str:
    d = t.model_dump(by_alias=True)
    return json.dumps(d.get("inputSchema") or d.get("parameters") or d, ensure_ascii=False)


needs_apps = pytest.mark.skipif(server.apps is None, reason="MCP Apps not in this SDK")


@needs_apps
@pytest.mark.parametrize("name", ["project_save", "project_versions", "project_combine",
                                  "project_timeline"])
def test_tools_bound_to_timeline(name):
    ui = meta_of(tools()[name]).get("ui") or {}
    assert ui.get("resourceUri") == UI


@needs_apps
def test_combine_visible_to_model_and_app():
    ui = meta_of(tools()["project_combine"]).get("ui") or {}
    assert sorted(ui.get("visibility") or []) == ["app", "model"]


def test_combine_actions_in_schema():
    text = schema_text(tools()["project_combine"])
    for a in ("plan", "apply", "open_request", "request", "list_requests", "decide", "merge",
              "close_request", "reopen_request"):
        assert f'"{a}"' in text, a


def test_versions_archive_actions_in_schema():
    text = schema_text(tools()["project_versions"])
    assert '"archive_option"' in text and '"unarchive_option"' in text


def test_versions_tool_archives(tmp_path):
    root = make_project(tmp_path, {"a.txt": b"a"})
    pj.create_branch(str(root), "idea", switch=False)
    out = server.project_versions(str(root), "archive_option", name="idea")
    assert out["archived"] is True and out["option"] == "idea"
    assert pj.archived_options(str(root)) == ["idea"]
    out = server.project_versions(str(root), "unarchive_option", name="idea")
    assert out["archived"] is False and pj.archived_options(str(root)) == []


def test_versions_tool_archive_needs_name(tmp_path):
    root = make_project(tmp_path, {"a.txt": b"a"})
    with pytest.raises(BridgeError):
        server.project_versions(str(root), "archive_option")


def _id_kwargs(rid: str) -> dict:
    """The contract doesn't name the parameter for the request id; use a dedicated one if the
    tool has it, else plan_id."""
    params = inspect.signature(server.project_combine).parameters
    for k in ("request_id", "request", "id"):
        if k in params:
            return {k: rid}
    return {"plan_id": rid}


def test_combine_tool_request_flow(overlap_project):
    s = overlap_project
    root = str(s["root"])
    v = server.project_combine(root, action="open_request", source=GARDEN)
    assert v["id"] == "m1"
    listed = server.project_combine(root, action="list_requests")
    assert "m1" in json.dumps(listed, ensure_ascii=False)
    v = server.project_combine(root, action="request", **_id_kwargs("m1"))
    assert v["id"] == "m1" and [c["key"] for c in v["checks"]] == CHECK_KEYS
    params = inspect.signature(server.project_combine).parameters
    assert "acknowledge" in params
    v = server.project_combine(root, action="decide", acknowledge=[s["key"]], **_id_kwargs("m1"))
    assert v["can_merge"] is True
    out = server.project_combine(root, action="merge", **_id_kwargs("m1"))
    assert out["request"]["state"] == "merged"
    v = server.project_combine(root, action="request", **_id_kwargs("m1"))
    assert v["state"] == "merged"


def test_combine_tool_close_reopen(overlap_project):
    root = str(overlap_project["root"])
    server.project_combine(root, action="open_request", source=GARDEN)
    assert server.project_combine(root, action="close_request", **_id_kwargs("m1"))["state"] == "closed"
    assert server.project_combine(root, action="reopen_request", **_id_kwargs("m1"))["state"] == "open"


def test_combine_tool_merge_refused_with_unsaved(overlap_project, quiet_apps):
    s = overlap_project
    root = str(s["root"])
    server.project_combine(root, action="open_request", source=GARDEN)
    mr.decide(root, "m1", acknowledge=[s["key"]])
    quiet_apps.append({"app": "autocad", "path": "site.dxf", "unsaved": True})
    before = pj.log(root, limit=1)[0]["short"]
    with pytest.raises(BridgeError):
        server.project_combine(root, action="merge", **_id_kwargs("m1"))
    assert pj.log(root, limit=1)[0]["short"] == before


def test_combine_tool_merge_blocked_in_read_only(overlap_project, monkeypatch):
    s = overlap_project
    root = str(s["root"])
    mr.open_request(root, GARDEN)
    mr.decide(root, "m1", acknowledge=[s["key"]])
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError):
        server.project_combine(root, action="merge", **_id_kwargs("m1"))
    assert mr.view(root, "m1")["state"] == "open"


# ================================================================== guide

def test_core_guide_lines():
    text = (ROOT / "server" / "src" / "arch_apps_mcp" / "guides" / "core.md").read_text(encoding="utf-8")
    assert "The timeline opens by itself" in text
    assert "מיזוג" in text and "בקשת מיזוג" in text
    for a in ('action="open_request"', 'action="decide"', 'action="merge"', "acknowledge"):
        assert a in text
    assert re.search(r"Merge button may merge by itself", text)
