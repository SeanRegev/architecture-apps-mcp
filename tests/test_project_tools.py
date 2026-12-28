"""The four project-version tools (server.py), with the version engine (project.py) replaced by a
recorder: each tool reaches the right engine function with the right arguments, changes are
blocked in read-only mode and written to the activity log, and the AI gets plain hints."""
import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import server  # noqa: E402
from arch_apps_mcp.versions import pictures, project, storage_pack, sync  # noqa: E402
from arch_apps_mcp.core import settings  # noqa: E402
from arch_apps_mcp.core.errors import BridgeError  # noqa: E402

ENGINE = ("status", "init", "commit", "log", "diff", "restore", "revert", "branches", "create_branch",
          "switch", "delete_branch", "tag", "tags", "stash_save", "stash_list", "stash_pop",
          "operations", "undo_last_operation")


@pytest.fixture
def engine(tmp_path, monkeypatch):
    """A fake engine that writes down every call. state["root"] = None means 'not in a project'."""
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_READ_ONLY", raising=False)
    calls: list[tuple] = []
    state = {"root": str(tmp_path / "proj")}
    monkeypatch.setattr(project, "find_project", lambda path: state["root"])

    def rec(name):
        def f(*a, **kw):
            calls.append((name, a, kw))
            return {"fn": name}
        return f

    for name in ENGINE:
        monkeypatch.setattr(project, name, rec(name))
    # Phase 2 app steps: no app open (the wiring is tested in test_phase2_wiring.py)
    monkeypatch.setattr(sync, "save_documents", lambda root, files=None: {"saved": [], "failed": [], "skipped": []})
    monkeypatch.setattr(sync, "unsaved_documents", lambda root, files=None: [])
    monkeypatch.setattr(sync, "reload_documents", lambda root, files: {"reloaded": [], "closed": [], "failed": [], "skipped": []})
    monkeypatch.setattr(pictures, "capture_for_version", lambda root, cid, files: {"pictures": [], "skipped": []})
    monkeypatch.setattr(storage_pack, "maybe_compact", lambda path, *a, **k: None)
    return calls, state


def activity() -> str:
    f = settings.HOME / "logs" / "activity.log"
    return f.read_text(encoding="utf-8") if f.exists() else ""


# ------------------------------------------------------------------ project_status
def test_status_in_a_project(engine):
    calls, _ = engine
    assert server.project_status("/p/plan.dwg") == {"fn": "status"}
    assert calls == [("status", ("/p/plan.dwg",), {})]


def test_status_outside_a_project_hints_to_start_one(engine, tmp_path):
    calls, state = engine
    state["root"] = None
    f = tmp_path / "site" / "plan.dwg"
    f.parent.mkdir()
    f.write_text("x")
    out = server.project_status(str(f))
    assert out["project"] is None and out["folder"] == str(f.parent.resolve())
    assert "start_project" in out["hint"] and "once" in out["hint"]
    assert server.project_status(str(f.parent))["folder"] == str(f.parent.resolve())
    assert calls == []  # never raises, never touches the engine


# ------------------------------------------------------------------ project_history
@pytest.mark.parametrize("kw, expect", [
    ({}, ("log", ("/p",), {"limit": 20, "file": "", "ref": ""})),
    ({"show": "versions", "old": "option-b", "file": "a.dwg", "limit": 5},
     ("log", ("/p",), {"limit": 5, "file": "a.dwg", "ref": "option-b"})),
    ({"show": "changes"}, ("diff", ("/p", "HEAD", ""), {})),
    ({"show": "changes", "old": "abcd1234", "new": "HEAD"}, ("diff", ("/p", "abcd1234", "HEAD"), {})),
    ({"show": "options"}, ("branches", ("/p",), {})),
    ({"show": "approvals"}, ("tags", ("/p",), {})),
    ({"show": "put_aside"}, ("stash_list", ("/p",), {})),
    ({"show": "operations", "limit": 3}, ("operations", ("/p", 3), {})),
])
def test_history_maps_each_view(engine, kw, expect):
    calls, _ = engine
    out = server.project_history("/p", **kw)
    assert calls == [expect]
    assert out == {kw.get("show", "versions"): {"fn": expect[0]}}
    assert activity() == ""  # looking is not logged


def test_history_unknown_view(engine):
    with pytest.raises(BridgeError, match="Unknown show"):
        server.project_history("/p", show="everything")


# ------------------------------------------------------------------ project_save
def test_save_in_a_project(engine):
    calls, _ = engine
    out = server.project_save("/p/plan.dwg", "stairs moved", ["plan.dwg"])
    assert out["fn"] == "commit" and out["apps"] == {"saved": [], "failed": [], "skipped": []} and out["pictures"]["pictures"] == []
    assert calls == [("commit", ("/p/plan.dwg", "stairs moved", ["plan.dwg"]), {})]
    log = activity()
    assert "| project | save" in log and "stairs moved" in log and "plan.dwg" in log


def test_save_refuses_start_project_inside_an_existing_project(engine, monkeypatch):
    calls, _ = engine
    monkeypatch.setattr(project, "status", lambda path: {"project": "Herzliya Villa"})
    with pytest.raises(BridgeError, match="already part of the project 'Herzliya Villa'"):
        server.project_save("/p/Sheets", "first", start_project="Villa")
    assert calls == []  # nothing saved in the parent project


def test_save_needs_a_message(engine):
    calls, _ = engine
    with pytest.raises(BridgeError, match="message"):
        server.project_save("/p", "   ")
    assert calls == [] and activity() == ""


def test_save_outside_a_project_without_name_asks(engine):
    calls, state = engine
    state["root"] = None
    with pytest.raises(BridgeError, match="start_project"):
        server.project_save("/p", "first")
    assert calls == []


def test_save_starts_the_project_then_saves(engine, tmp_path):
    calls, state = engine
    state["root"] = None
    d = tmp_path / "villa"
    d.mkdir()
    out = server.project_save(str(d), "first version", start_project=" Villa ")
    assert calls == [("init", (str(d.resolve()), "Villa"), {}),
                     ("commit", (str(d), "first version", None), {})]
    assert out["started"] == {"fn": "init"} and out["saved"] == {"fn": "commit"} and out["apps"] == {"saved": [], "failed": [], "skipped": []}
    assert "start_project:  Villa" in activity()


def test_save_start_project_with_nothing_to_save(engine, monkeypatch, tmp_path):
    calls, state = engine
    state["root"] = None

    def empty(*a, **kw):
        raise project.ProjectError("Nothing to save: no files changed.")

    monkeypatch.setattr(project, "commit", empty)
    out = server.project_save(str(tmp_path / "empty" / "a.dwg"), "first", start_project="Empty")
    assert calls[0] == ("init", (str((tmp_path / "empty").resolve()), "Empty"), {})
    assert out["started"] == {"fn": "init"} and out["saved"] is None
    assert "started" in out["note"] and "Nothing to save" in out["note"]


def test_save_blocked_in_read_only_mode(engine, monkeypatch):
    calls, _ = engine
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError, match="read-only"):
        server.project_save("/p", "x")
    assert calls == [] and activity() == ""


# ------------------------------------------------------------------ project_versions
@pytest.mark.parametrize("kw, expect", [
    ({"action": "restore", "version": "abcd1234"}, ("restore", ("/p", "abcd1234", None, False), {})),
    ({"action": "restore", "version": "HEAD~1", "files": ["a.dwg"], "put_aside": True},
     ("restore", ("/p", "HEAD~1", ["a.dwg"], True), {})),
    ({"action": "undo_version", "version": "abcd", "put_aside": True}, ("revert", ("/p", "abcd", True), {})),
    ({"action": "new_option", "name": "option B"}, ("create_branch", ("/p", "option B"), {"from_ref": ""})),
    ({"action": "new_option", "name": "B", "version": "abcd"}, ("create_branch", ("/p", "B"), {"from_ref": "abcd"})),
    ({"action": "switch_option", "name": "main"}, ("switch", ("/p", "main", False), {})),
    ({"action": "delete_option", "name": "B"}, ("delete_branch", ("/p", "B"), {})),
    ({"action": "approve", "name": "client ok", "message": "3 Dec"},
     ("tag", ("/p", "client ok"), {"ref": "", "message": "3 Dec"})),
    ({"action": "approve", "name": "permit", "version": "abcd"},
     ("tag", ("/p", "permit"), {"ref": "abcd", "message": ""})),
    ({"action": "put_aside", "message": "half-done stairs"}, ("stash_save", ("/p", "half-done stairs"), {})),
    ({"action": "bring_back"}, ("stash_pop", ("/p", 0), {})),
    ({"action": "bring_back", "version": "2"}, ("stash_pop", ("/p", 2), {})),
    ({"action": "undo_last"}, ("undo_last_operation", ("/p",), {})),
])
def test_versions_maps_each_action(engine, kw, expect):
    calls, _ = engine
    assert server.project_versions("/p", **kw) == {"fn": expect[0]}
    # with put_aside the tool first reads the status (files put aside get reloaded in the apps)
    assert [c for c in calls if c[0] != "status"] == [expect]
    assert f"| project | {kw['action']}" in activity()


@pytest.mark.parametrize("action, missing", [
    ("restore", "version"), ("undo_version", "version"), ("new_option", "name"),
    ("switch_option", "name"), ("delete_option", "name"), ("approve", "name"),
])
def test_versions_validates_required_args(engine, action, missing):
    calls, _ = engine
    with pytest.raises(BridgeError, match=f"{action} needs {missing}"):
        server.project_versions("/p", action, version=" ", name="")
    assert calls == [] and activity() == ""


def test_versions_bring_back_needs_a_number(engine):
    calls, _ = engine
    with pytest.raises(BridgeError, match="number"):
        server.project_versions("/p", "bring_back", version="newest")
    assert calls == []


def test_versions_unknown_action(engine):
    with pytest.raises(BridgeError, match="Unknown action"):
        server.project_versions("/p", "merge")


def test_versions_blocked_in_read_only_mode(engine, monkeypatch):
    calls, _ = engine
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "true")
    with pytest.raises(BridgeError, match="read-only"):
        server.project_versions("/p", "undo_last")
    assert calls == [] and activity() == ""


def test_engine_errors_reach_the_ai_unchanged(engine, monkeypatch):
    def refuse(*a, **kw):
        raise project.ProjectError("Plan.dwg has unsaved changes.")

    monkeypatch.setattr(project, "switch", refuse)
    with pytest.raises(project.ProjectError, match="unsaved changes"):
        server.project_versions("/p", "switch_option", name="B")


def test_tools_are_registered_with_the_right_hints():
    tools = {t.name: t for t in asyncio.run(server.mcp.list_tools())}
    for name, ro in (("project_status", True), ("project_history", True),
                     ("project_save", False), ("project_versions", False)):
        assert tools[name].annotations.model_dump(by_alias=True)["readOnlyHint"] is ro
    text = " ".join(tools[n].description for n in ("project_status", "project_history",
                                                   "project_save", "project_versions")).lower()
    for word in ("commit", "branch", "stash", "git", "repo"):
        assert word not in text, word
    assert "Project versions" in server.mcp.instructions and "project_status" in server.mcp.instructions
