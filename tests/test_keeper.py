"""Keeper: the command interface Parti calls (status, connect, done, wait-live, tools).

The apps are faked: each test patches the bridge functions it needs, and util.HOME points at a
temporary folder so no real live-mode or glow files are touched.
"""
import json
import threading
from pathlib import Path

import pytest

from arch_apps_mcp import adobe, autocad, autocad_mac, installer, keeper, launcher, rhino, revit, util

ALL_APPS = {"autocad", "rhino", "revit", "illustrator", "indesign", "photoshop"}
NOT_CONNECTED = {"connected": False, "note": "not reachable"}
REAL_PROCESS_OPEN = keeper._process_open  # captured before any fixture replaces it


def run_keeper(capsys, *argv) -> dict:
    assert keeper.main(list(argv)) == 0
    return json.loads(capsys.readouterr().out)


@pytest.fixture
def fake_apps(tmp_path, monkeypatch):
    """Windows, every app installed, nothing open."""
    monkeypatch.setattr(util, "HOME", tmp_path / "ArchApps")
    monkeypatch.setattr(autocad, "IS_WIN", True)
    monkeypatch.setattr(launcher, "find", lambda app, version="": [f"C:/Fake/{app}/{app}.exe"])
    monkeypatch.setattr(installer, "install_all", lambda: [])
    monkeypatch.setattr(autocad, "running", lambda: dict(NOT_CONNECTED))
    monkeypatch.setattr(rhino, "running", lambda: dict(NOT_CONNECTED))
    monkeypatch.setattr(revit, "running", lambda: dict(NOT_CONNECTED))
    monkeypatch.setattr(adobe, "is_running", lambda app: False)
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


def test_adobe_app_state_follows_process(fake_apps, monkeypatch, capsys):
    monkeypatch.setattr(adobe, "is_running", lambda app: app == "photoshop")
    apps = run_keeper(capsys, "status")["apps"]
    assert apps["photoshop"] == {"state": "connected", "step": "", "document": ""}
    assert apps["indesign"] == {"state": "closed", "step": "Press Connect to open InDesign.", "document": ""}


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
        raise util.BridgeError("no drawing")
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
    glow_dir = util.HOME / "glow"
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
    monkeypatch.setattr(autocad_mac, "is_live", lambda: next(states))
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
