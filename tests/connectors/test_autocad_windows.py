"""AutocadConnector on Windows, against a fake AutoCAD behind the COM interface (so it runs everywhere),
and what is the same on both systems: who it is, its tools, what it refuses."""
import subprocess
import sys

import pytest
from fakes.autocad import BUSY, ComAutocad, ComError, fresh_computer
from glow_util import replace_ensure_running
from toolcheck import Tools, golden, registered

from arch_apps_mcp.connectors import registry
from arch_apps_mcp.connectors.autocad import AutocadConnector, lisp, windows
from arch_apps_mcp.connectors.base import Document, Health, Reloaded, Saved, ToReload
from arch_apps_mcp.core import programs, settings
from arch_apps_mcp.core.errors import BridgeError
from arch_apps_mcp.glow import markers

PLAN = r"C:\work\plan.dwg"


@pytest.fixture(autouse=True)
def on_windows(tmp_path, monkeypatch):
    fresh_computer(monkeypatch, tmp_path, "win")
    monkeypatch.setattr(windows.time, "sleep", lambda s: None)


@pytest.fixture
def app():
    return AutocadConnector()


@pytest.fixture
def acad(monkeypatch):
    fake = ComAutocad(monkeypatch)
    fake.add(PLAN)
    return fake


# ------------------------------------------------------------------ who it is
def test_it_comes_first():
    assert isinstance(registry.CONNECTORS[0], AutocadConnector)


def test_its_tools_are_exactly_the_ones_claude_knows(app):
    assert registered(app) == golden("autocad_")


@pytest.mark.parametrize("code", ["_.ERASE _ALL  ", '(command "-PURGE" "A")', "(vla-delete obj)", "(entdel e)"])
def test_deleting_is_blocked(app, code):
    with pytest.raises(BridgeError, match="Blocked"):
        app.check_script(code, False)
    app.check_script(code, True)


@pytest.mark.parametrize("code", ["_.-LAYER _M A-WALL-EXT _C 7  ", "(vla-get-count (vla-get-layers doc))"])
def test_normal_work_is_allowed(app, code):
    app.check_script(code, False)


def test_starting_a_version(app, monkeypatch):
    started = []
    monkeypatch.setattr(programs, "find_installed", lambda p, version="": [version or "newest", "old"])
    monkeypatch.setattr(programs, "start", lambda target, file="": started.append(target))
    app.start()
    app.start(version="2024")
    assert started == ["newest", "2024"] and app.program.start_seconds == 120


# ------------------------------------------------------------------ is it there
def test_connected(app, acad):
    assert app.status() == {"connected": True, "version": "25.0s (LMS Tech)"}
    assert app.reachable() is True and app.health() == Health(True, True, "plan.dwg")
    assert app.check_connection() == {"status": "Connected: Claude can work in AutoCAD now.",
                                      "version": "25.0s (LMS Tech)", "tell_user": None}


@pytest.mark.parametrize("tasks,running", [("acad.exe  1234 Console", True), ("INFO: No tasks", False)])
def test_not_reachable(app, acad, monkeypatch, tasks, running):
    acad.is_open = False
    monkeypatch.setattr(subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, tasks, ""))
    state = app.status()
    assert state["connected"] is False and "isn't open" in state["note"] and "LT" in state["note"]
    assert app.reachable() is False
    step = "Press Esc or answer the dialog in AutoCAD." if running else ""
    assert app.health() == Health(False, running, step=step)
    check = app.check_connection()
    assert check["status"] == "Not connected." and "Open AutoCAD" in check["tell_user"]
    with pytest.raises(BridgeError, match="isn't open"):
        app.info()


def test_open_but_no_drawing(app, acad):
    acad.Documents.clear()
    acad.front = None
    with pytest.raises(BridgeError, match="no drawing is open"):
        app.layers()
    check = app.check_connection()
    assert check["status"] == "AutoCAD is open but not ready." and "Open a drawing" in check["tell_user"]
    assert app.health() == Health(True, True, "") and app.documents() == []


def test_autocad_that_does_not_answer(app, acad):
    acad.Documents = None
    with pytest.raises(BridgeError, match="press Esc and retry"):
        app.info()


def test_the_com_part_is_missing(app, monkeypatch):
    monkeypatch.setitem(sys.modules, "pythoncom", None)
    assert "pywin32" in app.status()["note"]


def test_retry_waits_while_autocad_is_busy():
    calls = []

    def after(failures, error):
        def call():
            calls.append(1)
            if len(calls) <= failures:
                raise error
            return "ok"
        calls.clear()
        return call

    assert windows.retry(after(2, ComError(BUSY))) == "ok" and len(calls) == 3
    with pytest.raises(ComError):                      # still busy after every try: give up
        windows.retry(after(9, ComError(BUSY)), tries=2)
    assert len(calls) == 2
    with pytest.raises(ValueError):                    # other errors are not retried
        windows.retry(after(1, ValueError("x")))
    assert len(calls) == 1


# ------------------------------------------------------------------ the blue frame
def test_work_shows_the_frame_and_respects_stop_and_looking_does_not(app, acad, monkeypatch):
    monkeypatch.setenv("ARCH_APPS_GLOW", "true")
    monkeypatch.setattr(markers, "_cleanup_installed", True)
    frames = []
    replace_ensure_running(monkeypatch, lambda: frames.append(1) or True)
    app.status(), app.health(), app.reachable(), app.documents()
    assert not frames
    app.info()
    marker = settings.HOME / "glow" / "active-autocad.txt"
    assert frames and marker.exists()
    assert "not used on Windows" in app.hand_back()["live_mode"] and not marker.exists()
    markers.press_stop(settings.HOME, "autocad", "win")
    with pytest.raises(BridgeError, match="pressed Stop"):
        app.info()
    assert app.health() == Health(True, True, "")


# ------------------------------------------------------------------ working in the drawing
def test_info_layers_entities(app, acad):
    info = app.info()
    assert info["path"] == PLAN and info["units"] == "cm" and info["layouts"] == ["Model", "A3"]
    assert info["layer_count"] == 2 and info["modelspace_entities"] == 3 and info["blocks"] == 3
    assert app.layers()[1] == {"name": "A-WALL", "color": 1, "on": True, "frozen": False,
                               "locked": True, "linetype": "Continuous"}
    everything = app.entities()
    assert everything["by_type"] == {"Line": 2, "Circle": 1} and everything["truncated"] is False
    one = app.entities("a-wall", 2)
    assert one["by_layer"] == {"A-WALL": 2} and one["scanned"] == 2 and one["truncated"] is True
    acad.front.units = 14
    assert app.info()["units"] == "INSUNITS=14"


def test_run_commands_adds_enter_and_reports_changes(app, acad):
    acad.front.busy_times = 2                      # busy at first: waits, then sends
    out = app.run_commands(["_.LINE 0,0 100,0 ", "_.CIRCLE 0,0 5"])
    assert acad.front.sent == ["_.LINE 0,0 100,0 ", "_.CIRCLE 0,0 5\n"]
    assert out == {"sent": 2, "changes": {"modelspace_entities": "3 -> 5"}}


def test_changes_lists_only_what_changed():
    assert lisp.changes({"a": 1, "b": 2}, {"a": 1, "b": 3, "c": 9}) == {"b": "2 -> 3"}
    assert windows._counts(object()) == {}         # a document that can't be read


def test_run_lisp_returns_the_value(app, acad):
    assert app.run_lisp("(+ 40 2)") == {"result": "42", "changes": {"modelspace_entities": "3 -> 4"}}
    script = next((settings.HOME / "autocad").glob("job-*.lsp"))
    assert script.read_bytes().startswith(b"\xef\xbb\xbf")  # BOM, so Hebrew text survives
    text = script.read_text(encoding="utf-8-sig")
    assert "(+ 40 2)" in text and "\\" not in text.split("(open ")[1].split(")")[0]


def test_run_lisp_problems_reach_claude(app, acad):
    acad.front.lisp_answer = "ERROR: bad argument type: numberp: nil"
    with pytest.raises(BridgeError, match="AutoCAD reported an error: bad argument type"):
        app.run_lisp("(+ nil 1)")
    acad.front.lisp_answer = None
    with pytest.raises(BridgeError, match="didn't finish within the time limit"):
        app.run_lisp("(getpoint)", timeout=0.05)


def test_capture_puts_the_view_back(app, acad):
    assert app.capture(zoom_extents=True) == b"\x89PNG fake"
    here = settings.HOME / "autocad"
    script = next(here.glob("job-*.lsp"))
    code = script.read_text(encoding="utf-8-sig")
    assert code.index('"_.ZOOM" "_E"') < code.index("PNGOUT") < code.index('"_.ZOOM" "_P"')
    assert not list(here.glob("view-*.png"))       # the picture file is cleaned up
    script.unlink()
    assert app.picture(800) == b"\x89PNG fake"     # for a version: the user's view stays as it is
    assert "ZOOM" not in next(here.glob("job-*.lsp")).read_text(encoding="utf-8-sig")


def test_open_file(app, acad, tmp_path):
    with pytest.raises(BridgeError, match="File not found"):
        app.open_file(str(tmp_path / "missing.dwg"))
    file = tmp_path / "וילה.dwg"
    file.write_bytes(b"AC1032")
    assert app.open_file(str(file)) == {"opened": str(file)} and acad.opened == [str(file)]


# ------------------------------------------------------------------ its documents
def test_documents_are_the_ones_with_a_file(app, acad):
    acad.add(r"C:\work\site.dwg", front=True, saved=False)
    acad.add("", saved=False)                      # Drawing1: never saved
    assert app.documents() == [Document(PLAN), Document(r"C:\work\site.dwg", True, True)]
    assert app.active_document() == r"C:\work\site.dwg"
    acad.add("", front=True)
    assert app.active_document() is None


def test_save_only_the_wanted_drawings(app, acad):
    for name, options in (("good", {}), ("bad", {}), ("ro", {"read_only": True}), ("odd", {}), ("other", {})):
        acad.add(f"{name}.dwg", saved=False, **options)
    good, bad, _, odd, other = acad.Documents[1:]
    bad.fail_save = Exception("disk full")
    odd.Save = lambda: None                        # AutoCAD ignored the save
    assert app.save(["good.dwg", "bad.dwg", "ro.dwg", "odd.dwg"]) == [
        Saved("good.dwg", True), Saved("bad.dwg", False, "disk full"),
        Saved("ro.dwg", False, "it is open read-only"), Saved("odd.dwg", False, "AutoCAD didn't save it")]
    assert good.Saved and not other.Saved


def test_reload_brings_back_the_users_drawing(app, acad):
    for name in ("site.dwg", "gone.dwg", "stuck.dwg"):
        acad.add(name)
    acad.add("busy.dwg", saved=False)
    acad.Documents[3].fail_close = Exception("AutoCAD is busy")
    items = [ToReload(n, n != "gone.dwg") for n in ("site.dwg", "gone.dwg", "busy.dwg", "stuck.dwg", "closed.dwg")]
    assert app.reload(items) == [
        Reloaded("site.dwg", "reloaded"), Reloaded("gone.dwg", "closed"),
        Reloaded("busy.dwg", "failed", "unsaved"), Reloaded("stuck.dwg", "failed", error="AutoCAD is busy")]
    assert acad.opened == ["site.dwg"] and acad.front.FullName == PLAN
    assert app.reload([ToReload(PLAN, True)]) == [Reloaded(PLAN, "reloaded")]  # the one in front
    assert acad.front.FullName == PLAN


# ------------------------------------------------------------------ what only a Mac needs
def test_nothing_has_to_be_let_in_on_windows(app, acad):
    app.connect()
    app.before_change()
    with app.saving(["plan.dwg"]), app.one_call():
        pass
    assert app.after_start() is None and app.running_copy() is None and app.install_addon() == []
    assert acad.front.sent == []


# ------------------------------------------------------------------ the tools
def test_the_tools_do_the_work(app, acad, tmp_path):
    tools = Tools(app)
    assert tools["autocad_info"]()["name"] == "plan.dwg" and len(tools["autocad_layers"]()) == 2
    assert tools["autocad_entities"]("A-WALL", 50)["by_type"] == {"Line": 2}
    assert tools["autocad_capture_view"](zoom_extents=True).data == b"\x89PNG fake" and tools.changes == []
    assert tools["autocad_run_commands"](["_.LINE 0,0 1,1 "])["auto_version"] == "v1"
    assert tools["autocad_run_lisp"]("(+ 1 2)", timeout_seconds=9)["result"] == "42"
    assert tools.changes == ["autocad", "autocad"]
    assert tools["autocad_check_connection"]()["tell_user"] is None
    assert "Windows" in tools["autocad_end_live"]()["live_mode"]
    file = tmp_path / "a.dwg"
    file.write_bytes(b"x")
    assert tools["autocad_open"](str(file)) == {"opened": str(file)}
    log = (settings.HOME / "logs" / "activity.log").read_text(encoding="utf-8")
    assert "autocad | run_commands" in log and "(+ 1 2)" in log and "autocad | end_live" in log


def test_the_tools_refuse_before_anything_runs(app, acad, monkeypatch):
    tools = Tools(app)
    with pytest.raises(BridgeError, match="Blocked"):
        tools["autocad_run_commands"](["_.LINE 0,0 1,1 ", "_.ERASE _ALL  "])
    with pytest.raises(BridgeError, match="Blocked"):
        tools["autocad_run_lisp"]("(entdel e)")
    assert acad.front.sent == [] and tools.changes == []
    tools["autocad_run_lisp"]("(entdel e)", allow_delete=True)
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError, match="Look only"):
        tools["autocad_run_lisp"]("(+ 1 1)", allow_delete=True)
    assert tools["autocad_info"]()["name"] == "plan.dwg"


# ------------------------------------------------------------------ what needs the user's yes, and what may be opened
@pytest.mark.parametrize("code", [
    '(command "ERASE" "ALL" "")', '(command "_.erase" ss "")', '(command "PURGE" "A" "*" "N")', "(command-s \"E\" ss \"\")",
    "_.ERASE ALL ", "E ALL ", "line 0,0 1,1\n_e last", " _.E _ALL ", "e w 0,0 9,9 ",
])
def test_deleting_needs_a_yes(code):
    with pytest.raises(BridgeError):
        AutocadConnector().check_script(code, allow_delete=False)
    AutocadConnector().check_script(code, allow_delete=True)


@pytest.mark.parametrize("code", ['(setq e (entget (entlast)))', '(command "_.LINE" "0,0" "1,1" "")',
                                  '(command "-LAYER" "M" "eraser-shelf" "")', "(setq\n e (car lst))",
                                  "_.ZOOM _E ", '(command "_.ZOOM" "_E")', "(defun f (a e l) a)"])
def test_ordinary_scripts_need_no_yes(code):
    AutocadConnector().check_script(code, allow_delete=False)


@pytest.mark.parametrize("name", ["setup.scr", "tool.lsp", "run.command", "plan.pdf"])
def test_only_drawings_are_opened(tmp_path, name):
    (tmp_path / name).write_text("x")
    with pytest.raises(BridgeError, match="can only open drawings"):
        AutocadConnector().open_file(str(tmp_path / name))
    with pytest.raises(BridgeError, match="can only open drawings"):  # nor when AutoCAD is still closed
        AutocadConnector().start(str(tmp_path / name))
