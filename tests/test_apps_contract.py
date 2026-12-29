"""Black-box tests of the sync contract (versions/sync.py docstrings, Phase 2A + 2B).

The apps are made-up connectors (tests/fakes/connector.py) under the names of three real ones: they
keep document state and answer whatever the contract in connectors/base.py lets sync ask.
version_before_change is checked on a real temporary project with project.log. How each real app is
reached is tested in tests/connectors/.
"""
import json
import shutil
import types

import pytest
from fakes.connector import FakeConnector, install

from arch_apps_mcp.connectors import registry
from arch_apps_mcp.connectors.base import CantAsk
from arch_apps_mcp.core import settings
from arch_apps_mcp.core.errors import BridgeError
from arch_apps_mcp.versions import project, sync


@pytest.fixture
def apps(tmp_path, monkeypatch):
    """All apps closed. Tests switch on the ones they need."""
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_READ_ONLY", raising=False)
    connectors = {name: FakeConnector(name, label, running=False) for name, label in (
        ("rhino", "Rhino"), ("autocad", "AutoCAD"), ("revit", "Revit"))}
    install(monkeypatch, *connectors.values())
    return types.SimpleNamespace(**connectors)


@pytest.fixture
def proj(tmp_path):
    """A real project folder with one saved version, and a look-alike folder next to it."""
    root = tmp_path / "Villa"
    (root / "plans").mkdir(parents=True)
    (root / "model.3dm").write_bytes(b"3dm v1\x00\xff")
    (root / "plans" / "ground.dwg").write_bytes(b"AC1032 ground v1\x00")
    (root / "house.rvt").write_bytes(b"rvt v1\x00")
    (root / "notes.txt").write_text("notes v1", encoding="utf-8")
    project.init(str(root), "Villa")
    project.commit(str(root), "first version")
    other = tmp_path / "Villa2"  # same prefix, different folder: outside the project
    other.mkdir()
    (other / "model.3dm").write_bytes(b"other")
    (other / "ground.dwg").write_bytes(b"other")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "site.3dm").write_bytes(b"site")
    (elsewhere / "site.dwg").write_bytes(b"site")
    (elsewhere / "tower.rvt").write_bytes(b"tower")
    return root.resolve()


def rel_pairs(items):
    return sorted((d["app"], d["path"]) for d in items)


# ================================================================== open_documents

def test_no_app_running_means_no_documents_and_nothing_skipped(apps, proj):
    out = sync.open_documents(str(proj))
    assert out == {"documents": [], "skipped": []}


def test_apps_not_running_are_not_listed_in_skipped(apps, proj):
    apps.rhino.running = True
    apps.rhino.add(proj / "model.3dm")
    out = sync.open_documents(str(proj))
    skipped_apps = {s["app"] for s in out["skipped"]}
    assert skipped_apps.isdisjoint({"revit", "autocad"})


def test_rhino_document_inside_project_is_listed_with_relative_path(apps, proj):
    apps.rhino.running = True
    apps.rhino.add(proj / "model.3dm")
    out = sync.open_documents(str(proj))
    assert out["documents"] == [{"app": "rhino", "path": "model.3dm", "unsaved": False}]
    assert out["skipped"] == []


def test_unsaved_flag_follows_the_apps_modified_state(apps, proj):
    apps.rhino.running = True
    apps.rhino.add(proj / "model.3dm", unsaved=True)
    out = sync.open_documents(str(proj))
    assert out["documents"] == [{"app": "rhino", "path": "model.3dm", "unsaved": True}]


def test_documents_outside_the_project_are_ignored(apps, proj, tmp_path):
    apps.rhino.running = True
    apps.rhino.add(tmp_path / "elsewhere" / "site.3dm", unsaved=True, active=True)
    out = sync.open_documents(str(proj))
    assert out["documents"] == []


def test_document_in_a_lookalike_sibling_folder_is_outside(apps, proj, tmp_path):
    """/x/Villa2/model.3dm starts with the text '/x/Villa' but is not inside /x/Villa."""
    apps.rhino.running = True
    apps.rhino.add(tmp_path / "Villa2" / "model.3dm", unsaved=True)
    assert sync.open_documents(str(proj))["documents"] == []


def test_never_saved_new_document_is_ignored(apps, proj):
    apps.rhino.running = True
    apps.rhino.add("", unsaved=True)
    assert sync.open_documents(str(proj))["documents"] == []


def test_paths_use_forward_slashes_relative_to_root(apps, proj):
    apps.autocad.running = True
    apps.autocad.add(proj / "plans" / "ground.dwg")
    out = sync.open_documents(str(proj))
    assert out["documents"] == [{"app": "autocad", "path": "plans/ground.dwg", "unsaved": False}]


def test_autocad_windows_lists_project_drawings_only(apps, proj, tmp_path):
    apps.autocad.running = True
    apps.autocad.add(proj / "plans" / "ground.dwg", unsaved=True)
    apps.autocad.add(tmp_path / "elsewhere" / "site.dwg", unsaved=True)
    apps.autocad.add(tmp_path / "Villa2" / "ground.dwg", unsaved=True)
    apps.autocad.add("", unsaved=True)  # Drawing1.dwg, never saved
    out = sync.open_documents(str(proj))
    assert out["documents"] == [{"app": "autocad", "path": "plans/ground.dwg", "unsaved": True}]


def test_revit_lists_project_documents_only(apps, proj, tmp_path):
    apps.revit.running = True
    apps.revit.add(proj / "house.rvt", unsaved=True)
    apps.revit.add(tmp_path / "elsewhere" / "tower.rvt", unsaved=True)
    out = sync.open_documents(str(proj))
    assert out["documents"] == [{"app": "revit", "path": "house.rvt", "unsaved": True}]


def test_documents_from_several_apps_are_all_listed(apps, proj):
    apps.rhino.running = True
    apps.revit.running = True
    apps.autocad.running = True
    apps.rhino.add(proj / "model.3dm")
    apps.revit.add(proj / "house.rvt")
    apps.autocad.add(proj / "plans" / "ground.dwg")
    out = sync.open_documents(str(proj))
    assert rel_pairs(out["documents"]) == [("autocad", "plans/ground.dwg"), ("revit", "house.rvt"),
                                           ("rhino", "model.3dm")]


def test_running_app_whose_bridge_fails_is_skipped_with_a_reason(apps, proj):
    apps.rhino.running = True
    apps.rhino.add(proj / "model.3dm")
    apps.rhino.fail["documents"] = BridgeError("Rhino didn't answer in time.")
    out = sync.open_documents(str(proj))
    assert out["documents"] == []
    assert [s["app"] for s in out["skipped"]] == ["rhino"]
    assert isinstance(out["skipped"][0]["reason"], str) and out["skipped"][0]["reason"].strip()


def test_unexpected_exception_in_a_bridge_is_skipped_never_raised(apps, proj):
    apps.rhino.running = apps.revit.running = True
    apps.revit.add(proj / "house.rvt")
    apps.rhino.fail["documents"] = RuntimeError("socket exploded")
    out = sync.open_documents(str(proj))
    assert "rhino" in {s["app"] for s in out["skipped"]}
    assert rel_pairs(out["documents"]) == [("revit", "house.rvt")]  # one broken app hides no other


def test_running_check_that_raises_never_escapes(apps, proj):
    apps.rhino.fail["reachable"] = RuntimeError("bad")
    out = sync.open_documents(str(proj))  # must not raise
    assert out["documents"] == []


def test_open_app_that_cant_be_asked_is_skipped_with_its_plain_reason(apps, proj):
    apps.autocad.fail["reachable"] = CantAsk("Ask the user to save the drawing first.")
    out = sync.open_documents(str(proj))
    assert out == {"documents": [],
                   "skipped": [{"app": "autocad", "reason": "Ask the user to save the drawing first."}]}


def test_results_are_json_safe(apps, proj):
    apps.rhino.running = True
    apps.autocad.running = True
    apps.rhino.add(proj / "model.3dm", unsaved=True)
    apps.autocad.add(proj / "plans" / "ground.dwg", unsaved=True)
    out = sync.open_documents(str(proj))
    assert json.loads(json.dumps(out)) == out
    for d in out["documents"]:
        assert d["app"] in registry.names()


# ================================================================== unsaved_documents

def test_unsaved_documents_lists_only_modified_project_documents(apps, proj, tmp_path):
    apps.autocad.running = True
    apps.rhino.running = True
    apps.autocad.add(proj / "plans" / "ground.dwg", unsaved=True)
    apps.autocad.add(tmp_path / "elsewhere" / "site.dwg", unsaved=True)
    apps.rhino.add(proj / "model.3dm")
    out = sync.unsaved_documents(str(proj))
    assert rel_pairs(out) == [("autocad", "plans/ground.dwg")]


def test_unsaved_documents_respects_files_filter(apps, proj):
    apps.autocad.running = True
    apps.rhino.running = True
    apps.autocad.add(proj / "plans" / "ground.dwg", unsaved=True)
    apps.rhino.add(proj / "model.3dm", unsaved=True)
    assert rel_pairs(sync.unsaved_documents(str(proj), ["model.3dm"])) == [("rhino", "model.3dm")]
    assert sync.unsaved_documents(str(proj), ["notes.txt"]) == []


def test_unsaved_documents_is_empty_when_no_app_runs(apps, proj):
    assert sync.unsaved_documents(str(proj)) == []


def test_unsaved_documents_never_raises_when_an_app_fails(apps, proj):
    apps.rhino.running = True
    apps.rhino.fail["documents"] = RuntimeError("crash")
    assert sync.unsaved_documents(str(proj)) == []


# ================================================================== save_documents

def test_save_documents_saves_modified_project_documents_only(apps, proj, tmp_path):
    apps.autocad.running = True
    inside = apps.autocad.add(proj / "plans" / "ground.dwg", unsaved=True)
    outside = apps.autocad.add(tmp_path / "elsewhere" / "site.dwg", unsaved=True)
    clean = apps.autocad.add(proj / "model.dwg")
    out = sync.save_documents(str(proj))
    assert out["saved"] == [{"app": "autocad", "path": "plans/ground.dwg"}]
    assert out["failed"] == []
    assert inside.saves == 1 and not inside.unsaved
    assert outside.saves == 0 and outside.unsaved  # never touch the user's other work
    assert clean.saves == 0


def test_save_documents_with_files_saves_only_those(apps, proj):
    apps.autocad.running = True
    apps.revit.running = True
    dwg = apps.autocad.add(proj / "plans" / "ground.dwg", unsaved=True)
    rvt = apps.revit.add(proj / "house.rvt", unsaved=True)
    out = sync.save_documents(str(proj), ["house.rvt"])
    assert out["saved"] == [{"app": "revit", "path": "house.rvt"}]
    assert rvt.saves == 1 and not rvt.unsaved
    assert dwg.saves == 0 and dwg.unsaved


def test_save_documents_rhino(apps, proj, tmp_path):
    apps.rhino.running = True
    d = apps.rhino.add(proj / "model.3dm", unsaved=True)
    apps.rhino.add(tmp_path / "elsewhere" / "site.3dm", unsaved=True)
    out = sync.save_documents(str(proj))
    assert out["saved"] == [{"app": "rhino", "path": "model.3dm"}]
    assert not d.unsaved


def test_save_failure_is_reported_in_failed_not_raised(apps, proj):
    apps.autocad.running = True
    apps.autocad.add(proj / "plans" / "ground.dwg", unsaved=True, save_error="Drawing is write protected")
    out = sync.save_documents(str(proj))
    assert out["saved"] == []
    assert [(f["app"], f["path"]) for f in out["failed"]] == [("autocad", "plans/ground.dwg")]
    assert out["failed"][0]["reason"].strip()


def test_save_documents_with_unreachable_app_lists_it_in_skipped(apps, proj):
    apps.revit.running = True
    apps.revit.fail["documents"] = BridgeError("Revit is showing a dialog.")
    out = sync.save_documents(str(proj))
    assert out["saved"] == [] and out["failed"] == []
    assert [s["app"] for s in out["skipped"]] == ["revit"]


def test_save_documents_with_nothing_open(apps, proj):
    assert sync.save_documents(str(proj)) == {"saved": [], "failed": [], "skipped": []}


# ================================================================== reload_documents

def test_reload_reopens_a_changed_file_that_is_open(apps, proj):
    apps.autocad.running = True
    d = apps.autocad.add(proj / "plans" / "ground.dwg")
    (proj / "plans" / "ground.dwg").write_bytes(b"AC1032 ground v0 (restored)")
    out = sync.reload_documents(str(proj), ["plans/ground.dwg"])
    assert out["reloaded"] == [{"app": "autocad", "path": "plans/ground.dwg"}]
    assert out["closed"] == [] and out["failed"] == []
    assert d.saves == 0  # the old copy in the app must not be saved over the restored file


def test_reload_closes_without_saving_a_file_that_no_longer_exists(apps, proj):
    apps.autocad.running = True
    (proj / "extra.dwg").write_bytes(b"extra")
    d = apps.autocad.add(proj / "extra.dwg")
    (proj / "extra.dwg").unlink()
    out = sync.reload_documents(str(proj), ["extra.dwg"])
    assert out["closed"] == [{"app": "autocad", "path": "extra.dwg"}]
    assert out["reloaded"] == []
    assert d.saves == 0 and not (proj / "extra.dwg").exists()  # not written back by a save
    assert d not in apps.autocad.docs


def test_reload_never_discards_unsaved_work_in_an_app(apps, proj):
    apps.autocad.running = True
    (proj / "extra.dwg").write_bytes(b"extra")
    d = apps.autocad.add(proj / "extra.dwg", unsaved=True)
    (proj / "extra.dwg").unlink()
    out = sync.reload_documents(str(proj), ["extra.dwg"])
    assert out["closed"] == [] and [f["path"] for f in out["failed"]] == ["extra.dwg"]
    assert d in apps.autocad.docs and d.saves == 0  # still open, nothing lost, nothing written


def test_reload_ignores_files_that_are_not_open(apps, proj):
    apps.autocad.running = True
    other = apps.autocad.add(proj / "plans" / "ground.dwg")
    out = sync.reload_documents(str(proj), ["model.3dm", "notes.txt"])
    assert out["reloaded"] == [] and out["closed"] == [] and out["failed"] == []
    assert other in apps.autocad.docs and not apps.autocad.asked("reload")


def test_reload_revit_document(apps, proj):
    apps.revit.running = True
    d = apps.revit.add(proj / "house.rvt")
    out = sync.reload_documents(str(proj), ["house.rvt"])
    assert out["reloaded"] == [{"app": "revit", "path": "house.rvt"}]
    assert d.saves == 0


def test_reload_rhino_document_reports_it(apps, proj):
    apps.rhino.running = True
    d = apps.rhino.add(proj / "model.3dm")
    out = sync.reload_documents(str(proj), ["model.3dm"])
    assert out["reloaded"] == [{"app": "rhino", "path": "model.3dm"}]
    assert d.saves == 0


def test_reload_never_raises_when_the_app_fails(apps, proj):
    apps.rhino.running = True
    apps.rhino.add(proj / "model.3dm")
    apps.rhino.fail["reload"] = RuntimeError("crash")
    out = sync.reload_documents(str(proj), ["model.3dm"])
    assert [f["path"] for f in out["failed"]] == ["model.3dm"]
    assert set(out) >= {"reloaded", "closed", "failed", "skipped"}


def test_reload_with_no_files_does_nothing(apps, proj):
    apps.autocad.running = True
    apps.autocad.add(proj / "plans" / "ground.dwg")
    out = sync.reload_documents(str(proj), [])
    assert out["reloaded"] == [] and out["closed"] == []
    assert not apps.autocad.calls


# ================================================================== version_before_change (2B)

def versions(root):
    return project.log(str(root), limit=100)


def test_auto_version_when_active_file_differs_from_last_version(apps, proj):
    apps.rhino.running = True
    d = apps.rhino.add(proj / "model.3dm")
    (proj / "model.3dm").write_bytes(b"3dm v2 saved by the user")
    (proj / "notes.txt").write_text("notes v2", encoding="utf-8")  # another unsaved change
    before = len(versions(proj))
    out = sync.version_before_change("rhino")
    log = versions(proj)
    assert len(log) == before + 1
    newest = log[0]
    assert newest["message"] == sync.AUTO_MESSAGE == "Before Claude's changes"
    assert newest["author"] == "Claude (automatic)"
    assert newest["changed"] == ["model.3dm"] and newest["added"] == [] and newest["deleted"] == []
    assert out["file"] == "model.3dm" and out["project"] == "Villa"
    assert newest["id"].startswith(out["auto_version"]) and len(out["auto_version"]) >= 4
    st = project.status(str(proj))
    assert st["changed"] == ["notes.txt"]  # only that file went into the automatic version
    assert d.saves == 0  # does not save the document in the app


def test_auto_version_happens_once_per_file_per_version(apps, proj):
    apps.rhino.running = True
    apps.rhino.add(proj / "model.3dm")
    (proj / "model.3dm").write_bytes(b"3dm v2")
    assert sync.version_before_change("rhino") is not None
    n = len(versions(proj))
    (proj / "model.3dm").write_bytes(b"3dm v3 (Claude's first change, saved)")
    assert sync.version_before_change("rhino") is None
    assert sync.version_before_change("rhino") is None
    assert len(versions(proj)) == n


def test_auto_version_again_after_the_user_saves_a_new_version(apps, proj):
    apps.rhino.running = True
    apps.rhino.add(proj / "model.3dm")
    (proj / "model.3dm").write_bytes(b"3dm v2")
    assert sync.version_before_change("rhino") is not None
    (proj / "model.3dm").write_bytes(b"3dm v3")
    project.commit(str(proj), "the user's version")
    (proj / "model.3dm").write_bytes(b"3dm v4")
    out = sync.version_before_change("rhino")
    assert out is not None and out["file"] == "model.3dm"
    log = versions(proj)
    assert [v["message"] for v in log[:3]] == [sync.AUTO_MESSAGE, "the user's version",
                                               sync.AUTO_MESSAGE]


def test_auto_version_is_per_file(apps, proj):
    apps.autocad.running = True
    apps.autocad.add(proj / "plans" / "ground.dwg", active=True)
    (proj / "plans" / "ground.dwg").write_bytes(b"ground v2")
    (proj / "house.rvt").write_bytes(b"rvt v2")
    a = sync.version_before_change("autocad")
    assert a is not None and a["file"] == "plans/ground.dwg"
    apps.revit.running = True
    apps.revit.add(proj / "house.rvt")
    b = sync.version_before_change("revit")
    assert b is not None and b["file"] == "house.rvt"
    log = versions(proj)
    assert log[0]["changed"] == ["house.rvt"] and log[1]["changed"] == ["plans/ground.dwg"]


def test_no_auto_version_when_file_unchanged(apps, proj):
    apps.rhino.running = True
    apps.rhino.add(proj / "model.3dm")
    n = len(versions(proj))
    assert sync.version_before_change("rhino") is None
    assert len(versions(proj)) == n


def test_no_auto_version_for_a_document_outside_any_project(apps, proj, tmp_path):
    apps.rhino.running = True
    apps.rhino.add(tmp_path / "elsewhere" / "site.3dm")
    assert sync.version_before_change("rhino") is None
    assert not (tmp_path / "elsewhere" / ".archgit").exists()  # never starts a project


def test_no_auto_version_for_a_never_saved_document(apps, proj):
    apps.rhino.running = True
    apps.rhino.add("", unsaved=True)
    assert sync.version_before_change("rhino") is None


def test_no_auto_version_when_app_not_running(apps, proj):
    for app in registry.names():
        assert sync.version_before_change(app) is None


def test_no_auto_version_and_no_raise_when_the_app_errors(apps, proj):
    apps.rhino.running = True
    (proj / "model.3dm").write_bytes(b"3dm v2")
    apps.rhino.fail["active_document"] = RuntimeError("bridge crashed")
    n = len(versions(proj))
    assert sync.version_before_change("rhino") is None
    assert len(versions(proj)) == n


def test_no_raise_for_an_unknown_app_name(apps):
    assert sync.version_before_change("sketchup") is None


def test_no_raise_when_the_project_is_broken(apps, proj):
    apps.rhino.running = True
    apps.rhino.add(proj / "model.3dm")
    (proj / "model.3dm").write_bytes(b"3dm v2")
    (proj / ".archgit" / "project.json").write_text("{not json", encoding="utf-8")
    shutil.rmtree(proj / ".archgit" / "objects")
    assert sync.version_before_change("rhino") is None


def test_auto_version_leaves_no_loose_files_in_the_project(apps, proj):
    apps.rhino.running = True
    apps.rhino.add(proj / "model.3dm")

    def listing():
        return sorted(p.relative_to(proj).as_posix() for p in proj.rglob("*")
                      if ".archgit" not in p.relative_to(proj).parts)

    (proj / "model.3dm").write_bytes(b"3dm v2")
    before = listing()
    assert sync.version_before_change("rhino") is not None
    assert listing() == before
    assert project.status(str(proj))["added"] == []

