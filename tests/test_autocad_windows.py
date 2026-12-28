"""AutoCAD on Windows, without AutoCAD: a fake AutoCAD stands in for its COM automation
interface (pythoncom / win32com), so these run on every computer, Linux and Mac included."""
import re
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import autocad, launcher  # noqa: E402
from arch_apps_mcp.core import settings  # noqa: E402
from arch_apps_mcp.core.errors import BridgeError  # noqa: E402
from arch_apps_mcp.glow import apps, markers  # noqa: E402
from glow_util import replace_ensure_running  # noqa: E402

BUSY = -2147418111  # "call rejected": AutoCAD is busy for a moment


class ComError(Exception):
    def __init__(self, hresult):
        super().__init__(hresult)
        self.hresult = hresult


class Items:
    def __init__(self, items):
        self.items = list(items)

    @property
    def Count(self):
        return len(self.items)

    def Item(self, i):
        return self.items[i]


def ns(**kw):
    return types.SimpleNamespace(**kw)


class FakeDoc:
    def __init__(self):
        self.Name, self.FullName, self.Saved = "plan.dwg", r"C:\work\plan.dwg", True
        self.Layers = Items([
            ns(Name="0", color=7, LayerOn=True, Freeze=False, Lock=False, Linetype="Continuous"),
            ns(Name="A-WALL", color=1, LayerOn=True, Freeze=False, Lock=True, Linetype="Continuous"),
        ])
        self.Layouts = Items([ns(Name="Model"), ns(Name="A3")])
        self.ModelSpace = Items([
            ns(Layer="A-WALL", ObjectName="AcDbLine"),
            ns(Layer="A-WALL", ObjectName="AcDbLine"),
            ns(Layer="0", ObjectName="AcDbCircle"),
        ])
        self.Blocks = Items([1, 2, 3])
        self.sent: list[str] = []
        self.busy_times = 0          # how many calls are rejected before AutoCAD answers
        self.lisp_answer = "42"      # what the next (load "...") writes back; None = never answers

    def GetVariable(self, name):
        return {"INSUNITS": 5}[name]

    def SendCommand(self, text):
        if self.busy_times:
            self.busy_times -= 1
            raise ComError(BUSY)
        self.sent.append(text)
        m = re.match(r'\(load "(.+)"\) $', text)
        if m and self.lisp_answer is not None:
            code = Path(m.group(1)).read_text(encoding="utf-8-sig")
            out = re.search(r'\(open "(.+?)" "w"\)', code).group(1)
            png = re.search(r'"_\.PNGOUT" "(.+?)"', code)
            if png:
                Path(png.group(1)).write_bytes(b"\x89PNG fake")
            self.ModelSpace.items.append(ns(Layer="0", ObjectName="AcDbLine"))
            Path(out).write_text(self.lisp_answer, encoding="utf-8")
        elif not m:
            self.ModelSpace.items.append(ns(Layer="0", ObjectName="AcDbLine"))


class FakeApp:
    def __init__(self):
        self.doc = FakeDoc()
        self.docs = [self.doc]
        self.opened: list[str] = []
        self.Version = "25.0s (LMS Tech)"
        app = self

        class Docs:
            @property
            def Count(self):
                return len(app.docs)

            def Open(self, p):
                app.opened.append(p)

        self.Documents = Docs()

    @property
    def ActiveDocument(self):
        return self.doc


@pytest.fixture
def acad(tmp_path, monkeypatch):
    """A fake running AutoCAD on a fake Windows."""
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.setattr(autocad, "IS_WIN", True)
    monkeypatch.setattr(autocad.time, "sleep", lambda s: None)
    monkeypatch.setattr(apps, "platform", lambda: None)  # no frame in tests
    state = {"app": FakeApp()}

    def get_active(progid):
        assert progid == "AutoCAD.Application"
        if state["app"] is None:
            raise ComError(-2147221021)  # "operation unavailable": AutoCAD isn't running
        return state["app"]

    client = types.ModuleType("win32com.client")
    client.GetActiveObject = get_active
    win32com = types.ModuleType("win32com")
    win32com.client = client
    pythoncom = types.ModuleType("pythoncom")
    pythoncom.CoInitialize = lambda: None
    monkeypatch.setitem(sys.modules, "win32com", win32com)
    monkeypatch.setitem(sys.modules, "win32com.client", client)
    monkeypatch.setitem(sys.modules, "pythoncom", pythoncom)
    return state


def test_retry_waits_while_autocad_is_busy(monkeypatch):
    monkeypatch.setattr(autocad.time, "sleep", lambda s: None)
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise ComError(BUSY)
        return "ok"

    assert autocad._retry(flaky) == "ok" and len(calls) == 3
    with pytest.raises(ComError):                      # still busy after every try: give up
        autocad._retry(lambda: (_ for _ in ()).throw(ComError(BUSY)), tries=2)
    with pytest.raises(ValueError):                    # other errors are not retried
        autocad._retry(lambda: (_ for _ in ()).throw(ValueError("x")))


def test_running_and_check_when_connected(acad):
    assert autocad.running() == {"connected": True, "version": "25.0s (LMS Tech)"}
    out = autocad.check_connection()
    assert out["status"].startswith("Connected") and out["tell_user"] is None


def test_not_open_explains_in_plain_words(acad):
    acad["app"] = None
    st = autocad.running()
    assert st["connected"] is False and "isn't open" in st["note"] and "LT" in st["note"]
    out = autocad.check_connection()
    assert out["status"] == "Not connected." and "Open AutoCAD" in out["tell_user"]
    with pytest.raises(BridgeError, match="isn't open"):
        autocad.info()


def test_open_but_no_drawing(acad):
    acad["app"].docs.clear()
    with pytest.raises(BridgeError, match="no drawing is open"):
        autocad.layers()
    out = autocad.check_connection()
    assert out["status"] == "AutoCAD is open but not ready." and "Open a drawing" in out["tell_user"]


def test_autocad_that_does_not_answer(acad, monkeypatch):
    class Stuck:
        @property
        def Count(self):
            raise RuntimeError("RPC server unavailable")

    acad["app"].Documents = Stuck()
    with pytest.raises(BridgeError, match="press Esc and retry"):
        autocad.info()


def test_info_layers_entities(acad):
    info = autocad.info()
    assert info["units"] == "cm" and info["layouts"] == ["Model", "A3"]
    assert info["layer_count"] == 2 and info["modelspace_entities"] == 3 and info["blocks"] == 3
    lays = autocad.layers()
    assert lays[1] == {"name": "A-WALL", "color": 1, "on": True, "frozen": False,
                       "locked": True, "linetype": "Continuous"}
    ents = autocad.entities()
    assert ents["by_type"] == {"Line": 2, "Circle": 1} and ents["truncated"] is False
    one = autocad.entities(layer="a-wall", limit=2)
    assert one["by_layer"] == {"A-WALL": 2} and one["scanned"] == 2 and one["truncated"] is True


def test_unknown_units_are_shown_as_the_number(acad, monkeypatch):
    monkeypatch.setattr(FakeDoc, "GetVariable", lambda self, n: 14)
    assert autocad.info()["units"] == "INSUNITS=14"


def test_working_in_autocad_shows_the_frame_and_respects_stop(acad, monkeypatch):
    monkeypatch.setenv("ARCH_APPS_GLOW", "true")
    monkeypatch.setattr(apps, "platform", lambda: "win")
    replace_ensure_running(monkeypatch, lambda: True)
    autocad.info()
    assert (settings.home("glow") / "active-autocad.txt").exists()
    markers.press_stop(settings.HOME, "autocad", "win")
    with pytest.raises(BridgeError, match="pressed Stop"):
        autocad.info()


def test_run_commands_adds_enter_and_reports_changes(acad):
    acad["app"].doc.busy_times = 2                      # busy at first: waits, then sends
    out = autocad.run_commands(["_.LINE 0,0 100,0 ", "_.CIRCLE 0,0 5"])
    assert acad["app"].doc.sent == ["_.LINE 0,0 100,0 ", "_.CIRCLE 0,0 5\n"]
    assert out == {"sent": 2, "changes": {"modelspace_entities": "3 -> 5"}}


def test_changes_lists_only_what_changed():
    assert autocad.changes({"a": 1, "b": 2}, {"a": 1, "b": 3, "c": 9}) == {"b": "2 -> 3"}
    assert autocad._counts(object()) == {}               # a document that can't be read


def test_run_lisp_returns_the_value(acad):
    out = autocad.run_lisp("(+ 40 2)")
    assert out == {"result": "42", "changes": {"modelspace_entities": "3 -> 4"}}
    lsp = next(settings.home("autocad").glob("job-*.lsp"))
    assert lsp.read_bytes().startswith(b"\xef\xbb\xbf")  # BOM, so Hebrew text survives
    text = lsp.read_text(encoding="utf-8-sig")
    assert "(+ 40 2)" in text and "\\" not in text.split("(open ")[1].split(")")[0]


def test_run_lisp_error_reaches_claude(acad):
    acad["app"].doc.lisp_answer = "ERROR: bad argument type: numberp: nil"
    with pytest.raises(BridgeError, match="AutoCAD reported an error: bad argument type"):
        autocad.run_lisp("(+ nil 1)")


def test_run_lisp_time_limit(acad):
    acad["app"].doc.lisp_answer = None
    with pytest.raises(BridgeError, match="didn't finish within the time limit"):
        autocad.run_lisp("(getpoint)", timeout=0.05)


def test_read_result_before_the_script_ran(acad):
    with pytest.raises(BridgeError, match="No result yet"):
        autocad.read_result("nothing")


def test_capture_puts_the_view_back(acad):
    assert autocad.capture(zoom_extents=True) == b"\x89PNG fake"
    code = next(settings.home("autocad").glob("job-*.lsp")).read_text(encoding="utf-8-sig")
    assert code.index('"_.ZOOM" "_E"') < code.index("PNGOUT") < code.index('"_.ZOOM" "_P"')
    assert not list(settings.home("autocad").glob("view-*.png"))  # the picture file is cleaned up


def test_open_file(acad, tmp_path):
    with pytest.raises(BridgeError, match="File not found"):
        autocad.open_file(str(tmp_path / "missing.dwg"))
    f = tmp_path / "plan.dwg"
    f.write_bytes(b"AC1032")
    assert autocad.open_file(str(f)) == {"opened": str(f)}
    assert acad["app"].opened == [str(f)]


def test_open_file_on_mac_uses_the_autocad_found(monkeypatch, tmp_path):
    monkeypatch.setattr(autocad, "IS_WIN", False)
    f = tmp_path / "plan.dwg"
    f.write_bytes(b"AC1032")
    ran = []
    monkeypatch.setattr(autocad.subprocess, "run", lambda args, check: ran.append(args))
    monkeypatch.setattr(launcher, "open_copy", lambda app: None)  # none is open yet
    monkeypatch.setattr(launcher, "find", lambda app: ["/Applications/AutoCAD 2026/AutoCAD 2026.app"])
    autocad.open_file(str(f))
    monkeypatch.setattr(launcher, "find", lambda app: [])
    autocad.open_file(str(f))
    assert ran == [["open", "-a", "/Applications/AutoCAD 2026/AutoCAD 2026.app", str(f)], ["open", str(f)]]


def test_end_live_does_nothing_on_windows(acad):
    assert "not used on Windows" in autocad.end_live()["live_mode"]
