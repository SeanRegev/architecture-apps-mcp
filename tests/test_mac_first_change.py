"""AutoCAD on a Mac: the first change is kept safe, and Claude works in the AutoCAD that is open."""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import apps_sync, autocad, autocad_mac, launcher, server, util  # noqa: E402
from arch_apps_mcp.util import BridgeError  # noqa: E402

OLD = "/Applications/Autodesk/AutoCAD 2025/AutoCAD 2025.app"
NEW = "/Applications/Autodesk/AutoCAD 2026/AutoCAD 2026.app"


@pytest.fixture
def on_mac(monkeypatch):
    steps = []
    monkeypatch.setattr(autocad, "IS_WIN", False)
    monkeypatch.setattr(launcher, "IS_WIN", False)
    monkeypatch.setattr(launcher, "find", lambda app, version="": [NEW] if version else [NEW, OLD])
    monkeypatch.setattr(autocad_mac, "running_app", lambda: OLD)
    monkeypatch.setattr(subprocess, "run", lambda cmd, **k: steps.append(cmd))
    return steps


def test_connects_before_the_automatic_version(on_mac, monkeypatch):
    order = []
    monkeypatch.setattr(autocad_mac, "ensure_live", lambda: order.append("connect"))
    monkeypatch.setattr(apps_sync, "version_before_change", lambda app: order.append("version") or {"auto_version": "a1"})
    monkeypatch.setattr(autocad, "run_lisp", lambda *a: order.append("change") or {"result": 1})
    assert server.autocad_run_lisp("(+ 1 1)")["auto_version"] == {"auto_version": "a1"}
    assert order == ["connect", "version", "change"]


def test_nothing_runs_when_the_user_is_in_a_command(on_mac, monkeypatch):
    def busy():
        raise BridgeError(autocad_mac.BUSY)
    monkeypatch.setattr(autocad_mac, "ensure_live", busy)
    monkeypatch.setattr(autocad, "run_lisp", lambda *a: pytest.fail("must not run"))
    with pytest.raises(BridgeError, match="middle of a command"):
        server.autocad_run_lisp("(+ 1 1)")


def test_works_in_the_autocad_that_is_open(on_mac, tmp_path, monkeypatch):
    dwg = tmp_path / "וילה.dwg"
    dwg.write_bytes(b"x")
    autocad.open_file(str(dwg))
    assert on_mac[-1] == ["open", "-a", OLD, str(dwg)]
    assert launcher.launch("autocad", str(dwg)) == OLD
    assert launcher.launch("autocad", "", "2026") == NEW          # asked for by name
    assert launcher.launch("rhino") == NEW                        # other apps: the newest, as before
    monkeypatch.setattr(autocad_mac, "running_app", lambda: None)
    assert launcher.launch("autocad") == NEW


@pytest.fixture
def saving(on_mac, monkeypatch):
    live, log = {"on": False}, []
    monkeypatch.setattr(autocad_mac, "is_live", lambda: live["on"])
    monkeypatch.setattr(autocad_mac, "can_knock", lambda: True)
    monkeypatch.setattr(autocad_mac, "ensure_live", lambda: (log.append("in"), live.update(on=True)))
    monkeypatch.setattr(autocad_mac, "end_live", lambda: (log.append("out"), live.update(on=False)))
    monkeypatch.setattr(apps_sync, "_save_documents", lambda root, files: log.append("save") or {"saved": []})
    return live, log


def test_saving_a_version_comes_in_saves_and_leaves(saving):
    live, log = saving
    apps_sync.save_documents("x")
    assert log == ["in", "save", "out"] and not live["on"]


def test_saving_leaves_a_connection_that_was_already_on(saving):
    live, log = saving
    live["on"] = True
    apps_sync.save_documents("x")
    assert log == ["save"] and live["on"]


@pytest.mark.parametrize("files,comes_in", [(["model.3dm"], False), (["plans/a.DWG"], True), (["plans"], True)])
def test_saving_only_comes_in_for_drawings(saving, files, comes_in):
    apps_sync.save_documents("x", files)
    assert ("in" in saving[1]) == comes_in


def test_saving_goes_on_when_connecting_or_leaving_fails(saving, monkeypatch):
    def fail():
        raise BridgeError("no")
    monkeypatch.setattr(autocad_mac, "end_live", fail)
    assert apps_sync.save_documents("x") == {"saved": []}
    saving[0]["on"] = False
    monkeypatch.setattr(autocad_mac, "ensure_live", fail)
    assert apps_sync.save_documents("x") == {"saved": []}


@pytest.mark.parametrize("code", ["doc.Save()", "doc.SaveAs('x.rvt')", "doc.SynchronizeWithCentral(a, b)",
                                  "t = DB.Transaction(doc, 'x')", "g = DB.TransactionGroup (doc)",
                                  "DB.SubTransaction(doc)", "doc.LoadFamily(p)"])
def test_look_only_in_revit_blocks_saving(monkeypatch, code):
    util.guard("revit", code, False, writes=False)  # fine when changes are allowed
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError, match="Look only"):
        util.guard("revit", code, False, writes=False)


def test_look_only_in_revit_still_reads(monkeypatch):
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    util.guard("revit", "result = [w.Name for w in DB.FilteredElementCollector(doc).OfClass(DB.Wall)]", False, writes=False)
