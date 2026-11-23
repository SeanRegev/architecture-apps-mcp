"""Tests for merge requests (merge_requests.py, Phase 6a), on real temporary projects with real
small DXF and Rhino drawings (ezdxf / rhino3dm) and the real combine + drawing_merge.

A project "וילה" with a DXF plan: main (the option the merge goes INTO, "ours") and option
"בריכה" (pool, "theirs") both change the plan after the first version."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from arch_apps_mcp import apps_sync, combine, drawing_compare, dwg_copies, merge_requests as mr
from arch_apps_mcp import project as pj
from arch_apps_mcp import server, timeline, util
from arch_apps_mcp.project import ProjectError
from arch_apps_mcp.util import BridgeError

ezdxf = pytest.importorskip("ezdxf")

POOL = "בריכה"
GARDEN = "גינה"
PLAN = "תכנית.dxf"


@pytest.fixture(autouse=True)
def no_apps(monkeypatch, tmp_path):
    monkeypatch.setattr(apps_sync, "unsaved_documents", lambda root, files=None: [])
    monkeypatch.setattr(apps_sync, "reload_documents",
                        lambda root, files: {"reloaded": [], "closed": [], "failed": [],
                                             "skipped": []})
    monkeypatch.setattr(util, "HOME", tmp_path / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_READ_ONLY", raising=False)


# ------------------------------------------------------------------ drawing helpers

def edit(root: Path, fn, name: str = PLAN) -> None:
    d = ezdxf.readfile(root / name)
    fn(d)
    d.saveas(root / name)


def rect(x0, y0, x1, y1, layer):
    def fn(d):
        if layer not in d.layers:
            d.layers.add(layer)
        d.modelspace().add_lwpolyline([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], close=True,
                                      dxfattribs={"layer": layer})
    return fn


def line(a, b, layer):
    def fn(d):
        if layer not in d.layers:
            d.layers.add(layer)
        d.modelspace().add_line(a, b, dxfattribs={"layer": layer})
    return fn


def both(*fns):
    def fn(d):
        for f in fns:
            f(d)
    return fn


def new_project(tmp_path: Path) -> tuple[Path, str]:
    root = tmp_path / "וילה"
    root.mkdir()
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 6
    doc.layers.add("WALL")
    wall = doc.modelspace().add_line((0, 0), (1000, 0), dxfattribs={"layer": "WALL"})
    doc.saveas(root / PLAN)
    (root / "notes.txt").write_text("n0", encoding="utf-8")
    pj.init(str(root), "וילה")
    pj.commit(str(root), "גרסה ראשונה")
    return root, wall.dxf.handle


def sides(root: Path, ours=None, theirs=None, option: str = POOL) -> None:
    """Option `option` gets `theirs`, then main gets `ours` (main is current afterwards)."""
    if not pj.find_project(str(root)):  # pragma: no cover
        raise AssertionError
    if option not in [b["name"] for b in pj.branches(str(root))["branches"]]:
        pj.create_branch(str(root), option)
    else:
        pj.switch(str(root), option)
    if theirs:
        edit(root, theirs)
        pj.commit(str(root), f"{option} work")
    pj.switch(str(root), "main")
    if ours:
        edit(root, ours)
        pj.commit(str(root), "main work")


@pytest.fixture
def proj(tmp_path):
    root, _ = new_project(tmp_path)
    return root


@pytest.fixture
def overlapping(tmp_path):
    """Both sides add a rectangle; the two overlap in the plan (they get the same DXF handle)."""
    root, _ = new_project(tmp_path)
    sides(root, ours=rect(50, 50, 150, 150, "GARDEN"), theirs=rect(0, 0, 100, 100, "POOL"))
    return root


# ------------------------------------------------------------------ opening and viewing

def test_open_request_view(overlapping, monkeypatch):
    monkeypatch.setattr(pj, "_full_name", lambda: "נועם אשכנזי")
    v = mr.open_request(str(overlapping / PLAN), POOL)
    assert v["id"] == "m1" and v["state"] == "open"
    assert v["from"] == POOL and v["into"] == "main"
    assert v["title"] == f'Merge "{POOL}" into "main"'
    assert v["author"] == "נועם אשכנזי" and v["created"] and v["closed"] is None
    assert v["merged_version"] is None and v["choices"] == {} and v["acknowledged"] == []
    assert [x["message"] for x in v["versions"]["from"]] == [f"{POOL} work"]
    assert [x["message"] for x in v["versions"]["into"]] == ["main work"]
    assert set(v["versions"]["from"][0]) == {"short", "message", "date", "author"}
    assert v["plan"]["into"] == "main" and v["plan"]["from"]["name"] == POOL
    assert v["plan_note"] is None
    assert [c["key"] for c in v["checks"]] == ["on_target", "conflicts", "overlaps",
                                               "open_documents"]
    assert [c["ok"] for c in v["checks"]] == [True, True, False, True]
    assert v["can_merge"] is False and len(v["needs"]) == 1
    assert "overlaps in the plan" in v["needs"][0]
    assert not any(k.startswith("_") for k in v)
    json.dumps(v)
    stored = json.loads((overlapping / ".archgit" / "requests" / "m1.json").read_text("utf-8"))
    assert stored["from"] == POOL and stored["state"] == "open"


def test_overlap_entry(overlapping):
    v = mr.open_request(str(overlapping), POOL)
    assert len(v["overlaps"]) == 1 and v["overlaps_more"] == 0 and v["overlaps_unchecked"] == []
    o = v["overlaps"][0]
    assert o["file"] == PLAN
    # both sides added a rectangle from the same handle seed: same handle, two objects
    assert o["ours"]["id"] == o["theirs"]["id"]
    assert o["key"] == f"overlap:{PLAN}#{o['ours']['id']}|{o['theirs']['id']}~theirs"
    assert o["ours"] == {"id": o["ours"]["id"], "type": "polyline", "layer": "GARDEN", "name": ""}
    assert o["theirs"]["layer"] == "POOL" and o["theirs"]["type"] == "polyline"
    assert o["description"] == ('Polyline on GARDEN (this option) overlaps polyline on POOL '
                                f'(option "{POOL}").')


def test_title_and_duplicate_open(overlapping):
    a = mr.open_request(str(overlapping), POOL, title="  הבריכה   לתכנית ")
    assert a["title"] == "הבריכה לתכנית"
    b = mr.open_request(str(overlapping), POOL.upper())  # same option (any case): same request
    assert b["id"] == "m1"
    assert [r["id"] for r in mr.list_requests(str(overlapping))] == ["m1"]


def test_open_refusals(proj):
    with pytest.raises(ProjectError, match="you're on already"):
        mr.open_request(str(proj), "main")
    with pytest.raises(ProjectError, match="no option called 'nope'"):
        mr.open_request(str(proj), "nope")
    with pytest.raises(ProjectError, match="Say which option"):
        mr.open_request(str(proj), "  ")
    pj.create_branch(str(proj), POOL, switch=False)
    with pytest.raises(ProjectError, match=f"Everything in '{POOL}' is already in 'main'"):
        mr.open_request(str(proj), POOL)


def test_open_without_versions(tmp_path):
    root = tmp_path / "ריק"
    root.mkdir()
    pj.init(str(root), "ריק")
    with pytest.raises(ProjectError, match="no saved versions"):
        mr.open_request(str(root), POOL)


def test_unknown_or_bad_ids(overlapping):
    for bad in ("m9", "../m1", "x", "", "m0"):
        with pytest.raises(ProjectError, match="no merge request"):
            mr.view(str(overlapping), bad)
    mr.open_request(str(overlapping), POOL)
    assert mr.view(str(overlapping), " M1 ")["id"] == "m1"


# ------------------------------------------------------------------ overlap rules

def test_touching_lines_overlap_within_tol(proj):
    sides(proj, ours=line((0, 200), (100, 200), "A"), theirs=line((100, 200), (200, 200), "B"))
    v = mr.open_request(str(proj), POOL)
    assert len(v["overlaps"]) == 1
    assert v["overlaps"][0]["ours"]["type"] == "line"


def test_lines_with_a_gap_dont_overlap(proj):
    sides(proj, ours=line((0, 200), (100, 200), "A"), theirs=line((101, 200), (200, 200), "B"))
    assert mr.open_request(str(proj), POOL)["overlaps"] == []


def test_rectangles_sharing_an_edge_dont_overlap(proj):
    sides(proj, ours=rect(0, 0, 100, 100, "A"), theirs=rect(100, 0, 200, 100, "B"))
    v = mr.open_request(str(proj), POOL)
    assert v["overlaps"] == [] and v["checks"][2] == {
        "key": "overlaps", "ok": True, "text": "No new objects overlap in the plan."}


def test_changed_object_overlaps_new_one(tmp_path):
    root, wall = new_project(tmp_path)

    def move_wall(d):
        d.entitydb[wall].translate(0, 50, 0)

    sides(root, ours=move_wall, theirs=rect(400, 40, 500, 60, "POOL"))
    v = mr.open_request(str(root), POOL)
    assert len(v["overlaps"]) == 1
    assert v["overlaps"][0]["ours"]["id"] == wall and v["overlaps"][0]["ours"]["layer"] == "WALL"


def test_same_object_changed_is_a_conflict_not_an_overlap(tmp_path):
    root, wall = new_project(tmp_path)

    def move(dy):
        def fn(d):
            d.entitydb[wall].translate(0, dy, 0)
        return fn

    sides(root, ours=move(10), theirs=move(20))
    v = mr.open_request(str(root), POOL)
    assert v["overlaps"] == []
    assert [c["key"] for c in v["plan"]["conflicts"]] == [f"{PLAN}#{wall}"] or \
        v["plan"]["conflicts"][0]["file"] == PLAN
    conf = v["checks"][1]
    assert conf["ok"] is False and "1 of 1 thing is still to decide" in conf["text"]
    assert v["can_merge"] is False and v["needs"] == [conf["text"]]


def test_many_overlaps_are_cut(proj):
    ours = both(*[rect(i * 10, 0, i * 10 + 200, 100, "A") for i in range(8)])
    theirs = both(*[rect(i * 10 + 5, 50, i * 10 + 205, 150, "B") for i in range(8)])
    sides(proj, ours=ours, theirs=theirs)
    v = mr.open_request(str(proj), POOL)
    assert len(v["overlaps"]) == 50 and v["overlaps_more"] == 14
    keys = [(o["ours"]["id"], o["theirs"]["id"]) for o in v["overlaps"]]
    assert keys == sorted(keys)


def test_only_files_both_sides_changed(proj):
    (proj / "other.dxf").write_bytes((proj / PLAN).read_bytes())
    pj.commit(str(proj), "second drawing")
    pj.create_branch(str(proj), POOL)
    edit(proj, rect(0, 0, 100, 100, "POOL"), "other.dxf")
    pj.commit(str(proj), "pool elsewhere")
    pj.switch(str(proj), "main")
    edit(proj, rect(0, 0, 100, 100, "GARDEN"))
    pj.commit(str(proj), "garden")
    assert mr.open_request(str(proj), POOL)["overlaps"] == []


def test_dwg_through_hidden_copies(tmp_path, monkeypatch):
    root = tmp_path / "dwg"
    root.mkdir()
    copies: dict[str, bytes] = {}

    def save(data: bytes, dxf_fn, msg: str):
        (root / "plan.dwg").write_bytes(data)
        doc = ezdxf.new("R2018")
        doc.modelspace().add_line((0, 0), (1000, 0))
        if dxf_fn:
            dxf_fn(doc)
        import io
        s = io.StringIO()
        doc.write(s)
        out = pj.commit(str(root), msg) if pj.find_project(str(root)) else None
        with pj._open(str(root)) as p:
            sha = p.commit_files(p.head())["plan.dwg"]
        copies[sha] = s.getvalue().encode("utf-8")
        return out

    (root / "plan.dwg").write_bytes(b"dwg v0")
    pj.init(str(root), "dwg")
    save(b"dwg v0", None, "first")
    pj.create_branch(str(root), POOL)
    save(b"dwg pool", rect(0, 0, 100, 100, "POOL"), "pool")
    pj.switch(str(root), "main")
    save(b"dwg garden", rect(50, 50, 150, 150, "GARDEN"), "garden")
    monkeypatch.setattr(dwg_copies, "dxf_for", lambda r, sha: copies.get(sha))
    v = mr.open_request(str(root), POOL)
    assert len(v["overlaps"]) == 1 and v["overlaps"][0]["file"] == "plan.dwg"
    # without copies the drawing can't be checked: listed, never an error
    monkeypatch.setattr(dwg_copies, "dxf_for", lambda r, sha: None)
    v = mr.view(str(root), "m1")
    assert v["overlaps"] == [] and v["overlaps_unchecked"] == ["plan.dwg"]


def test_rhino_overlap(tmp_path):
    r3 = pytest.importorskip("rhino3dm")
    root = tmp_path / "rhino"
    root.mkdir()
    layer = uuid.uuid4()
    base_id = uuid.uuid4()

    def write(extra):
        f = r3.File3dm()
        la = r3.Layer()
        la.Name = "Walls"
        la.Id = layer
        f.Layers.Add(la)
        for oid, pts in [(base_id, [(0, 0), (1000, 0)]), *extra]:
            at = r3.ObjectAttributes()
            at.LayerIndex = 0
            at.Id = oid
            pl = r3.Polyline([r3.Point3d(x, y, 0) for x, y in pts])
            f.Objects.AddPolyline(pl, at)
        p = root / "model.3dm"
        if p.exists():
            p.unlink()
        assert f.Write(str(p), 7)

    def sq(x0, y0, x1, y1):
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]

    a, b = uuid.uuid4(), uuid.uuid4()
    write([])
    pj.init(str(root), "rhino")
    pj.commit(str(root), "first")
    pj.create_branch(str(root), GARDEN)
    write([(a, sq(0, 100, 100, 200))])
    pj.commit(str(root), "garden")
    pj.switch(str(root), "main")
    write([(b, sq(50, 150, 150, 250))])
    pj.commit(str(root), "pool")
    v = mr.open_request(str(root), GARDEN)
    assert [(o["ours"]["id"], o["theirs"]["id"]) for o in v["overlaps"]] == [(str(b), str(a))]


# ------------------------------------------------------------------ deciding and merging

def test_decide_acknowledge_and_merge(overlapping):
    v = mr.open_request(str(overlapping), POOL)
    key = v["overlaps"][0]["key"]
    with pytest.raises(ProjectError, match="aren't overlaps"):
        mr.decide(str(overlapping), "m1", acknowledge=["overlap:nope"])
    with pytest.raises(ProjectError, match="can't be merged yet"):
        mr.merge(str(overlapping), "m1")
    v = mr.decide(str(overlapping), "m1", acknowledge=[key, " "])
    assert v["acknowledged"] == [key] and v["can_merge"] is True and v["needs"] == []
    assert v["checks"][2]["text"] == "The overlap was looked at."
    done = mr.merge(str(overlapping), "m1")
    req, res = done["request"], done["result"]
    assert req["state"] == "merged" and req["merged_version"] == res["commit"]["short"]
    assert res["commit"]["message"] == f'Merge request m1: "{POOL}" into "main"'
    assert req["plan"] is None and req["checks"] == [] and req["can_merge"] is False
    got = ezdxf.readfile(overlapping / PLAN)
    layers = sorted(e.dxf.layer for e in got.modelspace())
    assert layers == ["GARDEN", "POOL", "WALL"]
    assert pj.status(str(overlapping))["clean"]
    json.dumps(done)
    with pytest.raises(ProjectError, match="is merged"):
        mr.merge(str(overlapping), "m1")
    with pytest.raises(ProjectError, match="already merged"):
        mr.close(str(overlapping), "m1")
    with pytest.raises(ProjectError, match="already merged"):
        mr.reopen(str(overlapping), "m1")
    # the merged option can't get a new request (everything is in main)
    with pytest.raises(ProjectError, match="already in"):
        mr.open_request(str(overlapping), POOL)


def test_choices_validated_and_used(tmp_path):
    root, wall = new_project(tmp_path)

    def move(dy):
        def fn(d):
            d.entitydb[wall].translate(0, dy, 0)
        return fn

    sides(root, ours=move(10), theirs=move(20))
    v = mr.open_request(str(root), POOL)
    key = v["plan"]["conflicts"][0]["key"]
    with pytest.raises(ProjectError, match="aren't things to decide"):
        mr.decide(str(root), "m1", choices={"nope": "ours"})
    with pytest.raises(ProjectError, match="Choose ours / theirs"):
        mr.decide(str(root), "m1", choices={key: "both"})
    v = mr.decide(str(root), "m1", choices={key: " Theirs "})
    assert v["choices"] == {key: "theirs"} and v["can_merge"] is True
    assert v["checks"][1]["text"] == "The one thing to decide is decided."
    mr.merge(str(root), "m1", message="הבריכה נכנסה")
    got = ezdxf.readfile(root / PLAN)
    assert got.entitydb[wall].dxf.start.y == pytest.approx(20)
    assert pj.log(str(root), 1)[0]["message"] == "הבריכה נכנסה"


def test_merge_on_the_wrong_option_refused(overlapping):
    v = mr.open_request(str(overlapping), POOL)
    pj.switch(str(overlapping), POOL)
    v = mr.view(str(overlapping), "m1")
    assert v["plan"] is None and "switch to it" in v["plan_note"]
    assert v["checks"][0] == {"key": "on_target", "ok": False,
                              "text": "Switch to option 'main' to merge."}
    assert v["checks"][1]["ok"] is False
    assert v["needs"][0] == "Switch to option 'main' to merge."
    # acknowledging works from any option, deciding needs the plan
    v = mr.decide(str(overlapping), "m1", acknowledge=[v["overlaps"][0]["key"]])
    assert v["checks"][2]["ok"] is True
    with pytest.raises(ProjectError, match="switch to it"):
        mr.decide(str(overlapping), "m1", choices={"x": "ours"})
    with pytest.raises(ProjectError, match="Switch to option 'main'"):
        mr.merge(str(overlapping), "m1")


def test_undo_reopens_the_request(overlapping):
    v = mr.open_request(str(overlapping), POOL)
    mr.decide(str(overlapping), "m1", acknowledge=[v["overlaps"][0]["key"]])
    before = (overlapping / PLAN).read_bytes()
    mr.merge(str(overlapping), "m1")
    assert timeline.timeline(str(overlapping))["requests"][0]["state"] == "merged"
    pj.undo_last_operation(str(overlapping))
    assert (overlapping / PLAN).read_bytes() == before
    v = mr.view(str(overlapping), "m1")
    assert v["state"] == "open" and v["merged_version"] is None and v["can_merge"] is True
    assert mr.list_requests(str(overlapping))[0]["state"] == "open"
    t = timeline.timeline(str(overlapping))
    assert t["requests"][0]["state"] == "open"
    assert all(x["request"] is None for x in t["versions"])
    # and it can be merged again
    assert mr.merge(str(overlapping), "m1")["request"]["state"] == "merged"


def test_merge_with_put_aside(overlapping):
    v = mr.open_request(str(overlapping), POOL)
    mr.decide(str(overlapping), "m1", acknowledge=[v["overlaps"][0]["key"]])
    edit(overlapping, line((0, 900), (10, 900), "X"))  # unsaved work in the drawing
    with pytest.raises(ProjectError, match="aren't saved in a version"):
        mr.merge(str(overlapping), "m1")
    done = mr.merge(str(overlapping), "m1", put_aside=True)
    assert done["result"]["put_aside"]["files"] == [PLAN]


def test_open_documents_check(overlapping, monkeypatch):
    monkeypatch.setattr(apps_sync, "unsaved_documents",
                        lambda root, files=None: [{"app": "autocad", "path": PLAN}])
    v = mr.open_request(str(overlapping), POOL)
    assert v["checks"][3] == {"key": "open_documents", "ok": False,
                              "text": f"Save these in their app first: {PLAN} (autocad)."}

    def broken(root, files=None):
        raise RuntimeError("no app")

    monkeypatch.setattr(apps_sync, "unsaved_documents", broken)
    assert mr.view(str(overlapping), "m1")["checks"][3]["ok"] is True


def test_source_option_deleted(overlapping):
    mr.open_request(str(overlapping), POOL)
    pj.delete_branch(str(overlapping), POOL)
    v = mr.view(str(overlapping), "m1")
    assert v["plan"] is None and v["plan_note"] and v["overlaps"] == []
    assert v["versions"]["from"] == [] and v["can_merge"] is False


def test_already_included_after_a_direct_combine(overlapping):
    mr.open_request(str(overlapping), POOL)
    plan = combine.plan(str(overlapping), POOL)
    combine.apply(str(overlapping), plan["token"])
    v = mr.view(str(overlapping), "m1")
    assert v["plan"]["already_included"] is True
    assert v["can_merge"] is False and "close this request" in v["needs"][-1]


# ------------------------------------------------------------------ close, reopen, list

def test_close_and_reopen(overlapping):
    mr.open_request(str(overlapping), POOL)
    v = mr.close(str(overlapping), "m1")
    assert v["state"] == "closed" and v["closed"] and v["checks"] == [] and v["plan"] is None
    assert v["overlaps"] == [] and v["needs"] == []
    assert mr.close(str(overlapping), "m1")["state"] == "closed"
    with pytest.raises(ProjectError, match="is closed"):
        mr.decide(str(overlapping), "m1", acknowledge=[])
    assert mr.list_requests(str(overlapping)) == []
    # a new request can be opened meanwhile; then the old one can't be reopened next to it
    assert mr.open_request(str(overlapping), POOL)["id"] == "m2"
    with pytest.raises(ProjectError, match="m2 is already open"):
        mr.reopen(str(overlapping), "m1")
    mr.close(str(overlapping), "m2")
    v = mr.reopen(str(overlapping), "m1")
    assert v["state"] == "open" and v["closed"] is None
    assert mr.reopen(str(overlapping), "m1")["state"] == "open"


def test_list_requests(overlapping):
    sides(overlapping, theirs=rect(500, 500, 600, 600, "G"), option=GARDEN)
    mr.open_request(str(overlapping), POOL)
    mr.open_request(str(overlapping), GARDEN)
    mr.close(str(overlapping), "m1")
    assert [r["id"] for r in mr.list_requests(str(overlapping))] == ["m2"]
    allr = mr.list_requests(str(overlapping), "all")
    assert [r["id"] for r in allr] == ["m2", "m1"]
    assert set(allr[0]) == {"id", "title", "from", "into", "state", "created", "merged_version"}
    assert [r["id"] for r in mr.list_requests(str(overlapping), "Closed")] == ["m1"]
    assert mr.list_requests(str(overlapping), "merged") == []
    with pytest.raises(ProjectError, match="Unknown state"):
        mr.list_requests(str(overlapping), "done")
    # a broken file in the store is skipped
    (overlapping / ".archgit" / "requests" / "m7.json").write_text("{", encoding="utf-8")
    (overlapping / ".archgit" / "requests" / "notes.json").write_text("{}", encoding="utf-8")
    assert len(mr.list_requests(str(overlapping), "all")) == 2


def test_ids_never_reused(overlapping):
    mr.open_request(str(overlapping), POOL)
    mr.close(str(overlapping), "m1")
    assert mr.open_request(str(overlapping), POOL)["id"] == "m2"


# ------------------------------------------------------------------ the MCP tool

def call(action, **kw):
    return server.project_combine(kw.pop("path"), action=action, **kw)


def test_tool_actions_end_to_end(overlapping):
    p = str(overlapping)
    v = call("open_request", path=p, source=POOL, title="בריכה לתוך הראשי")
    assert v["id"] == "m1" and v["title"] == "בריכה לתוך הראשי"
    assert call("request", path=p, id="m1")["id"] == "m1"
    assert call("list_requests", path=p) == {"requests": mr.list_requests(p)}
    assert len(call("list_requests", path=p, source="all")["requests"]) == 1
    key = v["overlaps"][0]["key"]
    v = call("decide", path=p, id="m1", acknowledge=[key])
    assert v["can_merge"] is True
    done = call("merge", path=p, id="m1")
    assert done["request"]["state"] == "merged" and done["result"]["commit"]["short"]
    assert "apps" in done["result"]
    server.project_versions(p, "undo_last")
    assert call("request", path=p, id="m1")["state"] == "open"
    assert call("close_request", path=p, id="m1")["state"] == "closed"
    assert call("reopen_request", path=p, id="m1")["state"] == "open"
    log = (util.HOME / "logs" / "activity.log").read_text(encoding="utf-8")
    assert "merge_request" in log


def test_tool_argument_errors(overlapping):
    p = str(overlapping)
    with pytest.raises(BridgeError, match="Say which option to merge"):
        call("open_request", path=p)
    for action in ("request", "decide", "merge", "close_request", "reopen_request"):
        with pytest.raises(BridgeError, match=f"{action} needs id"):
            call(action, path=p)
    with pytest.raises(BridgeError, match="Unknown action"):
        call("rebase", path=p)


def test_tool_merge_refuses_unsaved_open_documents(overlapping, monkeypatch):
    p = str(overlapping)
    v = call("open_request", path=p, source=POOL)
    call("decide", path=p, id="m1", acknowledge=[v["overlaps"][0]["key"]])
    monkeypatch.setattr(apps_sync, "unsaved_documents",
                        lambda root, files=None: [{"app": "autocad", "path": PLAN}])
    with pytest.raises(BridgeError, match="unsaved changes"):
        call("merge", path=p, id="m1")
    assert mr.view(p, "m1")["state"] == "open"


def test_tool_blocked_in_read_only_mode(overlapping, monkeypatch):
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "true")
    with pytest.raises(BridgeError, match="read-only"):
        call("open_request", path=str(overlapping), source=POOL)
    assert mr.list_requests(str(overlapping)) == []
