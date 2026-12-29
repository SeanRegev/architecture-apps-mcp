"""Keeper: the command interface Parti calls (status, connect, done, wait-live, tools).

Most tests use made-up apps (fakes/connector.py): keeper knows no app by name. A few run the real
connectors on a pretend Windows or Mac, where no program is ever really started or asked.
"""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fakes.connector import FakeConnector, install
from glow_util import replace_ensure_running

from arch_apps_mcp import keeper
from arch_apps_mcp.app_windows import APP_WINDOWS
from arch_apps_mcp.connectors import installing, registry
from arch_apps_mcp.connectors.adobe import client as adobe_client
from arch_apps_mcp.connectors.autocad import windows as acad_windows
from arch_apps_mcp.connectors.autocad.mac import connecting, folder
from arch_apps_mcp.connectors.base import Health
from arch_apps_mcp.connectors.revit import client as revit_client
from arch_apps_mcp.connectors.rhino import client as rhino_client
from arch_apps_mcp.core import programs, settings, system
from arch_apps_mcp.core.errors import BridgeError

ALL_APPS = {"autocad", "rhino", "revit", "illustrator", "indesign", "photoshop"}
CLOSED = {"state": "closed", "step": "Press Connect to open Draw.", "document": ""}


def run_keeper(capsys, *argv) -> dict:
    assert keeper.main(list(argv)) == 0
    return json.loads(capsys.readouterr().out)


class DeskApp(FakeConnector):
    """A made-up app, as much of it as the desktop app looks at and asks for."""

    def __init__(self, name: str = "draw", label: str = "Draw"):
        super().__init__(name, label, running=False)
        self.answering = False      # Claude can reach it
        self.copies = ["C:/Fake/Draw.exe"]
        self.after = 0              # looks after starting until it answers
        self.started = 0
        self.idle = False           # what finished() gives
        self.let_in: list[bool] = []

    def health(self) -> Health:
        def look() -> Health:
            if self.started and self.after:
                self.after -= 1
                self.answering = not self.after
            if self.answering:
                return Health(True, True, "Plan.draw")
            return Health(False, self.running, step="Wake Draw up." if self.running else "")

        return self._do("health", look)

    def installed(self, version: str = "") -> list[str]:
        return self.copies

    def start(self, file: str = "", version: str = "") -> str:
        def open_it() -> str:
            self.running, self.started = True, self.started + 1
            return self.copies[0]

        return self._do("start", open_it)

    def connect(self) -> None:
        self._do("connect", lambda: None)

    def finished(self) -> bool:
        return self._do("finished", lambda: self.idle)

    def is_let_in(self) -> bool:
        return self._do("is_let_in", lambda: self.let_in.pop(0) if self.let_in else False)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    return tmp_path / "ArchApps"


@pytest.fixture
def draw(monkeypatch) -> DeskApp:
    app = DeskApp()
    install(monkeypatch, app)
    monkeypatch.setattr(installing, "_last", {})
    return app


def draw_status(capsys) -> dict:
    return run_keeper(capsys, "status")["apps"]["draw"]


# ------------------------------------------------------------------ status
def test_status_lists_the_registry_in_order(monkeypatch, capsys):
    install(monkeypatch, DeskApp("zed", "Zed"), DeskApp())
    assert list(run_keeper(capsys, "status")["apps"]) == ["zed", "draw"]


def test_a_connected_app_shows_its_document_and_no_step(draw, capsys):
    draw.running = draw.answering = True
    assert draw_status(capsys) == {"state": "connected", "step": "", "document": "Plan.draw"}


def test_a_running_app_that_is_silent_gets_its_own_step(draw, capsys):
    draw.running = True
    assert draw_status(capsys) == {"state": "needs_you", "step": "Wake Draw up.", "document": ""}


def test_running_counts_before_the_installed_copies(draw, capsys):
    draw.running, draw.copies = True, []
    assert draw_status(capsys)["state"] == "needs_you"


def test_a_closed_app(draw, capsys):
    assert draw_status(capsys) == CLOSED


def test_an_app_that_is_not_installed(draw, capsys):
    draw.copies = []
    assert draw_status(capsys) == {
        "state": "not_installed", "step": "Draw doesn't seem to be installed on this computer.", "document": ""}


def test_a_hebrew_document_name_survives(draw, capsys):
    draw.answers["health"] = Health(True, True, "תוכנית קומה.3dm")
    assert draw_status(capsys)["document"] == "תוכנית קומה.3dm"


def test_a_broken_probe_does_not_break_status(draw, capsys):
    draw.fail["health"] = RuntimeError("probe failed")
    assert draw_status(capsys) == CLOSED


def test_status_answers_within_its_budget(monkeypatch, capsys):
    silent, quick = DeskApp(), DeskApp("quick", "Quick")
    silent.delay["health"] = 3
    install(monkeypatch, silent, quick)
    monkeypatch.setattr(keeper, "STATUS_BUDGET", 0.3)
    started = time.monotonic()
    apps = run_keeper(capsys, "status")["apps"]
    assert time.monotonic() - started < 2
    assert apps["draw"] == {"state": "needs_you", "step": keeper.STEP_NO_ANSWER, "document": ""}
    assert apps["quick"]["state"] == "closed" and keeper.STATUS_BUDGET == 0.3


def test_the_time_budget():
    assert keeper.STATUS_BUDGET == 4.0


def test_status_command_prints_exactly_one_json_object(tmp_path):
    env = dict(os.environ, ARCH_APPS_HOME=str(tmp_path / "home"), ARCH_APPS_GLOW="false")
    r = subprocess.run([sys.executable, "-m", "arch_apps_mcp.keeper", "status"],
                       capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.strip().splitlines()
    assert len(lines) == 1
    assert set(json.loads(lines[0])["apps"]) == ALL_APPS


# ------------------------------------------------------------------ connect
def test_connect_opens_a_closed_app_and_waits(draw, monkeypatch, capsys):
    draw.after = 2
    monkeypatch.setattr(keeper.time, "sleep", lambda s: None)
    out = run_keeper(capsys, "connect", "draw", "--seconds", "30")
    assert out == {"state": "connected", "step": "", "document": "Plan.draw"}
    assert draw.started == 1 and not draw.asked("connect")


def test_connect_installs_the_addons_first(draw, monkeypatch, capsys):
    order = []
    monkeypatch.setattr(draw, "install_addon", lambda: order.append(draw.asked("health")) or [], raising=False)
    draw.running = draw.answering = True
    run_keeper(capsys, "connect", "draw")
    assert order == [0]


def test_a_failed_setup_does_not_block(draw, monkeypatch, capsys):
    def broken():
        raise OSError("copy failed")

    monkeypatch.setattr(draw, "install_addon", broken, raising=False)
    draw.running = draw.answering = True
    assert run_keeper(capsys, "connect", "draw")["state"] == "connected"


def test_a_connected_app_is_left_alone(draw, capsys):
    draw.running = draw.answering = True
    assert run_keeper(capsys, "connect", "draw")["state"] == "connected"
    assert not draw.asked("start") and not draw.asked("connect")


def test_connect_does_not_open_what_is_not_installed(draw, capsys):
    draw.copies = []
    assert run_keeper(capsys, "connect", "draw")["state"] == "not_installed"
    assert not draw.asked("start")


def test_connect_says_when_the_app_did_not_open(draw, capsys):
    draw.fail["start"] = OSError("blocked")
    assert run_keeper(capsys, "connect", "draw", "--seconds", "1") == {
        "state": "needs_you", "step": "Draw didn't open. Open it by hand, then press Connect again.", "document": ""}


@pytest.mark.parametrize("problem", [None, BridgeError("type claude")])
def test_connect_lets_claude_into_an_open_app_then_gives_up(draw, capsys, problem):
    draw.running = True
    if problem:
        draw.fail["connect"] = problem
    started = time.monotonic()
    out = run_keeper(capsys, "connect", "draw", "--seconds", "1")
    assert out == {"state": "needs_you", "step": "Wake Draw up.", "document": ""}
    assert time.monotonic() - started >= 0.9
    assert draw.asked("connect") == 1 and not draw.asked("start")


def test_connect_unknown_app_exits_2():
    assert keeper.main(["connect", "bogus"]) == 2


def test_unknown_command_exits_2():
    assert keeper.main(["bogus"]) == 2


# ------------------------------------------------------------------ done
def glow_marker(home: Path, name: str, text: str = "") -> Path:
    (home / "glow").mkdir(parents=True, exist_ok=True)
    marker = home / "glow" / name
    marker.write_text(text, encoding="utf-8")
    return marker


@pytest.mark.parametrize("idle", [(False, False), (True, False), (False, True)])
def test_done_hands_every_app_back(monkeypatch, capsys, idle):
    apps = DeskApp(), DeskApp("paint", "Paint")
    for app, value in zip(apps, idle, strict=True):
        app.idle = value
    install(monkeypatch, *apps)
    assert run_keeper(capsys, "done") == {"ended_live": any(idle), "released": True}
    assert [app.asked("finished") for app in apps] == [1, 1]


def test_done_drops_every_frame_but_not_running_calls(draw, home, capsys):
    other_pid = str(os.getppid())  # a live process that is not this one: the MCP server, in real use
    leftover = glow_marker(home, "active-rhino.txt")
    live = glow_marker(home, "active-draw.txt", other_pid)
    busy = glow_marker(home, f"busy-draw-{other_pid}-abcd1234.txt", other_pid)
    run_keeper(capsys, "done")
    assert not leftover.exists() and not live.exists() and busy.exists()


def test_done_survives_a_marker_it_cannot_delete(draw, home, monkeypatch, capsys):
    glow_marker(home, "active-draw.txt")
    real_unlink = Path.unlink

    def stubborn(self, *a, **k):
        if self.name.startswith("active-"):
            raise PermissionError("locked")
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", stubborn)
    assert run_keeper(capsys, "done") == {"ended_live": False, "released": True}


# ------------------------------------------------------------------ wait-live
def test_wait_live_polls_until_the_user_let_claude_in(draw, monkeypatch, capsys):
    draw.let_in = [False, False, True]
    monkeypatch.setattr(keeper.time, "sleep", lambda s: None)
    assert run_keeper(capsys, "wait-live", "--seconds", "30") == {"live": True}
    assert draw.asked("is_let_in") == 3


def test_wait_live_gives_up(draw, capsys):
    assert run_keeper(capsys, "wait-live", "--seconds", "0") == {"live": False}


# ------------------------------------------------------------------ the real connectors
class Computer:
    """A pretend computer under the real connectors: every program it would run is recorded."""

    def __init__(self):
        self.ran: list[list[str]] = []
        self.open: set[str] = set()     # program files (Windows) or app paths (Mac) that are open
        self.pgrep = 1                  # exit code when AutoCAD isn't among them

    def run(self, cmd, *a, **k):
        cmd = [str(x) for x in cmd]
        self.ran.append(cmd)
        code, out = 0, ""
        if cmd[0] == "tasklist":
            out = "".join(f"{exe} 1\n" for exe in self.open)
        elif cmd[0] == "ps":
            out = "".join(f"{app}/Contents/MacOS/x\n" for app in self.open)
        elif cmd[0] == "pgrep":
            code = 0 if any("autocad" in app for app in self.open) else self.pgrep
        elif cmd[0] == "osascript":
            out = "false\n"
        return subprocess.CompletedProcess(cmd, code, out, "")


def installed_copy(program, version: str = "") -> list[str]:
    """Every app that exists on this kind of computer is installed."""
    if system.is_windows():
        return [program.windows_exe]
    return [f"/Applications/{program.mac_window_names[0]}.app"] if program.mac else []


@pytest.fixture
def computer(monkeypatch) -> Computer:
    pc = Computer()

    def refuse(*a, **k):
        raise BridgeError("not running")

    monkeypatch.setattr(subprocess, "run", pc.run)
    monkeypatch.setattr(subprocess, "Popen", pc.run)
    monkeypatch.setattr(programs, "find_installed", installed_copy)
    for module, name in ((acad_windows, "attach"), (rhino_client, "request"), (revit_client, "send"),
                         (adobe_client, "attach")):
        monkeypatch.setattr(module, name, refuse)
    monkeypatch.setattr(installing, "install_all", lambda: [])
    replace_ensure_running(monkeypatch, lambda: pytest.fail("the glow helper must not start"))
    return pc


@pytest.fixture
def win(computer, monkeypatch) -> Computer:
    monkeypatch.setattr(system, "name", lambda: "win")
    return computer


@pytest.fixture
def mac(computer, monkeypatch) -> Computer:
    monkeypatch.setattr(system, "name", lambda: "mac")
    return computer


@pytest.mark.parametrize("kind", ["win", "mac"])
@pytest.mark.parametrize("command", ["status", "done"])
def test_status_and_done_only_look(computer, monkeypatch, home, capsys, kind, command):
    monkeypatch.setattr(system, "name", lambda: kind)
    computer.open = {"acad.exe", "Photoshop.exe", "/Applications/autocad.app"}
    run_keeper(capsys, command)
    assert not home.exists()
    looks = ("tasklist", "ps", "pgrep", "osascript")
    assert all(cmd[0] in looks and "tell application" not in " ".join(cmd) for cmd in computer.ran
               if kind == "mac" or cmd[0] != "osascript"), computer.ran


def status_of(capsys, app: str) -> dict:
    return run_keeper(capsys, "status")["apps"][app]


def test_revit_open_but_not_connected_says_always_load(win, capsys):
    win.open = {"Revit.exe"}
    assert status_of(capsys, "revit") == {
        "state": "needs_you", "step": "Reopen Revit and click Always Load.", "document": ""}


def test_revit_connected_shows_its_document(win, monkeypatch, capsys):
    monkeypatch.setattr(revit_client, "send", lambda op, payload, timeout: {"document": "Plan.rvt"})
    assert status_of(capsys, "revit") == {"state": "connected", "step": "", "document": "Plan.rvt"}


def test_rhino_is_green_only_after_a_round_trip(win, capsys):
    win.open = {"Rhino.exe"}
    assert status_of(capsys, "rhino") == {
        "state": "needs_you", "step": "Close Rhino and open it again.", "document": ""}


def test_autocad_on_windows_busy_asks_to_press_esc(win, capsys):
    win.open = {"acad.exe"}
    assert status_of(capsys, "autocad")["step"] == "Press Esc or answer the dialog in AutoCAD."


def test_an_adobe_app_that_does_not_answer(win, capsys):
    win.open = {"Photoshop.exe"}
    apps = run_keeper(capsys, "status")["apps"]
    assert apps["photoshop"] == {
        "state": "needs_you", "step": "Close Photoshop and open it again.", "document": ""}
    assert apps["indesign"] == {"state": "closed", "step": "Press Connect to open InDesign.", "document": ""}


# ------------------------------------------------------------------ AutoCAD on a Mac
ASK = "Click in AutoCAD, type claude and press Enter."


def live_mode(job: str = "", age: float = 0) -> Path:
    """AutoCAD's files while Claude is in a drawing."""
    d = folder.create()
    (d / "live.txt").write_text("2\n", encoding="utf-8")
    then = time.time() - age
    os.utime(d / "live.txt", (then, then))
    if job:
        (d / f"job-{job}.busy").write_text("", encoding="utf-8")
    return d


@pytest.mark.parametrize("opened,pgrep,state", [
    (True, 1, "needs_you"),
    (False, 1, "closed"),
    (False, 3, "needs_you"),   # macOS can't tell: calling it closed would open AutoCAD
])
def test_autocad_on_a_mac_without_live_mode(mac, capsys, opened, pgrep, state):
    mac.open, mac.pgrep = ({"/Applications/autocad.app"} if opened else set()), pgrep
    out = status_of(capsys, "autocad")
    assert out["state"] == state and (out["step"] == ASK) == (state == "needs_you")


def test_autocad_on_a_mac_in_live_mode_is_connected(mac, capsys):
    live_mode()
    assert status_of(capsys, "autocad") == {"state": "connected", "step": "", "document": ""}
    assert run_keeper(capsys, "wait-live", "--seconds", "0") == {"live": True}


def test_wait_live_without_live_mode_creates_nothing(mac, home, capsys):
    assert run_keeper(capsys, "wait-live", "--seconds", "0") == {"live": False}
    assert not home.exists()


def test_connect_knocks_on_an_open_autocad(mac, monkeypatch, capsys):
    mac.open = {"/Applications/autocad.app"}
    knocks = []
    monkeypatch.setattr(connecting.Connection, "ensure_live", lambda self: knocks.append(1) and live_mode())
    assert run_keeper(capsys, "connect", "autocad", "--seconds", "0")["step"] == ASK
    assert knocks == [1] and not [c for c in mac.ran if c[0] == "open"]


def test_done_gives_autocad_back(mac, capsys):
    d = live_mode()
    threading.Timer(0.3, (d / "live.txt").unlink).start()  # AutoCAD leaves shortly after the request
    assert run_keeper(capsys, "done") == {"ended_live": True, "released": True}
    assert (d / "stop.txt").read_text(encoding="utf-8") == "claude\n" and not mac.ran


@pytest.mark.parametrize("job,age", [("abc123", 0), ("", 60)])
def test_done_leaves_a_working_or_silent_autocad(mac, capsys, job, age):
    d = live_mode(job, age)
    assert run_keeper(capsys, "done") == {"ended_live": False, "released": True}
    assert not (d / "stop.txt").exists() and (not job or (d / f"job-{job}.busy").exists())


# ------------------------------------------------------------------ tools and the window table
def test_tools_marks_read_only(capsys):
    tools = {t["name"]: t["read_only"] for t in run_keeper(capsys, "tools")["tools"]}
    assert len(tools) == 36
    assert tools["apps_status"] is True
    assert tools["project_save"] is False


def test_every_app_and_its_frame_share_one_window_table():
    assert list(APP_WINDOWS) == list(registry.names())
    for app in registry.CONNECTORS:
        window = APP_WINDOWS[app.name]
        assert (app.label, app.program.windows_exe) == (window.label, window.exe)
        assert (app.program.mac_window_names, app.program.mac_window_skip) == (window.mac, window.mac_skip)


def test_the_frame_helper_starts_without_the_connectors():
    code = ("import sys, arch_apps_mcp.glow.__main__; "
            "print([m for m in sys.modules if m == 'mcp' or m.startswith('arch_apps_mcp.connectors')])")
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path))
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=60)
    assert r.stdout.strip() == "[]", r.stderr
