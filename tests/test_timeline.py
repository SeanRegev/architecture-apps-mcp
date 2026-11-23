"""Tests for the timeline data (timeline.py), on real temporary projects."""
from __future__ import annotations

import datetime as dt
import json
import time
from pathlib import Path

import pytest

from arch_apps_mcp import apps_sync, autocad, project, rhino, storage_thin, timeline
from arch_apps_mcp import version_pictures as vp
from arch_apps_mcp.project import ProjectError

from test_version_pictures import png


@pytest.fixture
def proj(tmp_path):
    d = tmp_path / "villa"
    d.mkdir()
    (d / "plan.dwg").write_bytes(b"dwg-0")
    project.init(str(d), "Villa")
    return d


class Clock:
    """time.time() under the test's control: every call moves on one second (stable order)."""

    def __init__(self, t: float):
        self.t = t

    def __call__(self) -> float:
        self.t += 1
        return self.t


@pytest.fixture
def clock(monkeypatch):
    c = Clock(dt.datetime(2026, 6, 1, 12, 0).timestamp())
    monkeypatch.setattr(time, "time", c)
    return c


def save(d: Path, data: bytes, msg: str, name: str = "plan.dwg", **kw) -> dict:
    (d / name).write_bytes(data)
    return project.commit(str(d), msg, **kw)


def by_short(t: dict) -> dict:
    return {v["short"]: v for v in t["versions"]}


# ------------------------------------------------------------------ empty and simple

def test_no_versions_yet(proj):
    (proj / "notes.txt").write_text("x")
    t = timeline.timeline(str(proj / "plan.dwg"))
    assert t["project"] == "Villa" and t["root"] == str(proj.resolve()) and t["option"] == "main"
    assert t["options"] == [{"name": "main", "head": None, "current": True, "lane": 0,
                             "included": False, "ahead": 0, "behind": 0, "merged_into": None, "archived": False, "requests": []}]
    assert t["versions"] == [] and t["approvals"] == [] and t["more"] is False
    assert t["uncommitted"] == {"added": ["notes.txt", "plan.dwg"], "changed": [], "deleted": []}
    assert t["storage"]["versions"] == 0 and t["storage"]["history_bytes"] > 0
    json.dumps(t)


def test_outside_a_project(tmp_path):
    with pytest.raises(ProjectError):
        timeline.timeline(str(tmp_path))


def test_one_option_details(proj, clock):
    a = save(proj, b"dwg-1", "first")
    (proj / "site.3dm").write_bytes(b"3dm")
    b = project.commit(str(proj), "walls and site")
    (proj / "site.3dm").unlink()
    (proj / "plan.dwg").write_bytes(b"dwg-3")
    t = timeline.timeline(str(proj))
    assert [v["short"] for v in t["versions"]] == [b["short"], a["short"]]
    vb, va = t["versions"]
    assert vb["id"] == b["id"] and vb["message"] == "walls and site" and vb["date"] == b["date"]
    assert vb["author"] == b["author"] and vb["lane"] == 0 and vb["parents"] == [a["short"]]
    assert vb["heads"] == ["main"] and va["heads"] == [] and va["parents"] == []
    assert vb["added"] == ["site.3dm"] and vb["changed"] == [] and vb["deleted"] == []
    assert va["added"] == ["plan.dwg"]
    assert not vb["automatic"] and not vb["thinned"] and vb["pictures"] == []
    assert t["uncommitted"] == {"added": [], "changed": ["plan.dwg"], "deleted": ["site.3dm"]}
    assert t["options"] == [{"name": "main", "head": b["short"], "current": True, "lane": 0,
                             "included": True, "ahead": 0, "behind": 0, "merged_into": None, "archived": False, "requests": []}]
    assert vb["combined_from"] is None and vb["included"] and va["included"]
    assert t["storage"]["versions"] == 2
    assert dt.datetime.fromisoformat(vb["date"]).utcoffset() is not None


# ------------------------------------------------------------------ lanes, options, approvals

def build_options(proj: Path) -> dict:
    ids = {}
    ids["m1"] = save(proj, b"m1", "first")["short"]
    ids["m2"] = save(proj, b"m2", "second")["short"]
    project.create_branch(str(proj), "אופציה ב")
    ids["h1"] = save(proj, "חזית".encode(), "חזית חדשה")["short"]
    project.switch(str(proj), "main")
    project.create_branch(str(proj), "Courtyard")
    ids["c1"] = save(proj, b"c1", "courtyard")["short"]
    ids["c2"] = save(proj, b"c2", "courtyard 2")["short"]
    project.switch(str(proj), "main")
    ids["m3"] = save(proj, b"m3", "third")["short"]
    project.create_branch(str(proj), "Zen", switch=False)  # points at m3 too
    return ids


def test_lanes_and_options(proj, clock):
    ids = build_options(proj)
    t = timeline.timeline(str(proj))
    assert t["option"] == "main"
    assert [(o["name"], o["head"], o["current"], o["lane"]) for o in t["options"]] == [
        ("main", ids["m3"], True, 0), ("Courtyard", ids["c2"], False, 1),
        ("Zen", ids["m3"], False, 2), ("אופציה ב", ids["h1"], False, 3)]
    v = by_short(t)
    assert {k: v[ids[k]]["lane"] for k in ids} == {"m1": 0, "m2": 0, "m3": 0, "c1": 1, "c2": 1,
                                                   "h1": 3}
    assert v[ids["m3"]]["heads"] == ["main", "Zen"]
    assert v[ids["h1"]]["heads"] == ["אופציה ב"] and v[ids["h1"]]["message"] == "חזית חדשה"
    assert [x["short"] for x in t["versions"]] == [ids[k] for k in
                                                    ("m3", "c2", "c1", "h1", "m2", "m1")]
    assert t["storage"]["versions"] == 6
    json.dumps(t, ensure_ascii=False)

    # from another option, that option is lane 0 and shared history moves with it
    project.switch(str(proj), "Courtyard")
    t = timeline.timeline(str(proj))
    assert [o["name"] for o in t["options"]] == ["Courtyard", "main", "Zen", "אופציה ב"]
    v = by_short(t)
    assert {k: v[ids[k]]["lane"] for k in ids} == {"m1": 0, "m2": 0, "c1": 0, "c2": 0, "m3": 1,
                                                   "h1": 3}


def test_approvals_and_deleted_option(proj, clock):
    ids = build_options(proj)
    project.tag(str(proj), "client approved", ref=ids["h1"], message="אושר ע״י הלקוח")
    project.tag(str(proj), "permit set", ref=ids["m2"])
    project.tag(str(proj), "same version", ref=ids["m2"], message="again")
    project.delete_branch(str(proj), "אופציה ב")
    project.delete_branch(str(proj), "Courtyard")
    t = timeline.timeline(str(proj))
    assert t["approvals"] == [
        {"name": "same version", "version": ids["m2"], "message": "again"},
        {"name": "permit set", "version": ids["m2"], "message": "permit set"},
        {"name": "client approved", "version": ids["h1"], "message": "אושר ע״י הלקוח"}]
    assert [o["name"] for o in t["options"]] == ["main", "Zen"]
    v = by_short(t)
    # the deleted option's version an approval still reaches stays, on the extra lane
    assert v[ids["h1"]]["lane"] == 2 and v[ids["h1"]]["heads"] == []
    assert v[ids["h1"]]["approvals"] == ["client approved"]
    assert v[ids["m2"]]["approvals"] == ["same version", "permit set"]
    assert ids["c1"] not in v and ids["c2"] not in v  # nothing reaches them any more
    assert t["storage"]["versions"] == 4


def test_lightweight_tag(proj, clock):
    a = save(proj, b"1", "first")
    with project._open(str(proj)) as p:
        p.repo.refs[b"refs/tags/plain"] = a["id"].encode()
    t = timeline.timeline(str(proj))
    assert t["approvals"] == [{"name": "plain", "version": a["short"], "message": ""}]
    assert t["versions"][0]["approvals"] == ["plain"]


# ------------------------------------------------------------------ automatic, thinned, pictures

def test_automatic_versions(proj, clock):
    a = save(proj, b"1", apps_sync.AUTO_MESSAGE, author=apps_sync.AUTO_AUTHOR)
    b = save(proj, b"2", "mine", author=apps_sync.AUTO_AUTHOR)
    c = save(proj, b"3", apps_sync.AUTO_MESSAGE, author="dana")
    d = save(proj, b"4", "walls")
    v = by_short(timeline.timeline(str(proj)))
    assert [v[x["short"]]["automatic"] for x in (a, b, c, d)] == [True, True, True, False]
    assert v[a["short"]]["author"] == "Claude (automatic)"
    (proj / "plan.dwg").unlink()
    e = project.commit(str(proj), "removed the plan")
    v = by_short(timeline.timeline(str(proj)))
    assert v[e["short"]]["deleted"] == ["plan.dwg"] and v[d["short"]]["changed"] == ["plan.dwg"]


def test_merge_made_by_another_git_tool(proj, clock):
    a = save(proj, b"1", "first")
    project.create_branch(str(proj), "B")
    b = save(proj, b"2", "on B")
    project.switch(str(proj), "main")
    c = save(proj, b"3", "on main")
    with project._open(str(proj)) as p:
        m = p.make_commit(p.obj(c["id"].encode()).tree, [c["id"].encode(), b["id"].encode()],
                          "merge")
        # a second merge whose first parent is an ancestor of its second one
        m2 = p.make_commit(m.tree, [a["id"].encode(), m.id], "merge again")
        p.repo.refs[p.branch_ref()] = m2.id
    t = timeline.timeline(str(proj))
    order = [v["short"] for v in t["versions"]]
    assert order == [m2.id.decode()[:8], m.id.decode()[:8], c["short"], b["short"], a["short"]]
    assert t["versions"][1]["parents"] == [c["short"], b["short"]]
    # lanes follow first parents: m2 -> a is main's line, b stays on B's lane, and m and c (only
    # reached through m2's second parent, no option of their own) sit on the extra lane
    assert [v["lane"] for v in t["versions"]] == [0, 2, 2, 1, 0]
    assert t["versions"][1]["combined_from"] == {"option": "B", "lane": 1, "version": b["short"]}
    assert t["versions"][0]["combined_from"] == {"option": None, "lane": 2,
                                                 "version": m.id.decode()[:8]}
    assert all(v["included"] for v in t["versions"])
    assert [(o["name"], o["included"]) for o in t["options"]] == [("main", True), ("B", True)]


def combine(proj: Path, other: str, msg: str) -> dict:
    """A combined version on the current option: parents [its last version, `other`'s last]."""
    with project._open(str(proj)) as p:
        ours = p.head()
        theirs = p.branches_map()[other][1]
        m = p.make_commit(p.obj(ours).tree, [ours, theirs], msg)  # files: ours (as on disk)
        p.repo.refs[p.branch_ref()] = m.id
    return {"short": project._short(m.id), "id": m.id.decode()}


def test_combined_version(proj, clock):
    a = save(proj, b"1", "first")
    project.create_branch(str(proj), "חלופה ב")
    b1 = save(proj, b"b1", "facade on B")
    b2 = save(proj, b"b2", "facade 2 on B")
    project.switch(str(proj), "main")
    project.create_branch(str(proj), "Courtyard", switch=False)
    c = save(proj, b"3", "on main")
    m = combine(proj, "חלופה ב", 'Combined option "חלופה ב" into "main"')
    t = timeline.timeline(str(proj))
    v = by_short(t)
    assert v[m["short"]]["parents"] == [c["short"], b2["short"]]
    assert v[m["short"]]["lane"] == 0 and v[m["short"]]["heads"] == ["main"]
    assert v[m["short"]]["combined_from"] == {"option": "חלופה ב", "lane": 2, "version": b2["short"]}
    # the combined option's versions stay on its own lane, though main now contains them
    assert {k: v[x["short"]]["lane"] for k, x in (("a", a), ("b1", b1), ("b2", b2), ("c", c))} == {
        "a": 0, "b1": 2, "b2": 2, "c": 0}
    assert all(x["included"] for x in t["versions"])
    assert [(o["name"], o["included"]) for o in t["options"]] == [
        ("main", True), ("Courtyard", True), ("חלופה ב", True)]
    json.dumps(t, ensure_ascii=False)

    # from the other option: main's versions after the split are not part of it
    project.switch(str(proj), "חלופה ב")
    t = timeline.timeline(str(proj))
    v = by_short(t)
    assert [(o["name"], o["included"]) for o in t["options"]] == [
        ("חלופה ב", True), ("Courtyard", True), ("main", False)]
    assert not v[m["short"]]["included"] and not v[c["short"]]["included"]
    assert v[b2["short"]]["included"] and v[a["short"]]["included"]
    assert v[m["short"]]["lane"] == 2 and v[b2["short"]]["lane"] == 0


def test_combined_from_a_deleted_option_and_beyond_the_limit(proj, clock):
    save(proj, b"1", "first")
    project.create_branch(str(proj), "B")
    b1 = save(proj, b"b1", "on B")
    b2 = save(proj, b"b2", "on B again")
    project.switch(str(proj), "main")
    for i in range(3):
        save(proj, f"m{i}".encode(), f"main {i}")
    m = combine(proj, "B", "combined B")
    with project._open(str(proj)) as p:
        del p.repo.refs[b"refs/heads/B"]
    t = timeline.timeline(str(proj))
    v = by_short(t)
    assert [o["name"] for o in t["options"]] == ["main"]
    assert v[m["short"]]["combined_from"] == {"option": None, "lane": 1, "version": b2["short"]}
    assert v[b2["short"]]["lane"] == 1 and v[b1["short"]]["lane"] == 1
    # the second parent is older than what's returned: its option is still known
    project.create_branch(str(proj), "B", from_ref=b2["short"], switch=False)
    t = timeline.timeline(str(proj), limit=2)
    assert b2["short"] not in by_short(t) and t["more"]
    assert t["versions"][0]["combined_from"] == {"option": "B", "lane": 1, "version": b2["short"]}


def test_thinned_versions(tmp_path, monkeypatch):
    now = dt.datetime(2026, 6, 1, 12, 0)
    t_now = [now.timestamp()]
    monkeypatch.setattr(time, "time", lambda: t_now[0])
    d = tmp_path / "villa"
    d.mkdir()
    project.init(str(d), "Villa")
    ids = []
    for i, (days, hour) in enumerate([(200, 9), (180, 9), (180, 15), (1, 9)]):
        t_now[0] = (now - dt.timedelta(days=days)).replace(hour=hour).timestamp()
        ids.append(save(d, f"version {i}".encode() * 100, f"v{i}")["id"])
    t_now[0] = now.timestamp()
    plan = storage_thin.plan_thin(str(d))
    storage_thin.apply_thin(str(d), plan["token"])
    gone = set(storage_thin.thinned(str(d)))
    assert gone  # the in-between version of that old day
    t = timeline.timeline(str(d))
    assert {v["id"] for v in t["versions"] if v["thinned"]} == gone
    assert len(t["versions"]) == 4  # thinned versions keep their card


def test_pictures(proj, clock, monkeypatch):
    docs: list[dict] = []
    monkeypatch.setattr(apps_sync, "open_documents", lambda root: {"documents": list(docs),
                                                                   "skipped": []})
    monkeypatch.setattr(autocad, "IS_WIN", True)
    monkeypatch.setattr(autocad, "info", lambda: {"path": str(proj / "plan.dwg")})
    monkeypatch.setattr(autocad, "capture", lambda zoom_extents=False: png(800, 450))
    monkeypatch.setattr(rhino, "call", lambda op, timeout=120, **kw: {"path": ""})
    docs.append({"app": "autocad", "path": "plan.dwg", "unsaved": False})
    a = save(proj, b"1", "first")
    r = vp.capture_for_version(str(proj), a["id"], a["added"])
    assert r["pictures"] == [{"file": "plan.dwg", "app": "autocad"}]
    b = save(proj, b"2", "second")
    folder = proj / ".archgit" / "pictures" / a["id"]
    # an index entry whose PNG is missing is dropped, like version_pictures.pictures does
    idx = json.loads((folder / "index.json").read_text())
    idx.append({"file": "x.dwg", "app": "autocad", "png": "9.png", "width": 1, "height": 1})
    (folder / "index.json").write_text(json.dumps(idx))
    read = []
    real = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda self: read.append(self) or real(self))
    v = by_short(timeline.timeline(str(proj)))
    assert v[a["short"]]["pictures"] == [{"file": "plan.dwg", "app": "autocad",
                                          "width": 800, "height": 450}]
    assert [{k: x[k] for k in ("file", "app", "width", "height")}
            for x in vp.pictures(str(proj), a["short"])] == v[a["short"]]["pictures"]
    assert v[b["short"]]["pictures"] == []
    assert not any(p.suffix == ".png" for p in read)  # PNG bytes are never read


# ------------------------------------------------------------------ limits and order

def test_limit_and_more(proj, clock):
    shorts = [save(proj, str(i).encode(), f"v{i}")["short"] for i in range(5)]
    t = timeline.timeline(str(proj), limit=3)
    assert [v["short"] for v in t["versions"]] == shorts[::-1][:3] and t["more"] is True
    assert t["storage"]["versions"] == 5
    t = timeline.timeline(str(proj), limit=5)
    assert len(t["versions"]) == 5 and t["more"] is False
    assert timeline.timeline(str(proj), limit=0)["versions"] == []
    assert timeline.timeline(str(proj), limit=-4)["more"] is True
    assert len(timeline.timeline(str(proj), limit="bad")["versions"]) == 5  # type: ignore[arg-type]
    assert len(timeline.timeline(str(proj), limit=10_000)["versions"]) == 5


def test_max_versions_cap(proj, clock, monkeypatch):
    monkeypatch.setattr(timeline, "MAX_VERSIONS", 2)
    for i in range(3):
        save(proj, str(i).encode(), f"v{i}")
    t = timeline.timeline(str(proj), limit=60)
    assert len(t["versions"]) == 2 and t["more"] is True


def test_same_second_children_before_parents(proj, monkeypatch):
    monkeypatch.setattr(time, "time", lambda: 1_780_000_000.0)  # every version in one second
    shorts = [save(proj, str(i).encode(), f"v{i}")["short"] for i in range(6)]
    project.create_branch(str(proj), "B", from_ref=shorts[2])
    side = save(proj, b"side", "side")["short"]
    t = timeline.timeline(str(proj))
    order = [v["short"] for v in t["versions"]]
    for parent, child in zip(shorts, shorts[1:]):
        assert order.index(child) < order.index(parent)
    assert order.index(side) < order.index(shorts[2])
    assert t["option"] == "B" and by_short(t)[side]["lane"] == 0


def test_history_bytes_quick_walk(proj, clock):
    save(proj, b"x" * 5000, "first")
    gd = proj / ".archgit"
    expected = sum(f.stat().st_size for f in gd.rglob("*") if f.is_file() and not f.is_symlink())
    assert timeline.timeline(str(proj))["storage"]["history_bytes"] == expected
    assert timeline._dir_bytes(str(proj / "missing")) == 0


# ------------------------------------------------------------------ speed

def test_200_versions_fast(proj, clock):
    (proj / "sub").mkdir()
    for i in range(20):
        (proj / "sub" / f"f{i}.txt").write_text(str(i))
    for i in range(150):
        save(proj, f"main {i}".encode(), f"main {i}", name=f"sub/f{i % 20}.txt")
    project.create_branch(str(proj), "Option B")
    for i in range(50):
        save(proj, f"b {i}".encode(), f"גרסה {i}")
    project.switch(str(proj), "main")
    project.tag(str(proj), "approved", ref="HEAD~10")
    start = time.perf_counter()
    t = timeline.timeline(str(proj), limit=200)
    took = time.perf_counter() - start
    assert len(t["versions"]) == 200 and t["storage"]["versions"] == 200 and not t["more"]
    print(f"timeline of 200 versions: {took * 1000:.0f} ms")
    assert took < 1.5, f"timeline took {took:.2f} s"
