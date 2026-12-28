"""AutocadConnector on a Mac: its documents and work in the drawing, saving, the setup after a start, and
that AutoCAD never jumps forward while the user works somewhere else."""
import sys
import time
import types

import pytest
from fakes.autocad import APP, OLD_APP, LiveLoop, Mac, fresh_computer, set_up

from arch_apps_mcp import glow
from arch_apps_mcp.connectors.autocad import AutocadConnector, scripts, setup
from arch_apps_mcp.connectors.autocad.mac import app as mac_app
from arch_apps_mcp.connectors.autocad.mac import backend, connecting, folder, messages
from arch_apps_mcp.connectors.base import CantAsk, Document, Health, Reloaded, Saved, ToReload
from arch_apps_mcp.core import settings
from arch_apps_mcp.core.errors import BridgeError

PLAN = "/Users/s/Plan.dwg"


@pytest.fixture(autouse=True)
def on_a_mac(tmp_path, monkeypatch):
    fresh_computer(monkeypatch, tmp_path, "mac")
    monkeypatch.setattr(connecting, "KNOCK_WAIT", 0.3)


@pytest.fixture
def mac(monkeypatch):
    return Mac(monkeypatch)


@pytest.fixture
def app(mac):
    return AutocadConnector()


@pytest.fixture
def loop():
    running = LiveLoop(PLAN)
    yield running
    running.stop()


# ------------------------------------------------------------------ AutoCAD never jumps forward by itself
def test_looking_never_opens_fronts_or_connects_autocad(app, mac, tmp_path, monkeypatch):
    """The pilot's bug: AutoCAD is open but not connected, and came forward while she used Rhino."""
    set_up(tmp_path, monkeypatch)
    folder.path("knock-ok.txt").write_text("yes")          # connecting by itself is possible, and has worked
    for _ in range(2):
        assert app.status() == {"connected": True, "mode": "Mac: ready", "note": messages.READY}
        assert app.health() == Health(False, True, step=messages.ASK_USER)
        with pytest.raises(CantAsk) as e:
            app.reachable()
        assert app.is_running() and app.running_copy() == APP and app.active_document() is None
        with pytest.raises(BridgeError, match="there is no picture of the drawing"):
            app.picture(800)
        with app.saving(None), app.saving(["model.3dm"]):  # saving work in other apps
            pass
        app.hand_back()
    assert str(e.value) == ("Claude can't see the drawing that is open in AutoCAD right now. If it belongs to "
                            "this project, ask the user to save it first.")
    assert mac.ran and {cmd[0] for cmd in mac.ran} == {"pgrep"}
    assert not folder.path("knock.txt").exists() and not folder.path("knock.log").exists()
    app.connect()                                          # the same Mac does open it for a real step
    assert mac.opened == [["open", "-a", APP, str(folder.path(folder.HELPER))]]


def test_looking_leaves_no_folder_behind(app):
    app.status(), app.health()
    with pytest.raises(CantAsk):
        app.reachable()
    assert not settings.HOME.exists()


def test_closed(app, mac):
    mac.processes = []
    assert app.status()["note"] == messages.NOT_OPEN and app.reachable() is False
    assert app.health() == Health(False, False) and not app.is_running()
    with pytest.raises(BridgeError, match="isn't open"):
        app.before_change()
    assert not mac.opened


@pytest.mark.parametrize("code", [2, 3])
def test_macos_cant_tell(app, mac, code):
    mac.pgrep = code
    assert app.status()["note"] == messages.LIVE_HINT and app.is_running()
    with pytest.raises(CantAsk):
        app.reachable()


def test_not_installed(app, mac):
    mac.copies.clear()
    mac.processes = []
    assert app.reachable() is False and not app.is_running() and "type claude" in app.status()["note"]


# ------------------------------------------------------------------ working in the drawing
def test_work_in_live_mode(app, loop):
    assert app.status() == {"connected": True, "mode": "live mode (Mac)"}
    assert app.reachable() is True and app.health() == Health(True, True)
    info = app.info()
    assert info["path"] == PLAN and info["units"] == "cm" and info["layouts"] == ["Layout1"] and info["saved"]
    assert app.layers()[1] == {"name": "A-WALL-EXT", "color": 7, "on": False, "frozen": True, "locked": True,
                               "linetype": "Continuous"}
    counted = app.entities()
    assert counted["by_type"] == {"LINE": 8, "ARC": 2} and counted["total_in_modelspace"] == 10
    assert app.run_commands(["_.LINE 0,0 100,0  "]) == {"sent": 1, "changes": {"modelspace_entities": "10 -> 11"}}
    assert loop.jobs[-1] == '(command "_.LINE" "0,0" "100,0" "")'
    assert app.run_lisp("(setq a 1)")["result"] is True
    assert app.hand_back() == {"live_mode": "off; AutoCAD is the user's again"}


def test_handing_back_takes_the_frame_away_but_not_from_running_calls(app, monkeypatch):
    ended = []
    monkeypatch.setattr(glow, "end_all", lambda include_busy=True: ended.append(include_busy))
    assert app.hand_back() == {"live_mode": "already off"} and ended == [False]


def test_its_document(app, loop):
    loop.dbmod = 4
    assert app.documents() == [Document(PLAN, True, True)] and app.active_document() == PLAN
    assert app.save([PLAN, "/other.dwg"]) == [
        Saved(PLAN, True), Saved("/other.dwg", False, "it is no longer the drawing in front in AutoCAD")]
    assert app.documents() == [Document(PLAN, False, True)]
    loop.dbmod, loop.qsave_works = 1, False
    assert app.save([PLAN]) == [Saved(PLAN, False, "AutoCAD didn't save it (a message may be open)")]


def test_reloading_is_left_to_the_user(app, loop):
    items = [ToReload(PLAN, True), ToReload("/closed.dwg", True)]
    assert app.reload(items) == [Reloaded(PLAN, "failed", "reopen")]
    assert app.reload([ToReload(PLAN, False)]) == [Reloaded(PLAN, "failed", "close")]
    loop.dbmod = 2
    assert app.reload([ToReload(PLAN, True)]) == [Reloaded(PLAN, "failed", "unsaved")]


def test_a_drawing_without_a_file_is_no_document(app, loop, monkeypatch):
    loop.titled = 0
    assert app.documents() == [] and app.active_document() is None
    monkeypatch.setattr(loop, "_result", lambda code: "odd")
    assert app.documents() == []


def test_a_layer_name_stays_a_name():
    code = scripts.count_entities('A\\") (command "_.ERASE" "_ALL" "") (list "', 5)
    assert '(cons 8 "A\\\\\\") (command \\"_.ERASE\\"' in code
    assert '(cons 8 "LIMIT")' in scripts.count_entities("LIMIT", 5)


def test_opens_a_file_in_the_autocad_that_is_open(app, mac, tmp_path):
    file = tmp_path / "וילה.dwg"
    file.write_bytes(b"AC1032")
    with pytest.raises(BridgeError, match="File not found"):
        app.open_file(str(tmp_path / "missing.dwg"))
    mac.copies, mac.processes = [APP, OLD_APP], [f"{OLD_APP}/Contents/MacOS/AutoCAD"]
    assert app.open_file(str(file)) == {"opened": str(file)}
    assert app.start(str(file)) == OLD_APP and app.start(version="2026") == APP  # asked for by name
    mac.processes = []
    app.open_file(str(file))
    mac.copies.clear()
    app.open_file(str(file))
    assert mac.opened == [["open", "-a", OLD_APP, str(file)], ["open", "-a", OLD_APP, str(file)],
                          ["open", "-a", APP], ["open", "-a", APP, str(file)], ["open", str(file)]]


# ------------------------------------------------------------------ pictures
def window(owner, number, width, height, layer=0):
    return {"kCGWindowOwnerName": owner, "kCGWindowLayer": layer, "kCGWindowNumber": number,
            "kCGWindowBounds": {"Width": width, "Height": height}}


@pytest.fixture
def screen(monkeypatch):
    quartz = types.ModuleType("Quartz")
    quartz.kCGWindowListOptionOnScreenOnly, quartz.kCGWindowListExcludeDesktopElements = 1, 16
    quartz.kCGNullWindowID = 0
    windows = [window("Finder", 5, 3000, 2000), window("AutoCAD 2026", 41, 300, 200),
               window("AutoCAD 2026", 42, 1800, 1100), window("AutoCAD 2026", 43, 4000, 3000, layer=3),
               window("AutoCAD Plot Style Editor", 44, 5000, 3000)]
    quartz.CGWindowListCopyWindowInfo = lambda options, relative_to: windows
    monkeypatch.setitem(sys.modules, "Quartz", quartz)
    return windows


def test_picture_of_the_autocad_window(app, mac, loop, screen):
    assert app.picture(800) == b"\x89PNG-acad" and loop.jobs == []
    assert mac.ran[-1][:5] == ["screencapture", "-x", "-o", "-l", "42"] and not mac.opened
    assert app.capture(zoom_extents=True) == b"\x89PNG-acad"
    assert loop.jobs == [scripts.ZOOM_EXTENTS, scripts.ZOOM_BACK]
    assert not list(folder.path().glob("view-*"))


@pytest.mark.parametrize("why", ["no Quartz", "no window"])
def test_picture_of_the_whole_screen_when_the_window_isnt_found(app, mac, loop, screen, monkeypatch, why):
    monkeypatch.setattr(mac_app, "time", types.SimpleNamespace(sleep=lambda s: None))
    if why == "no Quartz":
        monkeypatch.setitem(sys.modules, "Quartz", None)
    screen.clear()
    app.capture()
    assert mac.opened == [["open", "-a", APP]] and mac.ran[-1][:3] == ["screencapture", "-x", "-m"]


def test_macos_does_not_allow_pictures(app, mac, loop, screen):
    mac.screen_allowed = False
    with pytest.raises(BridgeError, match="Screen & System Audio Recording"):
        app.capture(zoom_extents=True)
    assert loop.jobs[-1] == scripts.ZOOM_BACK              # the user's view is put back all the same


# ------------------------------------------------------------------ saving the project
class Watched(backend.MacAutocad):
    """Notes when Claude comes in and leaves."""

    def __init__(self, monkeypatch):
        super().__init__()
        self.live, self.log, self.problem = False, [], None
        monkeypatch.setattr(backend.live, "is_live", lambda: self.live)
        monkeypatch.setattr(self._connection, "can_knock", lambda: True)
        monkeypatch.setattr(self._connection, "ensure_live", lambda: self._step("in", True))
        monkeypatch.setattr(self._live, "hand_back", lambda: self._step("out", False))

    def _step(self, name, live):
        if self.problem:
            raise self.problem
        self.log.append(name)
        self.live = live

    def save_now(self, files=None):
        with self.saving(files):
            self.log.append("save")


@pytest.fixture
def watched(monkeypatch):
    return Watched(monkeypatch)


def test_saving_comes_in_saves_and_leaves(watched):
    watched._live._worked_at = time.time()                 # Claude already worked in AutoCAD
    watched.save_now()
    assert watched.log == ["in", "save", "out"] and not watched.live
    with pytest.raises(ValueError), watched.saving(None):
        raise ValueError("saving went wrong")
    assert watched.log[-2:] == ["in", "out"]               # and it leaves then too


def test_saving_leaves_a_connection_that_was_already_on(watched):
    watched.live = True
    watched.save_now(["a.dwg"])
    assert watched.log == ["save"] and watched.live


@pytest.mark.parametrize("files,worked,comes_in", [
    (None, False, False), (None, True, True),
    (["plans"], False, False), (["plans"], True, True),
    (["README"], False, False), ([], True, False),
    (["model.3dm"], False, False), (["model.3dm"], True, False),
    (["plans/a.DWG"], False, True), (["model.3dm", "a.dwg"], False, True),
])
def test_saving_only_comes_in_for_drawings_or_after_work_there(watched, files, worked, comes_in):
    watched._live._worked_at = time.time() if worked else 0.0
    watched.save_now(files)
    assert ("in" in watched.log) == comes_in


def test_saving_stays_out_after_the_user_took_autocad_back(watched):
    watched._live._worked_at = time.time()
    (folder.create() / "stopped.txt").write_text("key pressed")
    watched.save_now()
    assert watched.log == ["save"]


@pytest.mark.parametrize("problem,logged", [(BridgeError("no"), False), (RuntimeError("odd"), True)])
def test_saving_goes_on_when_connecting_or_leaving_fails(watched, problem, logged):
    watched.problem = problem
    watched.save_now(["a.dwg"])
    assert watched.log == ["save"]
    log = settings.HOME / "logs" / "activity.log"
    assert log.exists() is logged and (not logged or "RuntimeError: odd" in log.read_text(encoding="utf-8"))
    watched.problem = None
    with watched.saving(["a.dwg"]):
        watched.problem = problem                          # now leaving fails


# ------------------------------------------------------------------ after a start
def test_the_setup_is_finished_after_the_first_start(app, monkeypatch):
    answers = iter([[], [{"status": setup.NO_SETTINGS}], [{"status": setup.INSTALLED}]])
    waits = []
    monkeypatch.setattr(setup, "install", lambda: next(answers))
    monkeypatch.setattr(backend.time, "sleep", waits.append)
    out = app.after_start()
    assert out["setup"] == [{"status": setup.INSTALLED}] and waits == [3, 3]
    assert out["status"].startswith("started.") and "Don't ask the user to type anything" in out["status"]


def test_the_setup_gives_up_after_a_minute(app, monkeypatch):
    waits = []
    monkeypatch.setattr(setup, "install", lambda: [{"status": setup.NO_SETTINGS}])
    monkeypatch.setattr(backend.time, "sleep", waits.append)
    assert app.after_start()["setup"] == [{"status": setup.NO_SETTINGS}] and sum(waits) == 60
