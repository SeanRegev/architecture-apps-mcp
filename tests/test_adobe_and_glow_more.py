"""Illustrator, InDesign and Photoshop on Windows (fake COM) and the Mac errors users can hit,
plus the parts of the blue glow that don't draw on screen."""
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import adobe, glow  # noqa: E402
from arch_apps_mcp.core import settings  # noqa: E402
from arch_apps_mcp.core.errors import BridgeError  # noqa: E402
from arch_apps_mcp.glow import apps, helper_process, markers  # noqa: E402
from arch_apps_mcp.glow import __main__ as helper  # noqa: E402
from glow_util import replace_ensure_running  # noqa: E402

REAL_PLATFORM = apps.platform


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.setattr(apps, "platform", lambda: None)
    yield


def done(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


# ------------------------------------------------------------ is the app open?
def test_is_running_on_windows(monkeypatch):
    monkeypatch.setattr(adobe, "IS_WIN", True)
    monkeypatch.setattr(adobe, "IS_MAC", False)
    seen = []
    monkeypatch.setattr(adobe.subprocess, "run",
                        lambda args, **kw: seen.append(args) or done("Photoshop.exe  1234 Console"))
    assert adobe.is_running("photoshop") and seen[0][:2] == ["tasklist", "/FI"]
    monkeypatch.setattr(adobe.subprocess, "run", lambda args, **kw: done("INFO: No tasks are running"))
    assert not adobe.is_running("photoshop")


def test_is_running_on_a_mac_and_when_asking_fails(monkeypatch):
    monkeypatch.setattr(adobe, "IS_WIN", False)
    monkeypatch.setattr(adobe, "IS_MAC", True)
    monkeypatch.setattr(adobe.subprocess, "run", lambda args, **kw: done("true\n"))
    assert adobe.is_running("illustrator")

    def broken(args, **kw):
        raise subprocess.TimeoutExpired(args, 10)

    monkeypatch.setattr(adobe.subprocess, "run", broken)
    assert adobe.is_running("illustrator") is False
    monkeypatch.setattr(adobe, "IS_MAC", False)                     # Linux: never open
    assert adobe.running() == {k: {"connected": False} for k in adobe.APPS}


# ------------------------------------------------------------ Windows (COM)
@pytest.fixture
def com(monkeypatch):
    """Fake Windows with a fake Adobe app that runs scripts by answering a fixed JSON."""
    monkeypatch.setattr(adobe, "IS_WIN", True)
    monkeypatch.setattr(adobe, "IS_MAC", False)
    monkeypatch.setattr(adobe, "is_running", lambda app: True)
    state = {"answer": json.dumps({"ok": True, "result": "done"}), "calls": [], "active": True}

    class App:
        def DoJavaScript(self, script):
            state["calls"].append(("DoJavaScript", script))
            return state["answer"]

        def DoScript(self, script, lang):
            state["calls"].append(("DoScript", lang))
            return state["answer"]

    def get_active(progid):
        if not state["active"]:
            raise OSError("not registered as active")
        return App()

    client = types.ModuleType("win32com.client")
    client.GetActiveObject = get_active
    client.Dispatch = lambda progid: state["calls"].append(("Dispatch", progid)) or App()
    pkg = types.ModuleType("win32com")
    pkg.client = client
    pythoncom = types.ModuleType("pythoncom")
    pythoncom.CoInitialize = lambda: None
    monkeypatch.setitem(sys.modules, "win32com", pkg)
    monkeypatch.setitem(sys.modules, "win32com.client", client)
    monkeypatch.setitem(sys.modules, "pythoncom", pythoncom)
    return state


def test_windows_runs_javascript_in_each_app(com):
    assert adobe.run_jsx("photoshop", "return 1;") == "done"
    assert com["calls"][-1][0] == "DoJavaScript" and "return 1;" in com["calls"][-1][1]
    adobe.run_jsx("indesign", "return 1;")
    assert com["calls"][-1] == ("DoScript", 1246973031)       # InDesign: JavaScript, not VBScript
    com["active"] = False                                      # running but not registered: attach
    adobe.run_jsx("illustrator", "return 1;")
    assert ("Dispatch", "Illustrator.Application") in com["calls"]


@pytest.mark.parametrize("answer,message", [
    ("not json at all", "Unexpected answer from Photoshop"),
    (json.dumps({"ok": False, "error": "ReferenceError: x", "line": 3}), "script error \\(line 3\\): ReferenceError"),
    (json.dumps({"ok": False, "error": "no doc"}), "script error: no doc"),
])
def test_windows_script_problems_are_explained(com, answer, message):
    com["answer"] = answer
    with pytest.raises(BridgeError, match=message):
        adobe.run_jsx("photoshop", "return x;")


def test_windows_app_that_refuses_the_script(com, monkeypatch):
    def refuse(spec, script):
        raise RuntimeError("Call was rejected by callee")

    monkeypatch.setattr(adobe, "_run_windows", refuse)
    with pytest.raises(BridgeError, match="didn't accept the script: Call was rejected"):
        adobe.run_jsx("illustrator", "return 1;")


def test_closed_app_and_unknown_platform(monkeypatch):
    monkeypatch.setattr(adobe, "IS_WIN", True)
    monkeypatch.setattr(adobe, "is_running", lambda app: False)
    with pytest.raises(BridgeError, match="Photoshop isn't open"):
        adobe.run_jsx("photoshop", "return 1;")
    monkeypatch.setattr(adobe, "IS_WIN", False)
    monkeypatch.setattr(adobe, "IS_MAC", False)
    with pytest.raises(BridgeError, match="only run on Windows and Mac"):
        adobe.run_jsx("photoshop", "return 1;")


# ------------------------------------------------------------ Mac errors
@pytest.fixture
def mac(monkeypatch):
    monkeypatch.setattr(adobe, "IS_WIN", False)
    monkeypatch.setattr(adobe, "IS_MAC", True)
    monkeypatch.setattr(adobe, "is_running", lambda app: True)


def test_mac_automation_permission_is_explained(mac, monkeypatch):
    monkeypatch.setattr(adobe.subprocess, "run", lambda args, **kw: done(
        returncode=1, stderr="execution error: Not authorized to send Apple events to Adobe Photoshop. (-1743)"))
    with pytest.raises(BridgeError, match="Privacy & Security > Automation"):
        adobe.run_jsx("photoshop", "return 1;")


def test_mac_other_errors_and_time_limit(mac, monkeypatch):
    monkeypatch.setattr(adobe.subprocess, "run", lambda args, **kw: done(returncode=1, stderr="boom"))
    with pytest.raises(BridgeError, match="InDesign reported an error: boom"):
        adobe.run_jsx("indesign", "return 1;")

    def slow(args, **kw):
        raise subprocess.TimeoutExpired(args, kw["timeout"])

    monkeypatch.setattr(adobe.subprocess, "run", slow)
    with pytest.raises(BridgeError, match="didn't finish in time"):
        adobe.run_jsx("indesign", "return 1;", timeout=1)


def test_open_file(monkeypatch, tmp_path):
    with pytest.raises(BridgeError, match="File not found"):
        adobe.open_file("illustrator", str(tmp_path / "nope.svg"))
    f = tmp_path / "plan.svg"
    f.write_text("<svg/>")
    seen = []
    monkeypatch.setattr(adobe, "run_jsx", lambda app, code: seen.append(code) or "plan.svg")
    assert adobe.open_file("illustrator", str(f)) == "plan.svg"
    assert json.dumps(str(f)) in seen[0]


# ------------------------------------------------------------ glow: the parts that don't draw
def test_glow_platform_names(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert REAL_PLATFORM() == "mac"
    monkeypatch.setattr(sys, "platform", "win32")
    assert REAL_PLATFORM() == "win"
    assert apps.apps_for("mac") == ["autocad", "rhino", "illustrator", "indesign", "photoshop"]
    assert "revit" in apps.apps_for("win")


def test_glow_working_leaves_a_marker_and_cleans_up(monkeypatch):
    monkeypatch.setenv("ARCH_APPS_GLOW", "true")
    monkeypatch.setattr(apps, "platform", lambda: "win")
    replace_ensure_running(monkeypatch, lambda: True)
    with glow.working("rhino"):
        assert list(settings.home("glow").glob("busy-rhino-*.txt"))
    assert not list(settings.home("glow").glob("busy-rhino-*.txt"))
    assert (settings.home("glow") / "active-rhino.txt").exists()       # stays on for a minute after


def test_glow_stop_wears_off(monkeypatch):
    markers.press_stop(settings.HOME, "rhino", "win")
    f = settings.HOME / "glow" / "stop-rhino.txt"
    with pytest.raises(BridgeError, match="pressed Stop"):
        glow.check_stop("rhino")
    monkeypatch.setattr(markers, "age", lambda p, now: markers.STOP_HOLD + 1)
    glow.check_stop("rhino")                                        # 20 s later: allowed again
    assert not f.exists()


def test_glow_helper_start_on_windows_is_detached(monkeypatch):
    monkeypatch.setenv("ARCH_APPS_GLOW", "true")
    monkeypatch.setattr(apps, "platform", lambda: "win")
    monkeypatch.setattr(helper_process, "_last_spawn", 0.0)
    seen = []
    monkeypatch.setattr(helper_process.subprocess, "Popen", lambda cmd, **kw: seen.append(kw))
    assert glow.ensure_running() and seen[0]["creationflags"] & 0x08000000   # no console window
    monkeypatch.setattr(helper_process, "_last_spawn", 0.0)

    def fail(cmd, **kw):
        raise OSError("no python")

    monkeypatch.setattr(helper_process.subprocess, "Popen", fail)
    assert glow.ensure_running() is False                           # never blocks the work


def test_glow_alive_file_is_touched_once_a_second(tmp_path):
    a = helper_process.AliveFile(tmp_path)
    a.touch(100.0)
    first = a.path.read_text()
    a.touch(100.5)
    assert a.path.read_text() == first
    a.touch(101.2)
    assert a.path.read_text() == f"101.2 {helper_process.BUILD}"
    helper_process.AliveFile(tmp_path / "missing").touch(5.0)                    # no folder: no crash


def test_glow_helper_logs_why_it_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr(apps, "platform", lambda: "win")

    def crash(home):
        (home / "glow" / helper_process.ALIVE_FILE).write_text("1")
        raise RuntimeError("no screen")

    monkeypatch.setitem(sys.modules, "arch_apps_mcp.glow.screen_windows", types.SimpleNamespace(run=crash))
    assert helper.main(["--home", str(tmp_path)]) == 1
    assert "no screen" in (tmp_path / "logs" / "glow.log").read_text()
    assert not (tmp_path / "glow" / helper_process.ALIVE_FILE).exists()
    monkeypatch.setattr(apps, "platform", lambda: "mac")
    drawn = []
    monkeypatch.setitem(sys.modules, "arch_apps_mcp.glow.screen_mac", types.SimpleNamespace(run=drawn.append))
    assert helper.main(["--home", str(tmp_path)]) == 0 and drawn == [tmp_path]
