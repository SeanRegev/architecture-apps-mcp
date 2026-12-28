"""AutoCAD on a Mac: the first change is kept safe, and Claude works in the AutoCAD that is open."""
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import adobe, autocad, autocad_mac, installer, launcher, revit, rhino, server  # noqa: E402
from arch_apps_mcp.versions import sync  # noqa: E402
from arch_apps_mcp.connectors.rhino import client  # noqa: E402
from arch_apps_mcp.core import settings, system  # noqa: E402
from arch_apps_mcp.core.errors import BridgeError  # noqa: E402
from fakes.rhino import FakeRhino  # noqa: E402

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
    monkeypatch.setattr(sync, "version_before_change", lambda app: order.append("version") or {"auto_version": "a1"})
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
    monkeypatch.setattr(autocad_mac, "_worked", {"at": 0.0})
    monkeypatch.setattr(autocad_mac, "is_live", lambda: live["on"])
    monkeypatch.setattr(autocad_mac, "can_knock", lambda: True)
    monkeypatch.setattr(autocad_mac, "ensure_live", lambda: (log.append("in"), live.update(on=True)))
    monkeypatch.setattr(autocad_mac, "end_live", lambda: (log.append("out"), live.update(on=False)))
    monkeypatch.setattr(sync, "_save_documents", lambda root, files: log.append("save") or {"saved": []})
    return live, log


def test_saving_a_version_comes_in_saves_and_leaves(saving):
    live, log = saving
    autocad_mac._worked["at"] = time.time()   # Claude already worked in AutoCAD
    sync.save_documents("x")
    assert log == ["in", "save", "out"] and not live["on"]


def test_saving_leaves_a_connection_that_was_already_on(saving):
    live, log = saving
    live["on"] = True
    sync.save_documents("x")
    assert log == ["save"] and live["on"]


@pytest.mark.parametrize("files,worked,comes_in", [
    (None, False, False), (None, True, True),
    (["plans"], False, False), (["plans"], True, True),
    (["README"], False, False),
    (["model.3dm"], False, False), (["model.3dm"], True, False),
    (["plans/a.DWG"], False, True), (["model.3dm", "a.dwg"], False, True),
])
def test_saving_only_comes_in_for_drawings_or_after_work_there(saving, files, worked, comes_in):
    autocad_mac._worked["at"] = time.time() if worked else 0.0
    sync.save_documents("x", files)
    assert ("in" in saving[1]) == comes_in


def test_saving_goes_on_when_connecting_or_leaving_fails(saving, monkeypatch):
    def fail():
        raise BridgeError("no")
    autocad_mac._worked["at"] = time.time()
    monkeypatch.setattr(autocad_mac, "end_live", fail)
    assert sync.save_documents("x") == {"saved": []}
    saving[0]["on"] = False
    monkeypatch.setattr(autocad_mac, "ensure_live", fail)
    assert sync.save_documents("x") == {"saved": []}


# ------------------------------------------------------------------ work in other apps leaves AutoCAD alone
@pytest.fixture
def rhino_only(tmp_path, monkeypatch):
    """A Mac where AutoCAD is open in the background and the user works in Rhino. Every program the
    harness starts is written down."""
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    for v in ("ARCH_APPS_READ_ONLY", "ARCH_APPS_HOST", "ARCH_APPS_KEEPALIVE_MAX"):
        monkeypatch.delenv(v, raising=False)
    ran: list[list[str]] = []

    def run(cmd, **kw):
        ran.append([str(c) for c in cmd])
        out = "false" if cmd[0] == "osascript" else "123"
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, *a, **k: ran.append([str(c) for c in cmd]))
    monkeypatch.setattr(autocad, "IS_WIN", False)
    monkeypatch.setattr(launcher, "IS_WIN", False)
    monkeypatch.setattr(adobe, "IS_WIN", False)
    monkeypatch.setattr(adobe, "IS_MAC", True)
    monkeypatch.setattr(system, "name", lambda: "mac")
    monkeypatch.setattr(launcher, "find", lambda app, version="": [NEW])
    monkeypatch.setattr(installer, "LAST", [])
    monkeypatch.setattr(autocad_mac, "_worked", {"at": 0.0})
    monkeypatch.setattr(autocad_mac, "_knock", {"failed": 0})
    monkeypatch.setattr(autocad_mac, "KNOCK_WAIT", 0.0)
    (settings.home("autocad") / autocad_mac.HELPER).write_bytes(b"x")  # connecting by itself is possible

    proj = tmp_path / "villa"
    proj.mkdir()
    model = proj / "model.3dm"
    model.write_bytes(b"one")
    rh = FakeRhino()
    rh.on_mac = True
    rh.open_works = False  # opening is only answered, the model stays as it is
    rh.add(model, modified=True)
    png = tmp_path / "view.png"

    def rhino_call(op, timeout=120, **kw):
        if op == "capture":
            png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + b"\0\0\0\x01\0\0\0\x01")
            return {"path": str(png)}
        if op == "layers":
            return {"layers": []}
        return rh.request(op, timeout, **kw)

    monkeypatch.setattr(rhino, "call", rhino_call)      # the tools
    monkeypatch.setattr(client, "request", rhino_call)  # saving versions
    monkeypatch.setattr(rhino, "running", lambda: {"connected": True})
    monkeypatch.setattr(revit, "running", lambda: {"connected": False, "note": revit.NOT_RUNNING})
    return ran, proj, model


def test_work_in_rhino_never_opens_autocad(rhino_only):
    ran, proj, model = rhino_only
    server.apps_status()
    server.rhino_info()
    server.rhino_layers()
    server.rhino_run_python("result = 1")
    server.rhino_run_command("_Line 0,0 1,1")
    model.write_bytes(b"model")
    server.rhino_capture_view()
    started = server.project_save(str(proj), "first", start_project="Villa")
    model.write_bytes(b"two")
    saved = server.project_save(str(proj), "second")
    server.project_status(str(proj))
    server.project_history(str(proj))
    server.rhino_open(str(model))

    assert [c for c in ran if c[0] == "open"] == []
    for out in (started, saved):  # Claude can say that unsaved AutoCAD work isn't in the version
        skipped = [s for s in out["apps"]["skipped"] if s["app"] == "autocad"]
        assert len(skipped) == 1 and "AutoCAD" in skipped[0]["reason"]


@pytest.mark.parametrize("code", ["doc.Save()", "getattr(doc, 'Sa' + 've')()", "result = doc.Title"])
def test_look_only_runs_no_script_in_revit(monkeypatch, code):
    """A script can always find a way to change something, so none runs (same as the other apps)."""
    ran = []
    monkeypatch.setattr(server.revit, "call", lambda *a, **k: ran.append(a) or {"result": 1})
    server.revit_run_python(code)
    assert len(ran) == 1
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError, match="Look only"):
        server.revit_run_python(code)
    assert len(ran) == 1
    server.revit_info()  # reading still works
    assert len(ran) == 2
