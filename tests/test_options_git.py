"""Phase 6a: options that act like git branches - archived options (project.archive_option) and
the timeline additions (ahead / behind / merged_into / archived / requests, version.request),
on real temporary projects."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from arch_apps_mcp import apps_sync, combine, merge_requests as mr, server, timeline, util
from arch_apps_mcp import project as pj
from arch_apps_mcp.project import ProjectError
from arch_apps_mcp.util import BridgeError

POOL = "בריכה"
GARDEN = "גינה"


@pytest.fixture(autouse=True)
def no_apps(monkeypatch, tmp_path):
    monkeypatch.setattr(apps_sync, "unsaved_documents", lambda root, files=None: [])
    monkeypatch.setattr(apps_sync, "reload_documents",
                        lambda root, files: {"reloaded": [], "closed": [], "failed": [],
                                             "skipped": []})
    monkeypatch.setattr(util, "HOME", tmp_path / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_READ_ONLY", raising=False)


def save(root: Path, name: str, text: str, msg: str) -> dict:
    (root / name).write_text(text, encoding="utf-8")
    return pj.commit(str(root), msg)


@pytest.fixture
def proj(tmp_path) -> Path:
    """main: 2 versions; pool: 2 own versions (from main's first); garden: no own work."""
    root = tmp_path / "וילה"
    root.mkdir()
    (root / "a.txt").write_text("a0", encoding="utf-8")
    pj.init(str(root), "וילה")
    pj.commit(str(root), "ראשונה")
    pj.create_branch(str(root), POOL)
    save(root, "pool.txt", "p1", "pool 1")
    save(root, "pool.txt", "p2", "pool 2")
    pj.switch(str(root), "main")
    save(root, "a.txt", "a1", "main 2")
    pj.create_branch(str(root), GARDEN, switch=False)
    return root


def opts(root: Path) -> dict:
    return {o["name"]: o for o in timeline.timeline(str(root))["options"]}


# ------------------------------------------------------------------ timeline additions

def test_ahead_behind_and_not_merged(proj):
    o = opts(proj)
    assert (o["main"]["ahead"], o["main"]["behind"], o["main"]["merged_into"]) == (0, 0, None)
    assert (o[POOL]["ahead"], o[POOL]["behind"]) == (2, 1)
    assert (o[GARDEN]["ahead"], o[GARDEN]["behind"]) == (0, 0)
    assert o[POOL]["merged_into"] is None
    assert o[GARDEN]["merged_into"] is None  # started from main, no work of its own
    assert all(x["archived"] is False and x["requests"] == [] for x in o.values())
    t = timeline.timeline(str(proj))
    assert t["requests"] == [] and all(v["request"] is None for v in t["versions"])
    json.dumps(t)


def test_merged_into_after_a_merge_request(proj):
    mr.open_request(str(proj), POOL)
    o = opts(proj)
    assert o[POOL]["requests"] == ["m1"] and o["main"]["requests"] == []
    done = mr.merge(str(proj), "m1")
    t = timeline.timeline(str(proj))
    o = {x["name"]: x for x in t["options"]}
    assert o[POOL]["merged_into"] == "main" and o[POOL]["requests"] == []
    assert (o[POOL]["ahead"], o[POOL]["behind"]) == (0, 2)
    assert t["requests"] == mr.list_requests(str(proj), "all")
    assert t["requests"][0]["state"] == "merged"
    tagged = [v for v in t["versions"] if v["request"]]
    assert [(v["short"], v["request"]) for v in tagged] == [(done["result"]["commit"]["short"],
                                                             "m1")]


def test_merged_into_another_option(proj):
    pj.switch(str(proj), GARDEN)
    plan = combine.plan(str(proj), POOL)
    combine.apply(str(proj), plan["token"])
    o = opts(proj)
    assert o[POOL]["merged_into"] == GARDEN
    assert o[GARDEN]["ahead"] == 3  # pool's two + the combined version


def test_no_main_option(tmp_path):
    root = tmp_path / "x"
    root.mkdir()
    (root / "a.txt").write_text("a")
    pj.init(str(root), "x")
    pj.commit(str(root), "1")
    pj.create_branch(str(root), POOL)
    pj.switch(str(root), POOL)
    with pj._open(str(root)) as p:  # a project made elsewhere without a main option
        del p.repo.refs[b"refs/heads/main"]
    o = opts(root)
    assert o[POOL]["ahead"] == 0 and o[POOL]["behind"] == 0


# ------------------------------------------------------------------ archiving

def test_archive_rules(proj):
    with pytest.raises(ProjectError, match="main option can't be archived"):
        pj.archive_option(str(proj), "MAIN")
    with pytest.raises(ProjectError, match=f"Option '{POOL}' has work that isn't in any other"):
        pj.archive_option(str(proj), POOL)
    with pytest.raises(ProjectError, match="no option called 'nope'"):
        pj.archive_option(str(proj), "nope")
    pj.switch(str(proj), GARDEN)
    with pytest.raises(ProjectError, match="working in option"):
        pj.archive_option(str(proj), GARDEN)
    pj.switch(str(proj), "main")
    assert pj.archive_option(str(proj), GARDEN) == {"option": GARDEN, "archived": True,
                                                    "contained_in": "main"}
    assert pj.archived_options(str(proj)) == [GARDEN]
    assert opts(proj)[GARDEN]["archived"] is True  # still returned by the timeline
    # again: nothing changes, nothing recorded
    n = len(pj.operations(str(proj), 100))
    assert pj.archive_option(str(proj), GARDEN)["archived"] is True
    assert len(pj.operations(str(proj), 100)) == n


def test_archive_after_merge_and_undo(proj):
    mr.merge(str(proj), mr.open_request(str(proj), POOL)["id"])
    assert pj.archive_option(str(proj), POOL)["contained_in"] == "main"
    assert pj.operations(str(proj), 1)[0]["op"] == "archive"
    pj.undo_last_operation(str(proj))
    assert pj.archived_options(str(proj)) == []
    pj.archive_option(str(proj), POOL)
    out = pj.archive_option(str(proj), POOL.upper() if POOL.upper() != POOL else POOL,
                            archive=False)
    assert out["archived"] is False and pj.archived_options(str(proj)) == []
    assert pj.operations(str(proj), 1)[0]["op"] == "unarchive"
    pj.undo_last_operation(str(proj))
    assert pj.archived_options(str(proj)) == [POOL]
    # bringing back one that isn't archived changes nothing
    assert pj.archive_option(str(proj), GARDEN, archive=False)["archived"] is False


def test_archived_options_lists_only_existing(proj):
    pj.archive_option(str(proj), GARDEN)
    pj.delete_branch(str(proj), GARDEN)
    assert pj.archived_options(str(proj)) == []
    (proj / ".archgit" / pj.ARCHIVED_FILE).write_text("{broken", encoding="utf-8")
    assert pj.archived_options(str(proj)) == []


# ------------------------------------------------------------------ the MCP tool

def test_versions_tool_archive_actions(proj):
    out = server.project_versions(str(proj), "archive_option", name=GARDEN)
    assert out == {"option": GARDEN, "archived": True, "contained_in": "main"}
    out = server.project_versions(str(proj), "unarchive_option", name=GARDEN)
    assert out["archived"] is False
    for action in ("archive_option", "unarchive_option"):
        with pytest.raises(BridgeError, match=f"{action} needs name"):
            server.project_versions(str(proj), action)
