"""Tests for the blue glow around every app Claude works in (glow/): when it shows, the Stop
button, finding each app's window on Mac and Windows, and the hooks in each app's bridge."""
import importlib
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import adobe, glow, revit, rhino  # noqa: E402
from arch_apps_mcp.core import settings  # noqa: E402
from arch_apps_mcp.core.errors import BridgeError  # noqa: E402
from arch_apps_mcp.glow import animation, apps, files, helper_process, layout, markers  # noqa: E402

OTHER_APPS = ["rhino", "revit", "illustrator", "indesign", "photoshop"]


def dead_pid() -> int:
    """The PID of a process that has already ended."""
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


@pytest.fixture
def started(tmp_path, monkeypatch):
    """A temporary home and no helper process: the list notes each time it would have started."""
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_GLOW", raising=False)
    monkeypatch.setattr(apps, "platform", lambda: "win")
    starts = []
    monkeypatch.setattr(helper_process, "ensure_running", lambda: starts.append(1) or True)
    monkeypatch.setattr(markers, "_cleanup_installed", True)  # no atexit/signal hooks in the test process
    return starts


@pytest.fixture
def g(started):
    """The real markers, on the temporary home."""
    return markers


def test_every_app_has_a_frame():
    assert set(apps.APPS) == {"autocad", "rhino", "revit", "illustrator", "indesign", "photoshop"}
    assert "revit" not in apps.apps_for("mac") and len(apps.apps_for("win")) == 6
    assert apps.button_title("indesign") == "Claude is working in InDesign  ·  Stop"


@pytest.mark.parametrize("app", OTHER_APPS)
def test_frame_shows_while_a_call_runs_and_a_few_seconds_after(g, started, app):
    home = settings.HOME
    assert not g.should_show(home, app, "win")
    with g.working(app):
        assert g.should_show(home, app, "win") and g.should_show(home, app, "mac")
        assert not g.should_show(home, "autocad", "win")                 # only that app
        assert g.should_show(home, app, "win", time.time() + g.BUSY_MAX - 60)  # a long call keeps it on
    assert started
    assert not list(settings.home("glow").glob("busy-*"))                     # cleaned up after the call
    assert g.should_show(home, app, "win", time.time() + g.LINGER - 1)  # bridges Claude's thinking
    assert not g.should_show(home, app, "win", time.time() + g.LINGER + 1)  # then it fades


def test_marker_left_over_from_a_crash_is_ignored(g):
    busy = settings.home("glow") / f"busy-rhino-{dead_pid()}-0badf00d.txt"   # its server is gone
    busy.write_text("x")
    assert not g.should_show(settings.HOME, "rhino", "win")
    assert not busy.exists()                                              # and it is removed at once
    (settings.home("glow") / "busy-rhino-oldstyle.txt").write_text("x")      # no owner: counts by age
    assert g.should_show(settings.HOME, "rhino", "win")
    assert not g.should_show(settings.HOME, "rhino", "win", time.time() + g.BUSY_MAX + 1)


def test_marker_removed_even_when_the_call_fails(g):
    with pytest.raises(BridgeError):
        with g.working("rhino"):
            raise BridgeError("Rhino said no")
    assert not list(settings.home("glow").glob("busy-*"))


@pytest.mark.parametrize("plat", ["mac", "win"])
def test_stop_button_stops_claude_then_lets_go(g, plat):
    g.press_stop(settings.HOME, "photoshop", plat)
    assert not g.should_show(settings.HOME, "photoshop", plat)               # the frame goes at once
    with pytest.raises(BridgeError) as e:
        with g.working("photoshop"):
            pytest.fail("the call must not run after Stop")
    assert "pressed Stop" in str(e.value) and "Photoshop" in str(e.value) and "wait for the user" in str(e.value)
    with g.working("rhino"):                                              # other apps are not affected
        pass
    stop = settings.home("glow") / "stop-photoshop.txt"
    old = time.time() - g.STOP_HOLD - 1
    import os
    os.utime(stop, (old, old))
    with g.working("photoshop"):                                          # after a while Claude may go on
        pass
    assert not stop.exists()


def test_stop_on_windows_autocad_refuses_the_next_call(g):
    g.press_stop(settings.HOME, "autocad", "win")
    with pytest.raises(BridgeError, match="AutoCAD"):
        g.mark_active()


def test_no_frame_where_there_is_none_or_when_switched_off(g, started, monkeypatch):
    monkeypatch.setattr(apps, "platform", lambda: None)
    with g.working("rhino"):
        pass
    monkeypatch.setattr(apps, "platform", lambda: "mac")
    monkeypatch.setenv("ARCH_APPS_GLOW", "false")
    with g.working("rhino"):
        pass
    assert not started and not (settings.HOME / "glow").exists()


def test_finding_the_window_on_mac():
    def w(owner, num, width, height, layer=0):
        return {"kCGWindowOwnerName": owner, "kCGWindowNumber": num, "kCGWindowLayer": layer,
                "kCGWindowBounds": {"X": 0, "Y": 25, "Width": width, "Height": height}}
    windows = [w("Rhinoceros", 1, 300, 200), w("Rhinoceros", 2, 1400, 900), w("Rhinoceros", 3, 2000, 2000, layer=3),
               w("Adobe InDesign 2025", 4, 1200, 800), w("Adobe Illustrator", 5, 1000, 700),
               w("AutoCAD 2025", 6, 1500, 950), w("AutoCAD Plot Style Editor", 7, 1800, 1000),
               w("Finder", 8, 3000, 2000)]
    assert layout.pick_mac_window(windows, "rhino")[0] == 2          # the big one, not panels or menus
    assert layout.pick_mac_window(windows, "indesign")[0] == 4
    assert layout.pick_mac_window(windows, "illustrator")[1]["Width"] == 1000
    assert layout.pick_mac_window(windows, "autocad")[0] == 6
    assert layout.pick_mac_window(windows, "photoshop") is None
    assert layout.pick_mac_window(windows, "revit") is None


def test_finding_the_app_on_windows():
    assert apps.app_for_exe(r"C:\Program Files\McNeel\Rhino 8\System\Rhino.exe") == "rhino"
    assert apps.app_for_exe(r"C:\Program Files\Autodesk\Revit 2025\Revit.exe") == "revit"
    assert apps.app_for_exe(r"C:\Program Files\Autodesk\AutoCAD 2025\acad.exe") == "autocad"
    assert apps.app_for_exe(r"C:\Program Files\Adobe\Adobe Photoshop 2025\Photoshop.exe") == "photoshop"
    assert apps.app_for_exe(r"C:\Program Files\Adobe\Adobe InDesign 2025\InDesign.exe") == "indesign"
    assert apps.app_for_exe(r"C:\Program Files\Adobe\Adobe Illustrator 2025\Support Files\Contents\Windows\Illustrator.exe") == "illustrator"
    assert apps.app_for_exe(r"C:\Windows\explorer.exe") is None


def test_stop_button_sits_at_the_top_middle():
    x, y, w, h = layout.button_rect(100, 50, 1100)
    assert (x + w / 2, y, w, h) == (600, 56, layout.BUTTON_W, layout.BUTTON_H)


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
    monkeypatch.setattr(glow, "working", Rec)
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



# ------------------------------------------------------------ linger and marker owners
@pytest.mark.parametrize("value, expected", [(None, 8.0), ("3", 3.0), ("0", 1.0), ("-5", 1.0),
                                             ("500", 120.0), ("soon", 8.0)])
def test_linger_comes_from_the_environment_within_limits(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("ARCH_APPS_GLOW_LINGER", raising=False)
    else:
        monkeypatch.setenv("ARCH_APPS_GLOW_LINGER", value)
    try:
        assert importlib.reload(markers).LINGER == expected
    finally:
        monkeypatch.delenv("ARCH_APPS_GLOW_LINGER", raising=False)
        importlib.reload(markers)
    assert markers.LINGER == 8.0


def test_pid_alive():
    assert markers.pid_alive(os.getpid())
    assert not markers.pid_alive(0) and not markers.pid_alive(-1)
    assert not markers.pid_alive(dead_pid())


def test_active_marker_counts_only_while_its_server_lives(g):
    act = settings.home("glow") / "active-rhino.txt"
    now = time.time()
    act.write_text(f"{os.getpid()} {now}")                              # ours: alive
    assert g.should_show(settings.HOME, "rhino", "win", now + g.LINGER - 1)
    assert not g.should_show(settings.HOME, "rhino", "win", now + g.LINGER + 1)
    act.write_text(f"{dead_pid()} {now}")                                # its server is gone
    assert not g.should_show(settings.HOME, "rhino", "win")
    act.write_text("x")                                                  # older version: age only
    assert g.should_show(settings.HOME, "rhino", "win", time.time() + g.LINGER - 1)
    assert not g.should_show(settings.HOME, "rhino", "win", time.time() + g.LINGER + 1)


def test_working_marks_its_own_pid(g):
    with g.working("rhino"):
        busy = list(settings.home("glow").glob("busy-rhino-*.txt"))
        assert len(busy) == 1 and busy[0].name.startswith(f"busy-rhino-{os.getpid()}-")
        assert g._owner(busy[0]) == os.getpid()
    act = settings.home("glow") / "active-rhino.txt"
    assert act.read_text(encoding="utf-8").split()[0] == str(os.getpid())


def test_busy_marker_of_a_live_server_keeps_the_frame(g):
    busy = settings.home("glow") / f"busy-revit-{os.getpid()}-abcdef12.txt"
    busy.write_text("x")
    assert g.should_show(settings.HOME, "revit", "win", time.time() + g.BUSY_MAX - 60)
    assert busy.exists()


# ------------------------------------------------------------ AutoCAD on a Mac
def test_mac_autocad_heartbeat_and_jobs(tmp_path):
    a = tmp_path / "autocad"
    a.mkdir()
    now = time.time()
    job = a / "job-1.busy"
    job.write_text("1")
    assert not markers.should_show(tmp_path, "autocad", "mac", now)        # no live mode: job ignored
    live = a / "live.txt"
    live.write_text("2 1")
    assert markers.should_show(tmp_path, "autocad", "mac", now + 1)        # a real job: frame on
    os.utime(live, (now - 60, now - 60))                                # heartbeat old, job running
    assert markers.should_show(tmp_path, "autocad", "mac", now)
    assert not markers.should_show(tmp_path, "autocad", "mac", now + markers.JOB_MAX + 1)  # left over
    job.unlink()
    live.write_text("2 1")                                              # heartbeat only, no job
    assert not markers.should_show(tmp_path, "autocad", "mac", now + 1)


# ------------------------------------------------------------ cleanup when Claude or the server ends
def test_end_all_removes_only_this_servers_markers(g):
    d, me, other = settings.home("glow"), os.getpid(), os.getppid()
    mine = [d / f"busy-rhino-{me}-11111111.txt", d / "active-rhino.txt", d / "active-revit.txt"]
    mine[0].write_text("x")
    mine[1].write_text(f"{me} 1")
    mine[2].write_text("x")                                             # no owner: older version
    theirs = [d / f"busy-rhino-{other}-22222222.txt", d / "active-photoshop.txt", d / "stop-rhino.txt"]
    theirs[0].write_text("x")
    theirs[1].write_text(f"{other} 1")
    theirs[2].write_text("button\n")
    g.end_all()
    assert not any(f.exists() for f in mine)
    assert all(f.exists() for f in theirs)


def test_end_all_without_a_glow_folder(g):
    g.end_all()                                                          # nothing to do, no error


@pytest.fixture
def hooks(g, monkeypatch):
    """install_cleanup with recorded atexit and signal registrations."""
    monkeypatch.setattr(g, "_cleanup_installed", False)
    exits, sigs = [], {}
    monkeypatch.setattr(g.atexit, "register", lambda fn: exits.append(fn))
    monkeypatch.setattr(g.signal, "getsignal", lambda s: sigs.get(s, signal.SIG_DFL))
    monkeypatch.setattr(g.signal, "signal", lambda s, h: sigs.__setitem__(s, h))
    return exits, sigs


def test_install_cleanup_registers_once(g, hooks):
    exits, sigs = hooks
    g.install_cleanup()
    g.install_cleanup()
    assert exits == [g.end_all]
    expected = {getattr(signal, n) for n in ("SIGTERM", "SIGBREAK", "SIGHUP") if hasattr(signal, n)}
    assert set(sigs) == expected and signal.SIGTERM in sigs


def test_signal_handler_cleans_up_then_hands_on(g, hooks, monkeypatch):
    _, sigs = hooks
    previous = []
    sigs[signal.SIGTERM] = lambda s, fr: previous.append(s)             # an earlier handler
    ended = []
    monkeypatch.setattr(g, "end_all", lambda: ended.append(1))
    g.install_cleanup()
    sigs[signal.SIGTERM](signal.SIGTERM, None)
    assert ended == [1] and previous == [signal.SIGTERM]


def test_signal_handler_exits_when_there_was_no_handler(g, hooks, monkeypatch):
    _, sigs = hooks
    monkeypatch.setattr(g, "end_all", lambda: None)
    g.install_cleanup()
    with pytest.raises(SystemExit) as e:
        sigs[signal.SIGTERM](signal.SIGTERM, None)
    assert e.value.code == 128 + signal.SIGTERM


def test_install_cleanup_off_the_main_thread_does_not_raise(g, monkeypatch):
    monkeypatch.setattr(g, "_cleanup_installed", False)
    exits, errors = [], []
    monkeypatch.setattr(g.atexit, "register", lambda fn: exits.append(fn))
    before = signal.getsignal(signal.SIGTERM)

    def run():
        try:
            g.install_cleanup()                                          # real signal.signal: ValueError
        except Exception as ex:  # pragma: no cover - the failure being tested for
            errors.append(ex)
    t = threading.Thread(target=run)
    t.start()
    t.join(5)
    assert errors == [] and exits == [g.end_all]
    assert signal.getsignal(signal.SIGTERM) is before                    # left alone


def test_working_and_mark_active_install_cleanup(g, monkeypatch):
    calls = []
    monkeypatch.setattr(g, "install_cleanup", lambda: calls.append(1))
    with g.working("rhino"):
        pass
    g.mark_active()
    assert calls == [1, 1]


# ------------------------------------------------------------ AutoCAD bridge hooks
GLOWING = ["info", "layers", "entities", "run_commands", "run_lisp", "read_result", "open_file", "capture"]


def test_autocad_work_calls_glow_on_windows_only(g, monkeypatch):
    from arch_apps_mcp import autocad
    for name in GLOWING:
        assert hasattr(getattr(autocad, name), "__wrapped__"), name
    assert not hasattr(autocad.check_connection, "__wrapped__")
    seen = _record(g, monkeypatch)
    monkeypatch.setattr(autocad, "IS_WIN", True)
    with pytest.raises(BridgeError, match="No result yet"):
        autocad.read_result("nope")
    assert seen == ["autocad"]
    monkeypatch.setattr(autocad, "IS_WIN", False)
    with pytest.raises(BridgeError, match="No result yet"):
        autocad.read_result("nope")
    assert seen == ["autocad"]                                           # Mac: live mode draws it


@pytest.mark.parametrize("win", [True, False])
def test_autocad_end_live_ends_the_frame_on_both(g, monkeypatch, win):
    from arch_apps_mcp import autocad
    ended = []
    monkeypatch.setattr(glow, "end_all", lambda include_busy=True: ended.append(include_busy))
    monkeypatch.setattr(autocad, "IS_WIN", win)
    monkeypatch.setattr(autocad.mac, "end_live", lambda: {"live_mode": "off"})
    out = autocad.end_live()
    assert ended == [False]                                              # calls still running keep theirs
    assert ("not used on Windows" in out["live_mode"]) if win else out == {"live_mode": "off"}


def test_end_all_can_keep_running_calls(g):
    d = files.folder()
    mine = d / f"busy-rhino-{os.getpid()}-abc.txt"
    mine.write_text("x")
    (d / "active-rhino.txt").write_text(f"{os.getpid()} 1")
    g.end_all(include_busy=False)
    assert mine.exists() and not (d / "active-rhino.txt").exists()


def test_running_servers_long_call_keeps_the_frame(g):
    d = files.folder()
    (d / f"busy-rhino-{os.getpid()}-abc.txt").write_text("x")
    assert g.should_show(d.parent, "rhino", "win", time.time() + g.BUSY_MAX * 3)


def test_ignored_signal_stays_ignored(g, monkeypatch):
    import signal
    set_to = []
    monkeypatch.setattr(signal, "getsignal", lambda s: signal.SIG_IGN)
    monkeypatch.setattr(signal, "signal", lambda s, h: set_to.append(s))
    monkeypatch.setattr(g.atexit, "register", lambda fn: None)
    monkeypatch.setattr(g, "_cleanup_installed", False)
    g.install_cleanup()
    assert set_to == []


# ------------------------------------------------------------ the animation (pure functions)
def test_pulse_breathes_slowly_and_smoothly():
    ts = [i / 30 for i in range(30 * 10 + 1)]
    vals = [animation.pulse(t) for t in ts]
    assert all(0.60 - 1e-9 <= v <= 1.0 + 1e-9 for v in vals)
    assert min(vals) == pytest.approx(0.60) and max(vals) == pytest.approx(1.0)
    assert animation.pulse(0) == pytest.approx(animation.pulse(5)) == pytest.approx(0.60)
    assert animation.pulse(2.5) == pytest.approx(1.0)
    assert max(abs(a - b) for a, b in zip(vals, vals[1:])) < 0.02


def test_fade_ends_exactly_on_target():
    assert animation.fade(0.0, 1.0, 0) == 0.0 and animation.fade(0.0, 1.0, animation.FADE_IN) == 1.0
    assert animation.fade(1.0, 0.0, 0) == 1.0 and animation.fade(1.0, 0.0, animation.FADE_OUT) == 0.0
    assert animation.fade(0.0, 1.0, 99) == 1.0 and animation.fade(1.0, 0.0, 99) == 0.0
    assert animation.fade(0.7, 0.7, 0) == 0.7
    assert animation.fade(0.5, 1.0, animation.FADE_IN / 2) == 1.0                  # half the way: half the time
    assert animation.fade(0.5, 0.0, animation.FADE_OUT / 2) == 0.0
    assert 0.5 < animation.fade(0.5, 1.0, animation.FADE_IN / 4) < 1.0
    ups = [animation.fade(0, 1, i / 100) for i in range(100)]
    assert ups == sorted(ups)                                            # never goes back


def test_envelope_never_jumps_when_reversed():
    env = animation.Envelope()
    assert env.level(0) == 0.0
    plan = {0: True, 9: False, 24: True, 30: False}                      # frames; reversed mid-fade
    last, steps = 0.0, []
    for i in range(30 * 3 + 1):
        t = i / 30
        if i in plan:
            before = env.level(t)
            env.set(plan[i], t)
            assert env.level(t) == pytest.approx(before)                 # continuous at the switch
        lv = env.level(t)
        steps.append(abs(lv - last))
        last = lv
    assert max(steps) < 0.2 and env.level(3.0) == 0.0
    since = env.since
    env.set(False, 3.0)                                                  # same target: no restart
    assert env.since == since
