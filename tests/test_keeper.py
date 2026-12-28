"""Keeper: the command interface Parti calls (status, connect, done, wait-live, tools).

The apps are faked: each test patches the bridge functions it needs, and settings.HOME points at a
temporary folder so no real live-mode or glow files are touched.
"""
import json
import os
import subprocess
import sys
import threading
import time

import pytest

from arch_apps_mcp import adobe, autocad, autocad_mac, installer, keeper, launcher, rhino, revit
from arch_apps_mcp.core import errors, settings
from glow_util import replace_ensure_running

ALL_APPS = {"autocad", "rhino", "revit", "illustrator", "indesign", "photoshop"}
NOT_CONNECTED = {"connected": False, "note": "not reachable"}
REAL_PROCESS_OPEN = keeper._process_open  # captured before any fixture replaces it
REAL_ADOBE_ANSWERS = keeper._adobe_answers


def run_keeper(capsys, *argv) -> dict:
    assert keeper.main(list(argv)) == 0
    return json.loads(capsys.readouterr().out)


@pytest.fixture
def fake_apps(tmp_path, monkeypatch):
    """Windows, every app installed, nothing open."""
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.setattr(autocad, "IS_WIN", True)
    monkeypatch.setattr(launcher, "find", lambda app, version="": [f"C:/Fake/{app}/{app}.exe"])
    monkeypatch.setattr(installer, "install_all", lambda: [])
    monkeypatch.setattr(autocad, "running", lambda: dict(NOT_CONNECTED))
    monkeypatch.setattr(rhino, "running", lambda: dict(NOT_CONNECTED))
    monkeypatch.setattr(keeper, "_revit_running", lambda: dict(NOT_CONNECTED))
    monkeypatch.setattr(adobe, "is_running", lambda app: False)
    monkeypatch.setattr(keeper, "_adobe_answers", lambda app: False)
    monkeypatch.setattr(keeper, "_process_open", lambda app: False)
    return tmp_path


@pytest.fixture
def mac(fake_apps, monkeypatch):
    """Mac AutoCAD: no live mode yet (no live.txt in the fake home)."""
    monkeypatch.setattr(autocad, "IS_WIN", False)
    return fake_apps


@pytest.fixture
def autocad_live(mac):
    folder = autocad_mac.folder()
    (folder / "live.txt").write_text("2\n", encoding="utf-8")
    return folder


@pytest.fixture
def rhino_open_silent(fake_apps, monkeypatch):
    monkeypatch.setattr(keeper, "_process_open", lambda app: app == "rhino")
    return fake_apps


def test_status_lists_six_apps(fake_apps, capsys):
    out = run_keeper(capsys, "status")
    assert set(out["apps"]) == ALL_APPS


def test_rhino_green_only_after_round_trip(rhino_open_silent, capsys):
    assert run_keeper(capsys, "status")["apps"]["rhino"] == {
        "state": "needs_you", "step": "Close Rhino and open it again.", "document": ""}


def test_autocad_mac_not_live_asks_one_line(mac, monkeypatch, capsys):
    monkeypatch.setattr(keeper, "_process_open", lambda app: app == "autocad")
    a = run_keeper(capsys, "status")["apps"]["autocad"]
    assert a["state"] == "needs_you" and a["step"] == "Click in AutoCAD, type claude and press Enter."


def test_not_installed_when_launcher_finds_nothing(fake_apps, monkeypatch, capsys):
    monkeypatch.setattr(launcher, "find", lambda app, version="": [])
    revit_state = run_keeper(capsys, "status")["apps"]["revit"]
    assert revit_state["state"] == "not_installed"
    assert revit_state["step"] == "Revit doesn't seem to be installed on this computer."


def test_status_with_hebrew_document_name(fake_apps, monkeypatch, capsys):
    monkeypatch.setattr(rhino, "running", lambda: {"connected": True, "document": "תוכנית קומה.3dm"})
    assert run_keeper(capsys, "status")["apps"]["rhino"]["document"] == "תוכנית קומה.3dm"


def test_connected_app_has_empty_step(fake_apps, monkeypatch, capsys):
    monkeypatch.setattr(rhino, "running", lambda: {"connected": True, "document": "Plan.3dm"})
    assert run_keeper(capsys, "status")["apps"]["rhino"] == {
        "state": "connected", "step": "", "document": "Plan.3dm"}


def test_revit_open_but_not_connected_says_always_load(fake_apps, monkeypatch, capsys):
    monkeypatch.setattr(keeper, "_process_open", lambda app: app == "revit")
    assert run_keeper(capsys, "status")["apps"]["revit"] == {
        "state": "needs_you", "step": "Reopen Revit and click Always Load.", "document": ""}


def test_autocad_windows_connected_shows_drawing_name(fake_apps, monkeypatch, capsys):
    monkeypatch.setattr(autocad, "running", lambda: {"connected": True, "version": "25"})
    monkeypatch.setattr(keeper, "_acad_doc_name", lambda: "Plan.dwg")
    assert run_keeper(capsys, "status")["apps"]["autocad"] == {
        "state": "connected", "step": "", "document": "Plan.dwg"}


def test_autocad_windows_open_but_silent_asks_to_press_esc(fake_apps, monkeypatch, capsys):
    monkeypatch.setattr(keeper, "_process_open", lambda app: app == "autocad")
    assert run_keeper(capsys, "status")["apps"]["autocad"]["step"] == (
        "Press Esc or answer the dialog in AutoCAD.")


def test_adobe_needs_a_real_answer_not_just_a_process(fake_apps, monkeypatch, capsys):
    monkeypatch.setattr(adobe, "is_running", lambda app: app == "photoshop")
    monkeypatch.setattr(keeper, "_adobe_answers", lambda app: False)  # open, but the script fails
    apps = run_keeper(capsys, "status")["apps"]
    assert apps["photoshop"] == {"state": "needs_you", "step": "Close Photoshop and open it again.", "document": ""}
    assert apps["indesign"] == {"state": "closed", "step": "Press Connect to open InDesign.", "document": ""}


def test_adobe_connected_after_a_real_round_trip(fake_apps, monkeypatch, capsys):
    monkeypatch.setattr(adobe, "is_running", lambda app: app == "photoshop")
    monkeypatch.setattr(keeper, "_adobe_answers", lambda app: app == "photoshop")
    assert run_keeper(capsys, "status")["apps"]["photoshop"] == {"state": "connected", "step": "", "document": ""}


def test_adobe_round_trip_runs_trivial_script_without_glow(fake_apps, monkeypatch):
    seen = []
    monkeypatch.setattr(keeper, "_adobe_answers", REAL_ADOBE_ANSWERS)
    monkeypatch.setattr(adobe, "IS_WIN", True)
    monkeypatch.setattr(adobe, "_run_windows", lambda spec, script: seen.append(script) or '{"ok":true,"result":1}')
    replace_ensure_running(monkeypatch, lambda: pytest.fail("the probe must not start the glow"))
    assert REAL_ADOBE_ANSWERS("photoshop") is True
    assert seen and "__s" in seen[0]


def test_adobe_round_trip_failure_is_not_connected(fake_apps, monkeypatch):
    monkeypatch.setattr(adobe, "IS_WIN", True)
    def broken(spec, script):
        raise RuntimeError("COM refused")
    monkeypatch.setattr(adobe, "_run_windows", broken)
    assert REAL_ADOBE_ANSWERS("photoshop") is False


def test_adobe_round_trip_gives_up_after_probe_seconds(fake_apps, monkeypatch):
    monkeypatch.setattr(adobe, "IS_WIN", True)
    monkeypatch.setattr(keeper, "PROBE_SECONDS", 0.2)
    monkeypatch.setattr(adobe, "_run_windows", lambda spec, script: time.sleep(5))
    started = time.monotonic()
    assert REAL_ADOBE_ANSWERS("photoshop") is False
    assert time.monotonic() - started < 3


def test_adobe_round_trip_is_false_off_windows_and_mac(fake_apps, monkeypatch):
    monkeypatch.setattr(adobe, "IS_WIN", False)
    monkeypatch.setattr(adobe, "IS_MAC", False)
    assert REAL_ADOBE_ANSWERS("photoshop") is False


def test_connect_adobe_waits_for_a_real_answer(fake_apps, monkeypatch, capsys):
    launched, polls = [], {"n": 0}

    def fake_launch(app, file="", version=""):
        launched.append(app)
        return "C:/Fake/photoshop.exe"

    def answers(app):
        if not launched:
            return False
        polls["n"] += 1
        return polls["n"] >= 2

    monkeypatch.setattr(launcher, "launch", fake_launch)
    monkeypatch.setattr(adobe, "is_running", lambda app: bool(launched))
    monkeypatch.setattr(keeper, "_adobe_answers", answers)
    out = run_keeper(capsys, "connect", "photoshop", "--seconds", "10")
    assert out["state"] == "connected" and launched == ["photoshop"]


def test_mac_autocad_live_is_connected(mac, autocad_live, capsys):
    a = run_keeper(capsys, "status")["apps"]["autocad"]
    assert a["state"] == "connected" and a["step"] == ""


def test_broken_probe_does_not_break_status(fake_apps, monkeypatch, capsys):
    def boom():
        raise RuntimeError("probe failed")
    monkeypatch.setattr(rhino, "running", boom)
    assert run_keeper(capsys, "status")["apps"]["rhino"]["state"] == "closed"


def test_acad_doc_name_is_blank_when_no_drawing(fake_apps, monkeypatch):
    def no_doc():
        raise errors.BridgeError("no drawing")
    monkeypatch.setattr(autocad, "_doc", no_doc)
    assert keeper._acad_doc_name() == ""


def test_process_open_windows_uses_tasklist(fake_apps, monkeypatch):
    import subprocess as sp
    monkeypatch.setattr(launcher, "IS_WIN", True)
    monkeypatch.setattr(launcher, "find", lambda app, version="": ["C:/Autodesk/AutoCAD 2026/acad.exe"])
    monkeypatch.setattr(sp, "run", lambda *a, **k: type("R", (), {"stdout": "acad.exe  1234 Console"})())
    assert REAL_PROCESS_OPEN("autocad") is True


def test_process_open_mac_uses_pgrep(fake_apps, monkeypatch):
    import subprocess as sp
    monkeypatch.setattr(launcher, "IS_WIN", False)
    monkeypatch.setattr(launcher, "find", lambda app, version="": ["/Applications/Rhino 8.app"])
    monkeypatch.setattr(sp, "run", lambda *a, **k: type("R", (), {"returncode": 0})())
    assert REAL_PROCESS_OPEN("rhino") is True


@pytest.mark.parametrize("code,is_open", [(0, True), (1, False), (3, True)])   # 3: macOS can't tell
def test_process_open_autocad_on_a_mac(fake_apps, monkeypatch, code, is_open):
    import subprocess as sp
    monkeypatch.setattr(launcher, "IS_WIN", False)
    monkeypatch.setattr(launcher, "find", lambda app, version="": ["/Applications/Autodesk/AutoCAD 2026.app"])
    monkeypatch.setattr(sp, "run", lambda *a, **k: type("R", (), {"returncode": code})())
    assert REAL_PROCESS_OPEN("autocad") is is_open


def test_process_open_false_without_copy_or_on_error(fake_apps, monkeypatch):
    import subprocess as sp
    monkeypatch.setattr(launcher, "find", lambda app, version="": [])
    assert REAL_PROCESS_OPEN("rhino") is False
    monkeypatch.setattr(launcher, "find", lambda app, version="": ["C:/Rhino/Rhino.exe"])
    monkeypatch.setattr(launcher, "IS_WIN", True)

    def broken(*a, **k):
        raise OSError("no tasklist")
    monkeypatch.setattr(sp, "run", broken)
    assert REAL_PROCESS_OPEN("rhino") is False


def test_connect_opens_closed_app_and_waits(fake_apps, monkeypatch, capsys):
    launched, polls = [], {"n": 0}

    def fake_launch(app, file="", version=""):
        launched.append(app)
        return "C:/Fake/rhino.exe"

    def fake_running():
        if not launched:
            return dict(NOT_CONNECTED)
        polls["n"] += 1
        return {"connected": polls["n"] >= 2, "document": "Plan.3dm"}

    monkeypatch.setattr(launcher, "launch", fake_launch)
    monkeypatch.setattr(rhino, "running", fake_running)
    out = run_keeper(capsys, "connect", "rhino", "--seconds", "10")
    assert out == {"state": "connected", "step": "", "document": "Plan.3dm"}
    assert launched == ["rhino"]


def test_connect_gives_up_after_seconds(rhino_open_silent, monkeypatch, capsys):
    monkeypatch.setattr(launcher, "launch", lambda *a, **k: pytest.fail("must not open a running app"))
    out = run_keeper(capsys, "connect", "rhino", "--seconds", "1")
    assert out == {"state": "needs_you", "step": "Close Rhino and open it again.", "document": ""}


def test_connect_returns_at_once_when_connected(fake_apps, monkeypatch, capsys):
    monkeypatch.setattr(rhino, "running", lambda: {"connected": True, "document": ""})
    monkeypatch.setattr(launcher, "launch", lambda *a, **k: pytest.fail("already open"))
    assert run_keeper(capsys, "connect", "rhino")["state"] == "connected"


def test_connect_installs_addons_first(fake_apps, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(installer, "install_all", lambda: calls.append(1) or [])
    monkeypatch.setattr(rhino, "running", lambda: {"connected": True, "document": ""})
    run_keeper(capsys, "connect", "rhino")
    assert calls == [1]


def test_connect_not_installed_does_not_open(fake_apps, monkeypatch, capsys):
    monkeypatch.setattr(launcher, "find", lambda app, version="": [])
    monkeypatch.setattr(launcher, "launch", lambda *a, **k: pytest.fail("not installed"))
    out = run_keeper(capsys, "connect", "revit")
    assert out["state"] == "not_installed"


def test_connect_reports_launch_failure(fake_apps, monkeypatch, capsys):
    def failing(*a, **k):
        raise OSError("blocked")
    monkeypatch.setattr(launcher, "launch", failing)
    out = run_keeper(capsys, "connect", "rhino", "--seconds", "1")
    assert out["state"] == "needs_you"
    assert out["step"] == "Rhino didn't open. Open it by hand, then press Connect again."


def test_connect_unknown_app_exits_2(capsys):
    assert keeper.main(["connect", "bogus"]) == 2


def test_done_ends_live_and_releases_glow(autocad_live, tmp_path, capsys):
    glow_dir = settings.HOME / "glow"
    glow_dir.mkdir(parents=True)
    (glow_dir / "active-rhino.txt").write_text("", encoding="utf-8")  # no owner: this server's leftover
    # AutoCAD hands the drawing back: it removes live.txt shortly after the stop request.
    threading.Timer(0.3, (autocad_live / "live.txt").unlink).start()
    out = run_keeper(capsys, "done")
    assert out == {"ended_live": True, "released": True}
    assert (autocad_live / "stop.txt").exists()
    assert not list(glow_dir.glob("active-*.txt"))


def test_done_leaves_running_job(autocad_live, capsys):
    busy = autocad_live / "job-abc123.busy"
    busy.write_text("", encoding="utf-8")
    out = run_keeper(capsys, "done")
    assert out == {"ended_live": False, "released": True}
    assert not (autocad_live / "stop.txt").exists()
    assert busy.exists()


def test_done_is_harmless_when_nothing_runs(mac, capsys):
    assert run_keeper(capsys, "done") == {"ended_live": False, "released": True}


def test_wait_live_reports_live_mode(autocad_live, capsys):
    assert run_keeper(capsys, "wait-live", "--seconds", "0") == {"live": True}


def test_wait_live_gives_up_when_not_live(mac, capsys):
    assert run_keeper(capsys, "wait-live", "--seconds", "0") == {"live": False}


def test_wait_live_polls_until_live(mac, monkeypatch, capsys):
    states = iter([False, False, True])
    monkeypatch.setattr(keeper, "_mac_live", lambda: next(states))
    monkeypatch.setattr(keeper.time, "sleep", lambda s: None)
    assert run_keeper(capsys, "wait-live", "--seconds", "30") == {"live": True}


def test_tools_marks_read_only(capsys):
    tools = {t["name"]: t["read_only"] for t in run_keeper(capsys, "tools")["tools"]}
    assert len(tools) == 36
    assert tools["apps_status"] is True
    assert tools["project_save"] is False


def test_unknown_command_exits_2():
    assert keeper.main(["bogus"]) == 2


def test_connect_survives_setup_error(fake_apps, monkeypatch, capsys):
    def broken_setup():
        raise RuntimeError("copy failed")
    monkeypatch.setattr(installer, "install_all", broken_setup)
    monkeypatch.setattr(rhino, "running", lambda: {"connected": True, "document": ""})
    assert run_keeper(capsys, "connect", "rhino")["state"] == "connected"


def test_process_open_for_adobe_asks_adobe(fake_apps, monkeypatch):
    monkeypatch.setattr(adobe, "is_running", lambda app: app == "photoshop")
    assert REAL_PROCESS_OPEN("photoshop") is True
    assert REAL_PROCESS_OPEN("indesign") is False


def test_done_removes_active_marker_of_another_live_pid_and_keeps_busy(autocad_live, capsys):
    glow_dir = settings.HOME / "glow"
    glow_dir.mkdir(parents=True)
    other_pid = str(os.getppid())  # a live process that is not this one: the MCP server, in real use
    active = glow_dir / "active-rhino.txt"
    busy = glow_dir / f"busy-rhino-{other_pid}-abcd1234.txt"
    active.write_text(other_pid + "\n", encoding="utf-8")
    busy.write_text(other_pid + "\n", encoding="utf-8")
    run_keeper(capsys, "done")
    assert not active.exists()
    assert busy.exists()


def test_done_never_starts_glow_or_asks_is_live(autocad_live, monkeypatch, capsys):
    replace_ensure_running(monkeypatch, lambda: pytest.fail("done must not start the glow helper"))
    monkeypatch.setattr(autocad_mac, "is_live", lambda: pytest.fail("done must not call is_live()"))
    threading.Timer(0.3, (autocad_live / "live.txt").unlink).start()
    assert run_keeper(capsys, "done") == {"ended_live": True, "released": True}


def test_status_never_starts_glow_or_creates_folders(mac, monkeypatch, capsys):
    replace_ensure_running(monkeypatch, lambda: pytest.fail("status must not start the glow helper"))
    monkeypatch.setattr(keeper, "_process_open", lambda app: False)
    run_keeper(capsys, "status")
    assert not settings.HOME.exists()


def test_status_returns_within_budget_when_an_app_is_silent(fake_apps, monkeypatch, capsys):
    def silent():
        time.sleep(10)
        return dict(NOT_CONNECTED)
    monkeypatch.setattr(rhino, "running", silent)
    started = time.monotonic()
    out = run_keeper(capsys, "status")
    assert time.monotonic() - started < 5
    assert out["apps"]["rhino"] == {"state": "needs_you", "document": "",
                                    "step": keeper.STEP_NO_ANSWER}
    assert set(out["apps"]) == ALL_APPS


def test_status_command_prints_exactly_one_json_object(tmp_path):
    env = dict(os.environ, ARCH_APPS_HOME=str(tmp_path / "home"), ARCH_APPS_GLOW="false")
    r = subprocess.run([sys.executable, "-m", "arch_apps_mcp.keeper", "status"],
                       capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.strip().splitlines()
    assert len(lines) == 1
    assert set(json.loads(lines[0])["apps"]) == ALL_APPS


def test_revit_connected_shows_its_document(fake_apps, monkeypatch, capsys):
    monkeypatch.setattr(keeper, "_revit_running", lambda: {"connected": True, "document": "Plan.rvt"})
    assert run_keeper(capsys, "status")["apps"]["revit"] == {
        "state": "connected", "step": "", "document": "Plan.rvt"}


def test_revit_probe_reports_not_connected_when_nothing_listens(monkeypatch):
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    free_port = s.getsockname()[1]
    s.close()  # nothing listens here now
    monkeypatch.setattr(revit, "PORT", free_port)
    out = keeper._revit_running()
    assert out["connected"] is False and "isn't connected" in out["note"]


def test_done_survives_a_marker_it_cannot_delete(mac, monkeypatch, capsys):
    glow_dir = settings.HOME / "glow"
    glow_dir.mkdir(parents=True)
    (glow_dir / "active-rhino.txt").write_text("", encoding="utf-8")
    real_unlink = type(glow_dir).unlink

    def stubborn(self, *a, **k):
        if self.name.startswith("active-"):
            raise PermissionError("locked")
        return real_unlink(self, *a, **k)
    monkeypatch.setattr(type(glow_dir), "unlink", stubborn)
    assert run_keeper(capsys, "done") == {"ended_live": False, "released": True}
