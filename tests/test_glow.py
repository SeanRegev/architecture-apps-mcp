"""Tests for the blue glow around every app Claude works in (glow.py): when it shows, the Stop
button, finding each app's window on Mac and Windows, and the hooks in each app's bridge."""
import importlib
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import adobe, glow, revit, rhino, util  # noqa: E402
from arch_apps_mcp.util import BridgeError  # noqa: E402

OTHER_APPS = ["rhino", "revit", "illustrator", "indesign", "photoshop"]


@pytest.fixture
def g(tmp_path, monkeypatch):
    """glow with the real server-side functions, a temporary home and no helper process."""
    mod = importlib.reload(glow)
    monkeypatch.setattr(util, "HOME", tmp_path / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_GLOW", raising=False)
    monkeypatch.setattr(mod, "platform", lambda: "win")
    started = []
    monkeypatch.setattr(mod, "ensure_running", lambda: started.append(1) or True)
    mod.started = started
    yield mod
    importlib.reload(glow)


def test_every_app_has_a_frame():
    assert set(glow.APPS) == {"autocad", "rhino", "revit", "illustrator", "indesign", "photoshop"}
    assert "revit" not in glow.apps_for("mac") and len(glow.apps_for("win")) == 6
    assert glow.button_title("indesign") == "Claude is working in InDesign  ·  Stop"


@pytest.mark.parametrize("app", OTHER_APPS)
def test_frame_shows_while_a_call_runs_and_a_few_seconds_after(g, app):
    home = util.HOME
    assert not g.should_show(home, app, "win")
    with g.working(app):
        assert g.should_show(home, app, "win") and g.should_show(home, app, "mac")
        assert not g.should_show(home, "autocad", "win")                 # only that app
        assert g.should_show(home, app, "win", time.time() + 600)         # a long call keeps it on
    assert g.started
    assert not list(util.home("glow").glob("busy-*"))                     # cleaned up after the call
    assert g.should_show(home, app, "win", time.time() + 50)
    assert not g.should_show(home, app, "win", time.time() + 70)


def test_marker_left_over_from_a_crash_is_ignored(g):
    (util.home("glow") / "busy-rhino-dead.txt").write_text("x")
    assert g.should_show(util.HOME, "rhino", "win")
    assert not g.should_show(util.HOME, "rhino", "win", time.time() + 2 * 3600)


def test_marker_removed_even_when_the_call_fails(g):
    with pytest.raises(BridgeError):
        with g.working("rhino"):
            raise BridgeError("Rhino said no")
    assert not list(util.home("glow").glob("busy-*"))


@pytest.mark.parametrize("plat", ["mac", "win"])
def test_stop_button_stops_claude_then_lets_go(g, plat):
    g.press_stop(util.HOME, "photoshop", plat)
    assert not g.should_show(util.HOME, "photoshop", plat)               # the frame goes at once
    with pytest.raises(BridgeError) as e:
        with g.working("photoshop"):
            pytest.fail("the call must not run after Stop")
    assert "pressed Stop" in str(e.value) and "Photoshop" in str(e.value) and "wait for the user" in str(e.value)
    with g.working("rhino"):                                              # other apps are not affected
        pass
    stop = util.home("glow") / "stop-photoshop.txt"
    old = time.time() - g.STOP_HOLD - 1
    import os
    os.utime(stop, (old, old))
    with g.working("photoshop"):                                          # after a while Claude may go on
        pass
    assert not stop.exists()


def test_stop_on_windows_autocad_refuses_the_next_call(g):
    g.press_stop(util.HOME, "autocad", "win")
    with pytest.raises(BridgeError, match="AutoCAD"):
        g.mark_active()


def test_no_frame_where_there_is_none_or_when_switched_off(g, monkeypatch):
    monkeypatch.setattr(g, "platform", lambda: None)
    with g.working("rhino"):
        pass
    monkeypatch.setattr(g, "platform", lambda: "mac")
    monkeypatch.setenv("ARCH_APPS_GLOW", "false")
    with g.working("rhino"):
        pass
    assert not g.started and not (util.HOME / "glow").exists()


def test_finding_the_window_on_mac():
    def w(owner, num, width, height, layer=0):
        return {"kCGWindowOwnerName": owner, "kCGWindowNumber": num, "kCGWindowLayer": layer,
                "kCGWindowBounds": {"X": 0, "Y": 25, "Width": width, "Height": height}}
    windows = [w("Rhinoceros", 1, 300, 200), w("Rhinoceros", 2, 1400, 900), w("Rhinoceros", 3, 2000, 2000, layer=3),
               w("Adobe InDesign 2025", 4, 1200, 800), w("Adobe Illustrator", 5, 1000, 700),
               w("AutoCAD 2025", 6, 1500, 950), w("AutoCAD Plot Style Editor", 7, 1800, 1000),
               w("Finder", 8, 3000, 2000)]
    assert glow.pick_mac_window(windows, "rhino")[0] == 2          # the big one, not panels or menus
    assert glow.pick_mac_window(windows, "indesign")[0] == 4
    assert glow.pick_mac_window(windows, "illustrator")[1]["Width"] == 1000
    assert glow.pick_mac_window(windows, "autocad")[0] == 6
    assert glow.pick_mac_window(windows, "photoshop") is None
    assert glow.pick_mac_window(windows, "revit") is None


def test_finding_the_app_on_windows():
    assert glow.app_for_exe(r"C:\Program Files\McNeel\Rhino 8\System\Rhino.exe") == "rhino"
    assert glow.app_for_exe(r"C:\Program Files\Autodesk\Revit 2025\Revit.exe") == "revit"
    assert glow.app_for_exe(r"C:\Program Files\Autodesk\AutoCAD 2025\acad.exe") == "autocad"
    assert glow.app_for_exe(r"C:\Program Files\Adobe\Adobe Photoshop 2025\Photoshop.exe") == "photoshop"
    assert glow.app_for_exe(r"C:\Program Files\Adobe\Adobe InDesign 2025\InDesign.exe") == "indesign"
    assert glow.app_for_exe(r"C:\Program Files\Adobe\Adobe Illustrator 2025\Support Files\Contents\Windows\Illustrator.exe") == "illustrator"
    assert glow.app_for_exe(r"C:\Windows\explorer.exe") is None


def test_stop_button_sits_at_the_top_middle():
    x, y, w, h = glow.button_rect(100, 50, 1100)
    assert (x + w / 2, y, w, h) == (600, 56, glow.BUTTON_W, glow.BUTTON_H)


# ------------------------------------------------------------ hooks in each app's bridge
def _record(g, monkeypatch):
    seen = []

    class Rec:
        def __init__(self, app):
            self.app = app

        def __enter__(self):
            seen.append(self.app)

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(g, "working", Rec)
    return seen


def test_rhino_and_revit_glow_for_work_not_for_connection_checks(g, monkeypatch):
    seen = _record(g, monkeypatch)
    monkeypatch.setattr(rhino, "socket_call", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(revit, "socket_call", lambda *a, **k: {"ok": True})
    rhino.call("ping")
    revit.call("status")
    assert seen == []
    rhino.call("run_python", code="print(1)")
    revit.call("run", {"code": "x"})
    assert seen == ["rhino", "revit"]


def test_adobe_glows_around_the_right_app(g, monkeypatch):
    seen = _record(g, monkeypatch)
    monkeypatch.setattr(adobe, "IS_WIN", False)
    monkeypatch.setattr(adobe, "IS_MAC", True)
    monkeypatch.setattr(adobe, "is_running", lambda app: True)
    monkeypatch.setattr(adobe, "_run_mac", lambda spec, script, timeout: '{"ok": true, "result": 3}')
    assert adobe.run_jsx(" InDesign ", "return 3;") == 3
    assert seen == ["indesign"]
