"""Black-box tests of the timeline data contract (timeline.timeline, Phase 3).

Written from the docstring in server/src/arch_apps_mcp/versions/timeline.py only: real temporary projects
are built with the project engine, and pictures / thinned versions are faked at their module
boundary (pictures.pictures, storage_thin.thinned).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp.versions import pictures, project, storage_thin, sync, timeline  # noqa: E402

AUTO_AUTHOR = "Claude (automatic)"


# ------------------------------------------------------------------ helpers

def write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def save(root: Path, message: str, **files) -> dict:
    for rel, text in files.items():
        write(root, rel, text)
    return project.commit(str(root), message)


def new_project(tmp_path: Path, name: str = "Villa") -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    write(root, "plan.txt", "v0")
    project.init(str(root), name)
    return root


def by_message(tl: dict) -> dict:
    return {v["message"]: v for v in tl["versions"]}


def options_by_name(tl: dict) -> dict:
    return {o["name"]: o for o in tl["options"]}


@pytest.fixture
def branched(tmp_path):
    """main: A - B - D ; option 'alpha' from B: C ; option 'Beta' from C: E ; approval on B.
    Current option at the end: main."""
    root = new_project(tmp_path)
    ids = {}
    ids["A"] = project.commit(str(root), "A first")
    ids["B"] = save(root, "B walls", **{"plan.txt": "v1"})
    project.tag(str(root), "client ok", message="approved by client")
    project.create_branch(str(root), "alpha")
    ids["C"] = save(root, "C alpha roof", **{"roof.txt": "r1"})
    project.create_branch(str(root), "Beta")
    ids["E"] = save(root, "E beta stairs", **{"stairs.txt": "s1"})
    project.switch(str(root), "main")
    ids["D"] = save(root, "D main windows", **{"plan.txt": "v2"})
    return root, ids


# ------------------------------------------------------------------ shape and types

def test_every_documented_key_and_type(branched):
    root, ids = branched
    write(root, "new.txt", "uncommitted")
    tl = timeline.timeline(str(root))
    json.dumps(tl)  # JSON-safe
    assert {"project", "root", "option", "uncommitted", "options", "approvals", "versions", "more",
            "storage"} <= set(tl)
    assert tl["project"] == "Villa"
    assert Path(tl["root"]).is_absolute() and Path(tl["root"]).resolve() == root.resolve()
    assert tl["option"] == "main"
    assert set(tl["uncommitted"]) >= {"added", "changed", "deleted"}
    assert "new.txt" in tl["uncommitted"]["added"]
    assert all(isinstance(tl["uncommitted"][k], list) for k in ("added", "changed", "deleted"))
    assert isinstance(tl["more"], bool)
    assert isinstance(tl["storage"]["history_bytes"], int) and tl["storage"]["history_bytes"] > 0
    assert isinstance(tl["storage"]["versions"], int) and tl["storage"]["versions"] >= 5
    for o in tl["options"]:
        assert set(o) >= {"name", "head", "current", "lane"}
        assert isinstance(o["name"], str) and isinstance(o["current"], bool) and isinstance(o["lane"], int)
        assert o["head"] is None or isinstance(o["head"], str)
    for a in tl["approvals"]:
        assert set(a) >= {"name", "version", "message"}
    assert len(tl["versions"]) == 5
    for v in tl["versions"]:
        assert set(v) >= {"id", "short", "message", "date", "author", "lane", "parents", "heads",
                          "approvals", "automatic", "thinned", "added", "changed", "deleted", "pictures"}
        assert isinstance(v["id"], str) and len(v["id"]) == 40
        assert isinstance(v["short"], str) and v["id"].startswith(v["short"]) and len(v["short"]) < 40
        assert isinstance(v["lane"], int) and v["lane"] >= 0
        assert isinstance(v["automatic"], bool) and isinstance(v["thinned"], bool)
        for k in ("parents", "heads", "approvals", "added", "changed", "deleted", "pictures"):
            assert isinstance(v[k], list), k
        d = dt.datetime.fromisoformat(v["date"])
        assert d.tzinfo is not None, "date must be ISO 8601 with offset"


def test_ids_match_project_log(branched):
    root, ids = branched
    tl = by_message(timeline.timeline(str(root)))
    for key, c in ids.items():
        v = tl[c["message"]]
        assert v["id"] == c["id"] and v["short"] == c["short"] and v["author"] == c["author"]


# ------------------------------------------------------------------ options and lanes

def test_lanes_current_option_is_lane_zero_others_by_name(branched):
    root, ids = branched
    tl = timeline.timeline(str(root))
    opts = options_by_name(tl)
    assert set(opts) == {"main", "alpha", "Beta"}
    assert opts["main"]["lane"] == 0 and opts["main"]["current"] is True
    assert opts["alpha"]["lane"] == 1 and opts["Beta"]["lane"] == 2  # by name, case-insensitive
    assert opts["alpha"]["current"] is False and opts["Beta"]["current"] is False
    assert sorted(o["lane"] for o in tl["options"]) == [0, 1, 2]
    assert opts["main"]["head"] == ids["D"]["short"]
    assert opts["alpha"]["head"] == ids["C"]["short"]
    assert opts["Beta"]["head"] == ids["E"]["short"]
    v = by_message(tl)
    # shared history (A, B) sits on the lowest lane that contains it: main = 0
    assert v["A first"]["lane"] == 0 and v["B walls"]["lane"] == 0 and v["D main windows"]["lane"] == 0
    assert v["C alpha roof"]["lane"] == 1   # in alpha and Beta -> lowest = alpha
    assert v["E beta stairs"]["lane"] == 2


def test_lanes_follow_the_current_option(branched):
    root, ids = branched
    project.switch(str(root), "Beta")
    tl = timeline.timeline(str(root))
    assert tl["option"] == "Beta"
    opts = options_by_name(tl)
    assert opts["Beta"]["lane"] == 0 and opts["Beta"]["current"] is True
    assert opts["alpha"]["lane"] == 1 and opts["main"]["lane"] == 2
    v = by_message(tl)
    for m in ("A first", "B walls", "C alpha roof", "E beta stairs"):
        assert v[m]["lane"] == 0, m
    assert v["D main windows"]["lane"] == 2


def test_lane_numbers_are_those_of_the_options(branched):
    root, _ = branched
    tl = timeline.timeline(str(root))
    lanes = {o["lane"] for o in tl["options"]}
    assert all(v["lane"] in lanes for v in tl["versions"])


# ------------------------------------------------------------------ order, parents, heads

def test_newest_first_with_children_before_parents(branched):
    root, ids = branched
    tl = timeline.timeline(str(root))
    order = [v["message"] for v in tl["versions"]]
    pos = {m: i for i, m in enumerate(order)}
    dates = [dt.datetime.fromisoformat(v["date"]) for v in tl["versions"]]
    assert dates == sorted(dates, reverse=True)
    # commits made within the same second: children must still come before their parents
    for v in tl["versions"]:
        for parent in v["parents"]:
            pm = next(x["message"] for x in tl["versions"] if x["short"] == parent)
            assert pos[v["message"]] < pos[pm]
    assert order[-1] == "A first"


def test_newest_first_by_date_across_options(tmp_path):
    root = new_project(tmp_path)
    project.commit(str(root), "A")
    project.create_branch(str(root), "side")
    save(root, "S1 side", **{"s.txt": "1"})
    project.switch(str(root), "main")
    time.sleep(1.1)
    save(root, "M1 main later", **{"plan.txt": "m"})
    project.switch(str(root), "side")
    time.sleep(1.1)
    save(root, "S2 side latest", **{"s.txt": "2"})
    project.switch(str(root), "main")
    order = [v["message"] for v in timeline.timeline(str(root))["versions"]]
    assert order == ["S2 side latest", "M1 main later", "S1 side", "A"]


def test_parents_are_short_ids(branched):
    root, ids = branched
    v = by_message(timeline.timeline(str(root)))
    assert v["A first"]["parents"] == []
    assert v["B walls"]["parents"] == [ids["A"]["short"]]
    assert v["C alpha roof"]["parents"] == [ids["B"]["short"]]
    assert v["D main windows"]["parents"] == [ids["B"]["short"]]
    assert v["E beta stairs"]["parents"] == [ids["C"]["short"]]


def test_heads_list_the_options_ending_there(branched):
    root, ids = branched
    project.create_branch(str(root), "gamma", switch=False)  # also ends at D
    v = by_message(timeline.timeline(str(root)))
    assert sorted(v["D main windows"]["heads"]) == ["gamma", "main"]
    assert v["C alpha roof"]["heads"] == ["alpha"]
    assert v["E beta stairs"]["heads"] == ["Beta"]
    assert v["A first"]["heads"] == [] and v["B walls"]["heads"] == []


def test_changes_vs_first_parent(tmp_path):
    root = new_project(tmp_path)
    write(root, "old.txt", "o")
    project.commit(str(root), "first")
    write(root, "plan.txt", "changed")
    write(root, "added.txt", "a")
    (root / "old.txt").unlink()
    project.commit(str(root), "second")
    v = by_message(timeline.timeline(str(root)))
    assert sorted(v["first"]["added"]) == ["old.txt", "plan.txt"]
    assert v["first"]["changed"] == [] and v["first"]["deleted"] == []
    assert v["second"]["added"] == ["added.txt"]
    assert v["second"]["changed"] == ["plan.txt"]
    assert v["second"]["deleted"] == ["old.txt"]


# ------------------------------------------------------------------ approvals, automatic, thinned

def test_approvals_newest_first_and_on_versions(branched):
    root, ids = branched
    project.tag(str(root), "permit set", ref=ids["D"]["short"], message="sent to the city")
    project.tag(str(root), "concept", ref=ids["B"]["short"])
    tl = timeline.timeline(str(root))
    names = [a["name"] for a in tl["approvals"]]
    assert names == ["concept", "permit set", "client ok"]
    a = {x["name"]: x for x in tl["approvals"]}
    assert a["client ok"]["version"] == ids["B"]["short"]
    assert a["client ok"]["message"] == "approved by client"
    assert a["permit set"]["version"] == ids["D"]["short"]
    assert a["permit set"]["message"] == "sent to the city"
    v = by_message(tl)
    assert sorted(v["B walls"]["approvals"]) == ["client ok", "concept"]
    assert v["D main windows"]["approvals"] == ["permit set"]
    assert v["A first"]["approvals"] == []


def test_automatic_flag(tmp_path):
    root = new_project(tmp_path)
    project.commit(str(root), "by hand")
    write(root, "plan.txt", "1")
    project.commit(str(root), sync.AUTO_MESSAGE, author=AUTO_AUTHOR)
    write(root, "plan.txt", "2")
    project.commit(str(root), "odd message, automatic author", author=AUTO_AUTHOR)
    write(root, "plan.txt", "3")
    project.commit(str(root), sync.AUTO_MESSAGE, author="Dana")
    tl = timeline.timeline(str(root))
    flags = [(v["message"], v["author"], v["automatic"]) for v in tl["versions"]]
    assert flags == [
        (sync.AUTO_MESSAGE, "Dana", True),
        ("odd message, automatic author", AUTO_AUTHOR, True),
        (sync.AUTO_MESSAGE, AUTO_AUTHOR, True),
        ("by hand", flags[-1][1], False),
    ]


def _patch(monkeypatch, module, attr, fake):
    """Patch at the source module and, if timeline imported the name directly, there too."""
    monkeypatch.setattr(module, attr, fake)
    if callable(getattr(timeline, attr, None)):  # (timeline.pictures is the module)
        monkeypatch.setattr(timeline, attr, fake)


def test_thinned_flag(branched, monkeypatch):
    root, ids = branched
    target = ids["B"]["id"]
    _patch(monkeypatch, storage_thin, "thinned", lambda path: [target])
    v = by_message(timeline.timeline(str(root)))
    assert v["B walls"]["thinned"] is True
    assert all(x["thinned"] is False for m, x in v.items() if m != "B walls")


def test_pictures_listed_without_png_paths(branched, monkeypatch, tmp_path):
    root, ids = branched
    png = tmp_path / "secret-location" / "0.png"
    target = ids["D"]["id"]

    def fake_pictures(path, ref="HEAD"):
        ref = (ref or "").strip()
        if ref and (target.startswith(ref) or ref.startswith(target)):
            return [{"file": "plan.3dm", "app": "rhino", "png": str(png), "width": 800, "height": 600},
                    {"file": "sheet.ai", "app": "illustrator", "png": str(png), "width": 640, "height": 480}]
        return []

    _patch(monkeypatch, pictures, "pictures", fake_pictures)
    # the timeline reads the index through pictures.stored(root, full id): fake it too
    _patch(monkeypatch, pictures, "stored", lambda r, cid: fake_pictures(r, cid))
    (Path(root) / ".archgit" / "pictures" / target).mkdir(parents=True, exist_ok=True)
    tl = timeline.timeline(str(root))
    v = by_message(tl)
    assert v["D main windows"]["pictures"] == [
        {"file": "plan.3dm", "app": "rhino", "width": 800, "height": 600},
        {"file": "sheet.ai", "app": "illustrator", "width": 640, "height": 480}]
    assert all(x["pictures"] == [] for m, x in v.items() if m != "D main windows")
    assert "secret-location" not in json.dumps(tl), "picture paths must not leak into the result"


# ------------------------------------------------------------------ limit / more / empty

def test_limit_and_more(tmp_path):
    root = new_project(tmp_path)
    for i in range(7):
        write(root, "plan.txt", f"v{i}")
        project.commit(str(root), f"version {i}")
    tl = timeline.timeline(str(root), limit=3)
    assert [v["message"] for v in tl["versions"]] == ["version 6", "version 5", "version 4"]
    assert tl["more"] is True
    tl = timeline.timeline(str(root), limit=7)
    assert len(tl["versions"]) == 7 and tl["more"] is False
    tl = timeline.timeline(str(root))
    assert len(tl["versions"]) == 7 and tl["more"] is False


def test_limit_counts_versions_of_all_options(branched):
    root, _ = branched
    tl = timeline.timeline(str(root), limit=4)
    assert len(tl["versions"]) == 4 and tl["more"] is True
    assert tl["versions"][-1]["message"] != "A first"


def test_no_versions_yet(tmp_path):
    root = new_project(tmp_path)
    tl = timeline.timeline(str(root))
    json.dumps(tl)
    assert tl["versions"] == [] and tl["approvals"] == [] and tl["more"] is False
    assert tl["option"] == "main"
    assert tl["options"] == [{"name": "main", "head": None, "current": True, "lane": 0}] or (
        len(tl["options"]) == 1 and tl["options"][0]["head"] is None and tl["options"][0]["lane"] == 0
        and tl["options"][0]["current"] is True)
    assert "plan.txt" in tl["uncommitted"]["added"]
    assert tl["storage"]["versions"] == 0


def test_path_inside_the_project_works(branched):
    root, _ = branched
    write(root, "sub/deep/file.txt", "x")
    tl = timeline.timeline(str(root / "sub" / "deep" / "file.txt"))
    assert Path(tl["root"]).resolve() == root.resolve() and len(tl["versions"]) == 5


def test_not_a_project_is_a_project_error(tmp_path):
    (tmp_path / "plain").mkdir()
    with pytest.raises(project.ProjectError):
        timeline.timeline(str(tmp_path / "plain"))


# ------------------------------------------------------------------ Hebrew

def test_hebrew_names(tmp_path):
    root = tmp_path / "פרויקט"
    root.mkdir()
    write(root, "תוכנית קומה.txt", "א")
    project.init(str(root), "וילה בחיפה")
    project.commit(str(root), "גרסה ראשונה")
    project.create_branch(str(root), "חלופה ב")
    save(root, "הקיר הוזז צפונה", **{"תוכנית קומה.txt": "ב"})
    project.tag(str(root), "אישור לקוח", message="הלקוח אישר")
    tl = timeline.timeline(str(root))
    text = json.dumps(tl, ensure_ascii=False)
    json.loads(text)
    assert tl["project"] == "וילה בחיפה" and tl["option"] == "חלופה ב"
    opts = options_by_name(tl)
    assert opts["חלופה ב"]["lane"] == 0 and opts["main"]["lane"] == 1
    v = by_message(tl)
    assert v["הקיר הוזז צפונה"]["changed"] == ["תוכנית קומה.txt"]
    assert v["הקיר הוזז צפונה"]["heads"] == ["חלופה ב"]
    assert v["הקיר הוזז צפונה"]["approvals"] == ["אישור לקוח"]
    assert tl["approvals"] == [{"name": "אישור לקוח", "version": v["הקיר הוזז צפונה"]["short"],
                                "message": "הלקוח אישר"}]


# ------------------------------------------------------------------ read-only

def _snapshot(root: Path) -> dict:
    out = {}
    for d, dirs, files in os.walk(root):
        for f in files:
            p = Path(d) / f
            rel = p.relative_to(root).as_posix()
            if rel == f"{project.REPO_DIR}/cache.json":
                continue  # the file-hash cache that project.status keeps up to date
            st = p.stat()
            out[rel] = (st.st_size, st.st_mtime_ns, hashlib.sha1(p.read_bytes()).hexdigest())
        for sub in dirs:
            out[(Path(d) / sub).relative_to(root).as_posix() + "/"] = "dir"
    return out


def test_timeline_changes_nothing_on_disk(branched):
    root, ids = branched
    write(root, "work in progress.txt", "unsaved")
    (root / "plan.txt").write_text("edited, not saved", encoding="utf-8")
    time.sleep(2.1)  # past the 2 s "racy" window so a cache write can't be confused with a change
    before = _snapshot(root)
    ops_before = project.operations(str(root), 100)
    timeline.timeline(str(root))
    timeline.timeline(str(root), limit=2)
    assert _snapshot(root) == before
    assert project.operations(str(root), 100) == ops_before


# ------------------------------------------------------------------ speed and the cap

@pytest.fixture(scope="module")
def big(tmp_path_factory):
    root = tmp_path_factory.mktemp("big") / "proj"
    root.mkdir()
    write(root, "plan.txt", "start")
    project.init(str(root), "Big")
    for i in range(205):
        write(root, "plan.txt", f"v{i}")
        write(root, f"rooms/room{i % 20}.txt", f"r{i}")
        if i % 10 == 3:
            project.commit(str(root), sync.AUTO_MESSAGE, author=AUTO_AUTHOR)
        else:
            project.commit(str(root), f"step {i}")
        if i == 100:
            project.create_branch(str(root), "option b")
        if i == 150:
            project.switch(str(root), "main")
        if i % 50 == 0:
            project.tag(str(root), f"approved {i}")
    return root


def test_200_versions_under_1_5_seconds(big):
    timeline.timeline(str(big), limit=200)  # warm imports/caches once
    t = time.perf_counter()
    tl = timeline.timeline(str(big), limit=200)
    elapsed = time.perf_counter() - t
    assert len(tl["versions"]) == 200
    assert elapsed < 1.5, f"timeline of 200 versions took {elapsed:.2f} s"


def test_limit_is_capped_at_max_versions(big):
    tl = timeline.timeline(str(big), limit=10_000)
    assert len(tl["versions"]) == timeline.MAX_VERSIONS == 200
    assert tl["more"] is True
    assert tl["storage"]["versions"] == 205


def test_big_history_order_is_topological(big):
    tl = timeline.timeline(str(big), limit=200)
    pos = {v["short"]: i for i, v in enumerate(tl["versions"])}
    for v in tl["versions"]:
        for parent in v["parents"]:
            if parent in pos:
                assert pos[v["short"]] < pos[parent]
    assert len(pos) == 200  # no duplicates
