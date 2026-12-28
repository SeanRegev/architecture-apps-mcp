"""The parts of the blue glow that don't draw on screen, and when it shows around AutoCAD."""
import os
import sys
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import glow  # noqa: E402
from arch_apps_mcp.core import settings  # noqa: E402
from arch_apps_mcp.core.errors import BridgeError  # noqa: E402
from arch_apps_mcp.glow import animation, apps, helper_process, layout, markers  # noqa: E402
from arch_apps_mcp.glow import __main__ as helper  # noqa: E402
from glow_util import replace_ensure_running  # noqa: E402

REAL_PLATFORM = apps.platform
REAL_ENSURE_RUNNING = helper_process.ensure_running


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.setattr(apps, "platform", lambda: None)
    monkeypatch.setattr(markers, "_cleanup_installed", True)  # no atexit/signal hooks in tests
    monkeypatch.delenv("ARCH_APPS_GLOW", raising=False)
    replace_ensure_running(monkeypatch, lambda: False)        # no helper processes either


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
    replace_ensure_running(monkeypatch, REAL_ENSURE_RUNNING)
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


# ------------------------------------------------------------ around AutoCAD, and starting the helper
def test_glow_shows_while_claude_works(tmp_path):
    home = tmp_path
    (home / "autocad").mkdir()
    (home / "glow").mkdir()
    d = home / "autocad"
    now = time.time()
    assert not markers.should_show(home, "autocad", "mac", now)
    (d / "live.txt").write_text("2 1")
    assert not markers.should_show(home, "autocad", "mac", time.time())   # live mode alone: no frame
    (d / "job-ab.busy").write_text("1")                   # a real job shows the frame
    assert markers.should_show(home, "autocad", "mac", time.time())
    os.utime(d / "live.txt", (now - 60, now - 60))     # heartbeat gone quiet during the job
    assert markers.should_show(home, "autocad", "mac", time.time())
    (d / "live.txt").unlink()                             # live mode over: a leftover job doesn't count
    assert not markers.should_show(home, "autocad", "mac", time.time())
    (home / "glow" / "active-autocad.txt").write_text(f"{os.getpid()} {now}")
    assert markers.should_show(home, "autocad", "win", time.time() + markers.LINGER - 1)
    assert not markers.should_show(home, "autocad", "win", time.time() + markers.LINGER + 1)


def test_glow_stop_button_on_mac_ends_live_mode(tmp_path):
    (tmp_path / "autocad").mkdir()
    markers.press_stop(tmp_path, "autocad", "mac")
    assert (tmp_path / "autocad" / "stop.txt").read_text() == "button\n"   # read by AutoCAD itself


def test_glow_drawing_math():
    assert all(0.60 <= animation.pulse(t / 10) <= 1.0 for t in range(60))
    assert layout.cocoa_frame({"X": 100, "Y": 50, "Width": 800, "Height": 600}, 1000, 10) == (90, 340, 820, 620)
    assert layout.edge_rects(10, 20, 110, 70, 5) == [(10, 20, 100, 5), (10, 65, 100, 5), (10, 20, 5, 50), (105, 20, 5, 50)]


def test_glow_helper_started_once(monkeypatch):
    monkeypatch.setattr(helper_process, "ensure_running", REAL_ENSURE_RUNNING)
    g = helper_process
    spawned = []
    monkeypatch.setattr(apps, "platform", lambda: "mac")
    monkeypatch.setattr(g.subprocess, "Popen", lambda cmd, **kw: spawned.append((cmd, kw)))
    monkeypatch.setattr(g, "_last_spawn", 0.0)
    assert g.ensure_running() and len(spawned) == 1
    cmd, kw = spawned[0]
    assert cmd[1:4] == ["-m", "arch_apps_mcp.glow", "--home"] and kw["start_new_session"]
    assert g.ensure_running() is False and len(spawned) == 1          # not again right away
    (settings.home("glow") / g.ALIVE_FILE).write_text(f"1 {g.BUILD}")
    monkeypatch.setattr(g, "_last_spawn", 0.0)
    assert g.ensure_running() and len(spawned) == 1                   # already running
    monkeypatch.setenv("ARCH_APPS_GLOW", "false")
    (settings.home("glow") / g.ALIVE_FILE).unlink()
    assert g.ensure_running() is False and len(spawned) == 1          # switched off


def test_glow_on_windows_marks_activity(monkeypatch):
    monkeypatch.setattr(apps, "platform", lambda: "win")
    monkeypatch.setattr(markers, "_cleanup_installed", True)
    calls = []
    replace_ensure_running(monkeypatch, lambda: calls.append(1) or True)
    marker = settings.home("glow") / "active-autocad.txt"
    markers.mark_active()
    assert marker.exists() and calls
    monkeypatch.setattr(apps, "platform", lambda: "mac")
    marker.unlink()
    markers.mark_active()                                                   # only Windows needs it
    assert not marker.exists()


def test_glow_helper_exits_cleanly_where_there_is_nothing_to_draw(tmp_path, monkeypatch):
    monkeypatch.setattr(apps, "platform", lambda: None)
    assert helper.main(["--home", str(tmp_path)]) == 0
    assert not (tmp_path / "glow" / helper_process.ALIVE_FILE).exists()
