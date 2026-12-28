"""Tests that run without the real apps: fake Rhino modules, a fake Revit web
address, a fake AppleScript runner, and Node standing in for ExtendScript."""
import importlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ADDONS = ROOT / "server" / "src" / "arch_apps_mcp" / "addons"
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import adobe, autocad, revit, rhino  # noqa: E402
from arch_apps_mcp.core import files, settings  # noqa: E402
from arch_apps_mcp.core.errors import BridgeError  # noqa: E402
from arch_apps_mcp.core.safety import guard  # noqa: E402


# ------------------------------------------------------------ safety guard
@pytest.mark.parametrize("app,code", [
    ("autocad", "_.ERASE _ALL  "), ("autocad", "(command \"-PURGE\" \"A\")"),
    ("autocad", "(vla-delete obj)"), ("rhino", "rs.DeleteObjects(ids)"),
    ("rhino", "_SelAll _Delete"), ("revit", "doc.Delete(el.Id)"),
    ("adobe", "doc.layers[0].remove();"), ("adobe", "d.close(SaveOptions.DONOTSAVECHANGES)"),
    ("rhino", "import os; os.remove('x')"),
])
def test_guard_blocks_deletes(app, code):
    with pytest.raises(BridgeError):
        guard(app, code, allow_delete=False)
    guard(app, code, allow_delete=True)


@pytest.mark.parametrize("app,code", [
    ("autocad", "_.-LAYER _M A-WALL-EXT _C 7  "), ("rhino", "rs.AddLayer('Walls')"),
    ("revit", "p.Set('60')"), ("adobe", "doc.layers.add().name='text';"),
    ("autocad", "(setq n (vla-get-count (vla-get-layers doc)))"),
])
def test_guard_allows_normal_work(app, code):
    guard(app, code, allow_delete=False)


def test_read_only(monkeypatch):
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError):
        guard("rhino", "rs.AddLayer('x')", False)
    with pytest.raises(BridgeError):
        guard("revit", "result = doc.Title", False)  # any script could change something


def test_backup(tmp_path):
    f = tmp_path / "plan.dwg"
    f.write_bytes(b"abc")
    out = files.backup_file(str(f))
    assert Path(out["backup"]).read_bytes() == b"abc" and "_backup-" in out["backup"]
    with pytest.raises(BridgeError):
        files.backup_file(str(tmp_path / "missing.dwg"))


# ------------------------------------------------------------ Rhino (real bridge file, fake Rhino)
@pytest.fixture
def rhino_bridge(monkeypatch):
    class Event(list):
        def __iadd__(self, h): self.append(h); return self
        def __isub__(self, h): self.remove(h); return self

    class Layer:
        IsDeleted, IsVisible, IsLocked, FullPath = False, True, False, "קירות::Exterior"
        def __init__(self, path="קירות::Exterior"): self.FullPath = path
        Color = types.SimpleNamespace(R=255, G=0, B=16)

    class ObjList(list):
        Count = property(lambda self: len(self))
        def FindByLayer(self, l): return [o for o in self if o.Attributes.LayerIndex == 0]

    def obj(layer=0):
        return types.SimpleNamespace(Attributes=types.SimpleNamespace(LayerIndex=layer))

    class Doc:
        Name, Path, ModelUnitSystem, ModelAbsoluteTolerance = "house.3dm", "/x/house.3dm", "Centimeters", 0.01
        Layers = [Layer(), Layer("Interior")]
        Objects = ObjList([obj(0), obj(0), obj(0), obj(1), obj(1), obj(1), obj(1)])
        new_object = staticmethod(obj)
        Views = types.SimpleNamespace(Redraw=lambda: None)
        def BeginUndoRecord(self, n): return 1
        def EndUndoRecord(self, n): return True

    app = types.SimpleNamespace(Idle=Event(), Version="8.0", RunScript=lambda c, e: True, Wait=lambda: None,
                                ClearCommandHistoryWindow=lambda: None, CommandHistoryWindowText="done")
    fake = types.ModuleType("Rhino")
    fake.RhinoApp, fake.RhinoDoc = app, types.SimpleNamespace(ActiveDoc=Doc())
    sticky = types.ModuleType("scriptcontext"); sticky.sticky = {}; sticky.doc = None
    for name, mod in (("Rhino", fake), ("System", types.ModuleType("System")),
                      ("rhinoscriptsyntax", types.ModuleType("rhinoscriptsyntax")), ("scriptcontext", sticky)):
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setenv("ARCH_APPS_RHINO_PORT", "47899")
    sys.path.insert(0, str(ADDONS / "rhino" / "net48"))
    mod = importlib.reload(importlib.import_module("arch_apps_rhino_bridge"))
    monkeypatch.setattr(rhino, "PORT", 47899)
    b = mod.Bridge()
    stop = threading.Event()

    def pump():  # stands in for Rhino's main-thread Idle event
        while not stop.is_set():
            for h in list(app.Idle):
                h(None, None)
            time.sleep(0.01)

    threading.Thread(target=pump, daemon=True).start()
    yield b
    stop.set(); b.stop()


def test_rhino_roundtrip(rhino_bridge):
    assert rhino.running()["connected"] is True
    assert rhino.call("info")["units"] == "Centimeters"
    layers = rhino.call("layers")["layers"]
    assert layers[0] == {"name": "קירות::Exterior", "color": "#ff0010", "visible": True,
                         "locked": False, "objects": 3}
    assert layers[1]["name"] == "Interior"
    out = rhino.call("python", code="print('שלום')\nresult = {'n': doc.Objects.Count, 'u': str(doc.ModelUnitSystem)}")
    assert out["result"] == {"n": 7, "u": "Centimeters"} and "שלום" in out["output"]
    assert rhino.call("command", command="_Zoom _Extents")["ran"] is True
    live = rhino.call("python", code="for i in range(3):\n    show(0)\nresult = 'live'")
    assert live["result"] == "live"
    made = rhino.call("python", code="for i in range(2):\n    doc.Objects.append(doc.new_object(1))")
    assert made["changes"]["objects_by_layer"] == {"Interior": 2}
    assert made["changes"]["objects_before"] == 7 and made["changes"]["objects_after"] == 9


def test_rhino_script_error_is_reported(rhino_bridge):
    with pytest.raises(BridgeError, match="ZeroDivisionError"):
        rhino.call("python", code="1/0")


def test_rhino_timed_out_script_never_runs_later(rhino_bridge):
    """Rhino is busy, Claude gives up and sends the script again: it runs once, not twice."""
    rhino_bridge.busy = True                                 # a command or dialog holds Rhino
    add = "doc.Objects.append(doc.new_object(1))"
    with pytest.raises(BridgeError, match="dropped; nothing was changed"):
        rhino.call("python", timeout=0.3, code=add)
    rhino_bridge.busy = False
    out = rhino.call("python", timeout=10, code=add)
    assert out["changes"]["objects_before"] == 7 and out["changes"]["objects_after"] == 8
    assert rhino.call("info")["objects"] == 8


def test_rhino_late_request_is_dropped_even_if_the_client_is_gone(rhino_bridge):
    import socket
    rhino_bridge.busy = True
    with socket.create_connection(("127.0.0.1", 47899)) as s:
        s.sendall(json.dumps({"op": "python", "code": "doc.Objects.append(doc.new_object(1))",
                              "start_by": time.time() + 0.2}).encode() + b"\n")
    time.sleep(0.5)
    rhino_bridge.busy = False
    assert rhino.call("info")["objects"] == 7


def test_rhino_slow_script_says_it_is_still_running(rhino_bridge):
    with pytest.raises(BridgeError, match="still working"):
        rhino.call("python", timeout=0.3, code="import time; time.sleep(1)\ndoc.Objects.append(doc.new_object(1))")
    assert rhino.call("info", timeout=10)["objects"] == 8     # it did finish, once


def test_rhino_job_is_either_run_or_dropped(rhino_bridge):
    mod = sys.modules["arch_apps_rhino_bridge"]
    late = mod.Job({"start_by": time.time() - 1})
    assert late.start() is False and late.give_up()["error"] == mod.DROPPED
    given_up = mod.Job({"start_by": time.time() + 60})
    assert given_up.give_up()["error"] == mod.DROPPED and given_up.start() is False
    finished = mod.Job({"wait": 5})
    assert finished.wait_seconds() == 5 and finished.start() is True
    finished.box["ok"] = True
    finished.done.set()
    assert finished.give_up() == {"ok": True}                # done at the last moment: the real answer


def test_rhino_in_the_middle_of_a_command_is_busy_not_disconnected(rhino_bridge, monkeypatch):
    monkeypatch.setattr(sys.modules["arch_apps_rhino_bridge"], "PING_WAIT", 0.2)
    rhino_bridge.busy = True
    st = rhino.running()
    assert st["connected"] is True and st["busy"] is True and "press Esc" in st["note"]
    rhino_bridge.busy = False
    st = rhino.running()
    assert st["connected"] is True and st["document"] == "house.3dm" and "busy" not in st


def test_rhino_with_no_file_open_is_connected(rhino_bridge, monkeypatch):
    R = sys.modules["Rhino"]
    opened = []

    def open_doc(path):
        opened.append(path)
        R.RhinoDoc.ActiveDoc = types.SimpleNamespace(Name="house.3dm")

    monkeypatch.setattr(R, "RhinoDoc", types.SimpleNamespace(ActiveDoc=None, Open=open_doc))
    assert rhino.running() == {"connected": True, "rhino_version": "8.0", "document": None}
    with pytest.raises(BridgeError, match="No file is open in Rhino"):
        rhino.call("info")
    with pytest.raises(BridgeError, match="Open a Rhino file first"):
        rhino.call("open", path="/x/site.dwg")
    assert rhino.call("open", path="/x/house.3dm")["ok"] is True and opened == ["/x/house.3dm"]


def test_rhino_is_woken_up_but_never_inside_a_command(rhino_bridge, monkeypatch):
    """Rhino in the background may not become idle: the bridge asks its main thread directly."""
    R, in_command = sys.modules["Rhino"], [True]
    R.RhinoApp.Idle.clear()                                  # no Idle at all
    monkeypatch.setattr(R, "Commands", types.SimpleNamespace(
        Command=types.SimpleNamespace(InCommand=lambda: in_command[0])), raising=False)
    monkeypatch.setattr(sys.modules["System"], "Action", lambda f: f, raising=False)
    R.RhinoApp.InvokeOnUiThread = lambda f: f()
    with pytest.raises(BridgeError, match="dropped"):
        rhino.call("info", timeout=0.3)                      # the user is drawing: hands off
    in_command[0] = False
    assert rhino.call("info", timeout=5)["objects"] == 7
    R.RhinoApp.Idle += rhino_bridge.idle                     # so the fixture can take it off again


@pytest.fixture
def rhino_script(rhino_bridge, monkeypatch, tmp_path):
    """The bridge script as Rhino runs it: a port of its own and a plugin list."""
    mod, R = sys.modules["arch_apps_rhino_bridge"], sys.modules["Rhino"]
    monkeypatch.setattr(mod, "PORT", 47896)
    monkeypatch.setattr(mod, "HOME", str(tmp_path))
    R.RhinoApp.ExeVersion = 8
    loaded = []
    monkeypatch.setattr(sys.modules["System"], "Guid", lambda g: g, raising=False)
    monkeypatch.setattr(R, "PlugIns", types.SimpleNamespace(PlugIn=types.SimpleNamespace(
        Find=lambda g: "plugin" if loaded else None, LoadPlugIn=loaded.append)), raising=False)
    rhp = tmp_path / "ArchApps.rhp"
    rhp.write_text("x")
    (tmp_path / "rhino").mkdir()
    (tmp_path / "rhino" / "plugin.json").write_text(json.dumps({"8": str(rhp)}))
    yield mod, loaded, str(rhp)
    b = sys.modules["scriptcontext"].sticky.get(mod.KEY)
    if b:
        b.stop()


def test_rhino_connecting_twice_never_disconnects(rhino_script, capsys):
    mod, loaded, rhp = rhino_script
    sticky = sys.modules["scriptcontext"].sticky
    mod.start()
    first = sticky[mod.KEY]
    assert loaded == [rhp] and "by itself" in capsys.readouterr().out   # added to Rhino for good
    mod.start()
    assert sticky[mod.KEY] is first and first.alive and "already connected" in capsys.readouterr().out
    import runpy
    runpy.run_path(str(ADDONS / "rhino" / "net48" / "arch_apps_rhino_stop.py"))
    assert sticky[mod.KEY] is None and first.alive is False
    mod.start()
    assert sticky[mod.KEY].alive and loaded == [rhp]


def test_rhino_second_window_says_so(rhino_script, monkeypatch, capsys):
    mod, loaded, _ = rhino_script
    monkeypatch.setattr(mod, "PORT", 47899)                  # the first window's bridge has it
    mod.start()
    assert "another Rhino is open" in capsys.readouterr().out and loaded == []


def test_rhino_plugin_that_cant_be_added_doesnt_stop_the_connection(rhino_script, tmp_path):
    mod, loaded, _ = rhino_script
    (tmp_path / "rhino" / "plugin.json").write_text("{}")
    assert mod.add_plugin() is False
    (tmp_path / "rhino" / "plugin.json").unlink()
    mod.start()
    assert sys.modules["scriptcontext"].sticky[mod.KEY].alive and loaded == []


def test_rhino_not_connected_never_asks_for_a_python_file(monkeypatch):
    for text in (rhino.NOT_RUNNING, rhino.BUSY):
        assert ".py" not in text and "ArchApps in" not in text and "RunPythonScript" not in text


def test_rhino_not_running(monkeypatch):
    monkeypatch.setattr(rhino, "PORT", 47898)
    assert rhino.running()["connected"] is False


# ------------------------------------------------------------ Revit
@pytest.fixture
def fake_revit(monkeypatch):
    """Load the real Revit handler file against stand-ins for the Revit API."""
    class ElementId:
        def __init__(self, v): self.Value = int(v)

    class Param:
        def __init__(self, v): self.v, self.HasValue, self.IsReadOnly, self.StorageType = v, True, False, "String"
        def AsString(self): return self.v
        def Set(self, v): self.v = v

    class El:
        Category = types.SimpleNamespace(Name="Doors")
        def __init__(self, i, name): self.Id, self.Name, self.LevelId, self.params = ElementId(i), name, None, {"Mark": Param("D1")}
        def GetTypeId(self): return None
        def LookupParameter(self, n): return self.params.get(n)

    els = [El(1, "דלת"), El(2, "Door 2")]

    class Collector:
        def __init__(self, doc): pass
        def OfCategory(self, c): return self
        def OfClass(self, c): return iter([])
        def WhereElementIsNotElementType(self): return self
        def GetElementCount(self): return len(els)
        def __iter__(self): return iter(els)

    class Transaction:
        log = []
        def __init__(self, doc, name): self.name, self.state = name, None
        def Start(self): self.state = "started"
        def Commit(self):
            self.state = "done"; Transaction.log.append(("commit", self.name))
            ev = types.SimpleNamespace(GetAddedElementIds=lambda: [ElementId(1)],
                                       GetModifiedElementIds=lambda: [], GetDeletedElementIds=lambda: [ElementId(7)])
            for h in list(Transaction.application.DocumentChanged):
                h(None, ev)
        def RollBack(self): self.state = "done"; Transaction.log.append(("rollback", self.name))
        def HasStarted(self): return self.state is not None
        def HasEnded(self): return self.state == "done"

    class Doc:
        Title, PathName, IsWorkshared = "Tower", "C:/p/Tower.rvt", False
        def GetElement(self, i): return next((e for e in els if e.Id.Value == i.Value), None)

    DB = types.ModuleType("DB")
    DB.ElementId, DB.FilteredElementCollector, DB.Transaction = ElementId, Collector, Transaction
    DB.BuiltInCategory = types.SimpleNamespace(OST_Doors="doors", OST_Walls="walls")
    DB.StorageType = types.SimpleNamespace(String="String", Integer="Integer", Double="Double")
    DB.Element = types.SimpleNamespace(Name=types.SimpleNamespace(GetValue=lambda e: e.Name))
    DB.ViewSheet, DB.Level = type("ViewSheet", (), {}), type("Level", (), {})
    revit_pkg = types.ModuleType("Autodesk.Revit"); revit_pkg.DB, revit_pkg.UI = DB, types.ModuleType("UI")
    system = types.ModuleType("System"); system.Int64 = system.Int32 = int
    for name, mod in (("Autodesk", types.ModuleType("Autodesk")), ("Autodesk.Revit", revit_pkg), ("System", system)):
        monkeypatch.setitem(sys.modules, name, mod)
    import importlib.util
    spec = importlib.util.spec_from_file_location("arch_apps_revit", ADDONS / "revit" / "arch_apps_revit.py")
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    class Event(list):
        def __iadd__(self, h): self.append(h); return self
        def __isub__(self, h): self.remove(h); return self

    application = types.SimpleNamespace(VersionNumber="2025", DocumentChanged=Event())
    DB.Transaction.application = application
    uiapp = types.SimpleNamespace(Application=application,
                                  ActiveUIDocument=types.SimpleNamespace(Document=Doc(), ActiveView=None))
    call = lambda req: json.loads(mod.handle(json.dumps(req), uiapp))
    return call, els, Transaction, (DB, uiapp)


def test_revit_capture(fake_revit, tmp_path, monkeypatch):
    call, els, T, (DB, uiapp) = fake_revit
    view = types.SimpleNamespace(Name="Level 1", ViewType="FloorPlan", CanBePrinted=True, Id=1, IsTemplate=False)
    uiapp.ActiveUIDocument.ActiveView = view

    class Opts:
        def SetViewsAndSheets(self, ids): self.ids = ids
    DB.ImageExportOptions = Opts
    for n in ("ExportRange", "ZoomFitType", "FitDirectionType", "ImageResolution", "ImageFileType"):
        setattr(DB, n, types.SimpleNamespace(SetOfViews=1, FitToPage=1, Horizontal=1, DPI_150=1, PNG=1))

    def export(o):  # Revit adds the view type and name to the file name
        Path(o.FilePath + " - Floor Plan - Level 1.png").write_bytes(b"\x89PNG")
    type(uiapp.ActiveUIDocument.Document).ExportImage = lambda self, o: export(o)
    import System
    System.IO = types.SimpleNamespace(Path=types.SimpleNamespace(GetTempPath=lambda: str(tmp_path)))
    gen = types.ModuleType("System.Collections.Generic"); gen.List = {DB.ElementId: list}
    monkeypatch.setitem(sys.modules, "System.Collections", types.ModuleType("System.Collections"))
    monkeypatch.setitem(sys.modules, "System.Collections.Generic", gen)
    out = call({"op": "capture", "size": 800})
    assert out["ok"], out
    assert Path(out["data"]["path"]).name.endswith("Level 1.png") and out["data"]["view"] == "Level 1"
    assert files.take_image(out["data"]["path"]) == b"\x89PNG" and not Path(out["data"]["path"]).exists()
    view.CanBePrinted = False
    assert "can't make a picture" in call({"op": "capture"})["error"]


def test_revit_handler(fake_revit):
    call, els, T, _ = fake_revit
    assert call({"op": "status"}) == {"ok": True, "data": {"revit_version": "2025", "document": "Tower"}}
    q = call({"op": "query", "category": "Doors", "parameters": ["Mark"]})["data"]
    assert q["total"] == 2 and q["elements"][0] == {"id": 1, "name": "דלת", "Mark": "D1"}
    dry = call({"op": "set_parameters", "dry_run": True, "changes": [{"id": 1, "parameter": "Mark", "value": "D9"}]})
    assert dry["data"]["will_change"] == 1 and els[0].params["Mark"].v == "D1"
    call({"op": "set_parameters", "dry_run": False, "changes": [{"id": 1, "parameter": "Mark", "value": "D9"}]})
    assert els[0].params["Mark"].v == "D9" and T.log[-1] == ("commit", "Claude: set parameters")
    run = call({"op": "run", "code": "print('hi')\nresult = {'t': doc.Title}", "transaction": ""})
    assert run["data"]["result"] == {"t": "Tower"} and run["data"]["output"] == "hi\n"
    made = call({"op": "run", "code": "result = 1", "transaction": "Add door"})["data"]
    assert made["changes"] == {"added": {"Doors": 1}, "modified": {}, "deleted": 1}
    bad = call({"op": "run", "code": "1/0", "transaction": "x"})
    assert bad["ok"] is False and "ZeroDivisionError" in bad["error"] and T.log[-1] == ("rollback", "Claude: x")
    assert call({"op": "query", "category": "Nonsense"})["ok"] is False


def test_revit_drops_a_request_that_comes_too_late(fake_revit):
    call, els, T, _ = fake_revit
    before = len(T.log)
    change = {"op": "set_parameters", "dry_run": False, "changes": [{"id": 1, "parameter": "Mark", "value": "D9"}]}
    late = call(dict(change, start_by=time.time() - 1))
    assert late["ok"] is False and "dropped; nothing was changed" in late["error"]
    assert els[0].params["Mark"].v == "D1" and len(T.log) == before
    assert call(dict(change, start_by=time.time() + 60))["ok"] is True and els[0].params["Mark"].v == "D9"


@pytest.fixture
def socket_stub(monkeypatch):
    import socketserver
    seen = []

    class H(socketserver.StreamRequestHandler):
        def handle(self):
            req = json.loads(self.rfile.readline())
            seen.append(req)
            resp = {"ok": False, "error": "Traceback: boom"} if req["op"] == "run" else \
                {"ok": True, "data": {"revit_version": "2025", "document": "Tower"}}
            self.wfile.write(json.dumps(resp).encode() + b"\n")

    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(revit, "PORT", srv.server_address[1])
    yield seen
    srv.shutdown()


def test_revit_client(socket_stub):
    assert revit.running() == {"connected": True, "revit_version": "2025", "document": "Tower"}
    revit.call("query", {"category": "Doors", "limit": 5})
    sent = dict(socket_stub[-1])
    assert 0 < sent.pop("start_by") - time.time() <= 180     # the add-in drops it after this
    assert sent == {"category": "Doors", "limit": 5, "op": "query"}
    revit.call("open", {"path": "x"}, timeout=2000)          # the add-in itself waits 10 minutes at most
    assert socket_stub[-1]["start_by"] - time.time() < 600
    with pytest.raises(BridgeError, match="boom"):
        revit.call("run", {"code": "x"})


def test_revit_not_running(monkeypatch):
    monkeypatch.setattr(revit, "PORT", 9)
    out = revit.running()
    assert out["connected"] is False and "Always Load" in out["note"]


def test_bridge_scripts_stay_python2_compatible():
    for f in ("rhino/net48/arch_apps_rhino_bridge.py", "rhino/net48/arch_apps_rhino_stop.py"):
        src = (ADDONS / f).read_text(encoding="utf-8")
        compile(src, f, "exec")
        assert ' f"' not in src and " f'" not in src and "nonlocal" not in src and "->" not in src


# ------------------------------------------------------------ Adobe
@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
@pytest.mark.parametrize("code,expected", [
    ("return {name:'לוח A3', n:[1,2.5,null], q:'a\"b\\\\c\\n'};", {"ok": True, "result": {"name": "לוח A3", "n": [1, 2.5, None], "q": 'a"b\\c\n'}}),
    ("var x = 1;", {"ok": True, "result": None}),
    ("return 1/0;", {"ok": True, "result": None}),
])
def test_jsx_wrapper_returns_json(code, expected):
    js = "process.stdout.write(eval(" + json.dumps(adobe.wrap(code)) + "));"
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout
    assert out.isascii() and json.loads(out) == expected


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_jsx_wrapper_reports_errors():
    js = "process.stdout.write(eval(" + json.dumps(adobe.wrap("undefinedThing.name;")) + "));"
    out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert out["ok"] is False and "undefinedThing" in out["error"]


def test_adobe_mac_path(monkeypatch):
    calls = []

    def fake_run(args, **kw):
        calls.append(args)
        if "is running" in args[-1]:
            return types.SimpleNamespace(stdout="true\n", stderr="", returncode=0)
        return types.SimpleNamespace(stdout='{"ok":true,"result":{"name":"board.indd"}}\n', stderr="", returncode=0)

    monkeypatch.setattr(adobe, "IS_WIN", False); monkeypatch.setattr(adobe, "IS_MAC", True)
    monkeypatch.setattr(adobe.subprocess, "run", fake_run)
    assert adobe.run_jsx("indesign", "return 1;") == {"name": "board.indd"}
    script = " ".join(calls[-1])
    assert 'application id "com.adobe.InDesign"' in script and "do script js language javascript" in script
    adobe.run_jsx("photoshop", "return 1;")
    assert "do javascript js" in " ".join(calls[-1])
    with pytest.raises(BridgeError):
        adobe.run_jsx("word", "return 1;")


def test_adobe_capture_mac(monkeypatch):
    def fake_run(args, **kw):
        if "is running" in args[-1]:
            return types.SimpleNamespace(stdout="true\n", stderr="", returncode=0)
        js = Path(args[2].split('POSIX file "')[1].split('"')[0]).read_text(encoding="utf-8")
        out = js.split("new File(")[1].split(")")[0]
        Path(json.loads(out)).write_bytes(b"\x89PNG-board")
        return types.SimpleNamespace(stdout='{"ok":true,"result":{"artboard":"A3"}}\n', stderr="", returncode=0)

    monkeypatch.setattr(adobe, "IS_WIN", False); monkeypatch.setattr(adobe, "IS_MAC", True)
    monkeypatch.setattr(adobe.subprocess, "run", fake_run)
    for app in ("illustrator", "indesign", "photoshop"):
        data, info = adobe.capture(app, "A3")
        assert data == b"\x89PNG-board" and info == {"artboard": "A3"}


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_adobe_capture_scripts_parse():
    for app, code in adobe.CAPTURE_JSX.items():
        body = code % {"path": '"/tmp/x.png"', "max": 1600, "which": '""'}
        r = subprocess.run(["node", "--check", "-"], input="function f(){" + body + "}", text=True, capture_output=True)
        assert r.returncode == 0, (app, r.stderr)


def test_adobe_not_open(monkeypatch):
    monkeypatch.setattr(adobe, "IS_MAC", True); monkeypatch.setattr(adobe, "IS_WIN", False)
    monkeypatch.setattr(adobe, "is_running", lambda a: False)
    with pytest.raises(BridgeError, match="isn't open"):
        adobe.info("illustrator")


# ------------------------------------------------------------ AutoCAD
from arch_apps_mcp import autocad_mac  # noqa: E402


def lisp_balanced(code: str) -> bool:
    depth, in_str, esc = 0, False, False
    for line in code.splitlines():
        for ch in line:
            if in_str:
                if esc: esc = False
                elif ch == "\\": esc = True
                elif ch == '"': in_str = False
            elif ch == '"': in_str = True
            elif ch == ";": break
            elif ch == "(": depth += 1
            elif ch == ")":
                depth -= 1
                if depth < 0: return False
    return depth == 0 and not in_str


def test_autocad_lisp_is_well_formed():
    live = (ADDONS / "autocad" / "archapps_live.lsp").read_text(encoding="utf-8")
    assert lisp_balanced(live)
    for bad in ("vla-", "vlax-", "vlr-", "vl-load-com"):
        assert bad not in live.split("(setq *aa-dir*")[1], bad   # Mac has none of these
    for snippet in (autocad_mac.INFO, autocad_mac.LAYERS, autocad_mac.ENTITIES):
        assert lisp_balanced(snippet) and "vla-" not in snippet
    assert lisp_balanced(autocad_mac.command_to_lisp('_.-LAYER _M "A-WALL" _C 7  '))
    assert autocad_mac.command_to_lisp("_.ZOOM _E") == '(command "_.ZOOM" "_E")'
    assert autocad_mac.command_to_lisp("_.-LAYER _M X  ") == '(command "_.-LAYER" "_M" "X" "")'


def test_autocad_parse_lisp_output():
    p = autocad_mac.parse
    assert p('("a" 1 2.5 nil T)') == ["a", 1, 2.5, None, True]
    assert p('(("LINE" . 3) ("ARC" . 1))') == [["LINE", 3], ["ARC", 1]]
    assert p('("\\U+05E7\\U+05D9\\U+05E8" "q\\"x" <Entity name: 7ff4a1>)') == ["קיר", 'q"x', "<Entity name: 7ff4a1>"]
    assert p('((1 2) ((3 . 4)))') == [[1, 2], [[3, 4]]]
    assert autocad_mac.strip_comments('(setq a "x;y") ; note\n(b)') == '(setq a "x;y") \n(b)'


@pytest.fixture
def mac_autocad(tmp_path, monkeypatch):
    """Stands in for AutoCAD for Mac running the CLAUDE live loop."""
    monkeypatch.setattr(settings, "HOME", tmp_path)
    monkeypatch.setattr(autocad, "IS_WIN", False)
    d = tmp_path / "autocad"; d.mkdir()
    state = {"on": True, "ents": 10, "seen": [], "last": None}
    replies = {
        "DWGNAME": '("Plan.dwg" "/Users/s/" 5 "Model" 12 10 0 ("Layout1"))',
        "tblnext": '(("0" 7 1 0 0 "Continuous") ("A-WALL-EXT" 7 0 1 1 "Continuous"))',
        "ssget": '(10 10 (("LINE" . 8) ("ARC" . 2)) (("A-WALL-EXT" . 10)))',
    }

    def gone(f):
        """Delete f, retrying while Windows still has it open (the test writes it at the same moment)."""
        for _ in range(50):
            try:
                f.unlink(missing_ok=True)
                return
            except PermissionError:
                time.sleep(0.02)

    def loop():
        while state["on"]:
            if (d / "stop.txt").exists():          # aa-tick: stop requested -> aa-stopped
                gone(d / "stop.txt"); gone(d / "live.txt")
                state["on"] = False
                break
            try:
                (d / "live.txt").write_text("x")
                pend = d / "pending.txt"
                jid = pend.read_text().strip() if pend.exists() else None
            except PermissionError:  # Windows: the server is replacing the file this moment; next tick
                time.sleep(0.02)
                continue
            if jid and jid != state["last"]:
                state["last"] = jid
                code = (d / f"job-{jid}.lsp").read_text(encoding="utf-8")
                state["seen"].append(code)
                if "boom" in code:
                    out = "ERROR: bad argument type: numberp: nil"
                else:
                    res = next((v for k, v in replies.items() if k in code), "T")
                    before = state["ents"]
                    if "_.LINE" in code:
                        state["ents"] += 1
                    out = f"({res} ({before} 12) ({state['ents']} 12))"
                (d / f"job-{jid}.tmp").write_text(out, encoding="utf-8")
                os.replace(d / f"job-{jid}.tmp", d / f"job-{jid}.result.txt")
            time.sleep(0.05)

    t = threading.Thread(target=loop, daemon=True); t.start()
    time.sleep(0.15)
    yield state
    state["on"] = False; t.join(1)


def test_autocad_mac_live(mac_autocad):
    assert autocad.running() == {"connected": True, "mode": "live mode (Mac)"}
    info = autocad.info()
    assert info["name"] == "Plan.dwg" and info["units"] == "cm" and info["layouts"] == ["Layout1"] and info["saved"]
    lays = autocad.layers()
    assert lays[1] == {"name": "A-WALL-EXT", "color": 7, "on": False, "frozen": True, "locked": True, "linetype": "Continuous"}
    ents = autocad.entities()
    assert ents["by_type"] == {"LINE": 8, "ARC": 2} and ents["total_in_modelspace"] == 10
    out = autocad.run_commands(["_.LINE 0,0 100,0  "])
    assert out["changes"] == {"modelspace_entities": "10 -> 11"}
    assert '(command "_.LINE" "0,0" "100,0" "")' in mac_autocad["seen"][-1]
    assert autocad.run_lisp("(setq a 1) ; comment")["result"] is True
    assert "; comment" not in mac_autocad["seen"][-1]
    with pytest.raises(BridgeError, match="numberp"):
        autocad.run_lisp("(boom)")
    leftovers = [f.name for f in (settings.HOME / "autocad").glob("job-*")]
    assert leftovers == []
    assert autocad.end_live() == {"live_mode": "off; AutoCAD is the user's again"}
    assert autocad.running()["connected"] is False
    assert autocad.end_live() == {"live_mode": "already off"}


def test_autocad_mac_window_picture(mac_autocad, monkeypatch):
    windows = [
        {"kCGWindowOwnerName": "Finder", "kCGWindowLayer": 0, "kCGWindowNumber": 5, "kCGWindowBounds": {"Width": 3000, "Height": 2000}},
        {"kCGWindowOwnerName": "AutoCAD 2026", "kCGWindowLayer": 0, "kCGWindowNumber": 41, "kCGWindowBounds": {"Width": 300, "Height": 200}},
        {"kCGWindowOwnerName": "AutoCAD 2026", "kCGWindowLayer": 0, "kCGWindowNumber": 42, "kCGWindowBounds": {"Width": 1800, "Height": 1100}},
        {"kCGWindowOwnerName": "AutoCAD 2026", "kCGWindowLayer": 3, "kCGWindowNumber": 43, "kCGWindowBounds": {"Width": 4000, "Height": 3000}},
        {"kCGWindowOwnerName": "AutoCAD Plot Style Editor", "kCGWindowLayer": 0, "kCGWindowNumber": 44, "kCGWindowBounds": {"Width": 5000, "Height": 3000}},
    ]
    q = types.ModuleType("Quartz")
    q.kCGWindowListOptionOnScreenOnly, q.kCGWindowListExcludeDesktopElements, q.kCGNullWindowID = 1, 16, 0
    q.CGWindowListCopyWindowInfo = lambda opts, wid: windows
    monkeypatch.setitem(sys.modules, "Quartz", q)
    assert autocad_mac.autocad_window_id() == 42
    ran = []
    def fake_run(cmd, **kw):
        ran.append(cmd); Path(cmd[-1]).write_bytes(b"\x89PNG-acad")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(autocad_mac.subprocess, "run", fake_run)
    assert autocad.capture() == b"\x89PNG-acad"
    assert ran[-1][:5] == ["screencapture", "-x", "-o", "-l", "42"]
    monkeypatch.setitem(sys.modules, "Quartz", None)            # no Quartz: whole screen instead
    assert autocad_mac.autocad_window_id() is None
    autocad.capture()
    assert ran[-1][:3] == ["screencapture", "-x", "-m"]


def test_autocad_mac_not_live(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path)
    monkeypatch.setattr(autocad, "IS_WIN", False)
    st = autocad.running()
    assert st["connected"] is False and "type claude" in st["note"]
    assert "APPLOAD" in st["note"] and "don't suggest APPLOAD" in st["note"]   # only as a "don't"
    with pytest.raises(BridgeError, match="type claude"):
        autocad.info()
    with pytest.raises(BridgeError, match="type claude"):
        autocad.capture()


def test_install_autocad_mac(fake_addons, monkeypatch):
    t = fake_addons
    (installer.ADDONS / "autocad").mkdir()
    for n in ("archapps_live.lsp", "archapps_live.scr", "archapps_stop.scr"):
        shutil.copy2(ADDONS / "autocad" / n, installer.ADDONS / "autocad" / n)
    monkeypatch.setattr(installer, "IS_WIN", False); monkeypatch.setattr(installer, "IS_MAC", True)
    monkeypatch.setattr(installer, "_user_home", lambda: t / "home")
    sup = t / "home" / "Library" / "Application Support" / "Autodesk" / "roaming" / "AutoCAD 2025" / "R25.0" / "enu" / "Support"
    sup.mkdir(parents=True)
    (sup / "acaddoc.lsp").write_text('(load "my-tools.lsp")\n', encoding="utf-8")
    made = []
    def fake_osacompile(cmd, **kw):
        made.append(cmd); Path(cmd[cmd.index("-o") + 1]).mkdir(parents=True, exist_ok=True)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(installer.subprocess, "run", fake_osacompile)
    res = [r for r in installer.install_all() if r["app"].startswith("autocad")]
    stop_app = str(t / "home" / "Applications" / "Stop Claude in AutoCAD.app")
    assert res == [{"app": "autocad 2025", "status": "installed; reopen drawings that are open",
                    "path": str(sup / "acaddoc.lsp"), "stop_app": stop_app}]
    assert made[0][0] == "osacompile" and "stop.txt" in made[0][-1] and "printf app" in made[0][-1]
    text = (sup / "acaddoc.lsp").read_text(encoding="utf-8")
    assert text.startswith('(load "my-tools.lsp")') and "defun c:CLAUDE" in text
    assert (sup / "archapps_live.scr").read_text() == "(aa-tick)\n_.DELAY 400\n(aa-after-wait)\n_.RSCRIPT\n"
    assert "while T" not in text   # never a blocking loop: live mode is a repeating script
    assert (sup / "archapps_stop.scr").read_text() == "(aa-stopped)\n"
    assert str(settings.HOME / "autocad").replace("\\", "/") + "/" in text and lisp_balanced(text)
    assert (sup / "acaddoc.lsp.before-archapps").read_text() == '(load "my-tools.lsp")\n'
    again = [r for r in installer.install_all() if r["app"].startswith("autocad")]
    assert again[0]["status"] == "ready" and (sup / "acaddoc.lsp").read_text(encoding="utf-8") == text
    assert len(made) == 1   # the Stop app is only built again when it changes


# ------------------------------------------------------------ MCP server end to end
def test_server_lists_tools_over_stdio():
    import asyncio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def go():
        params = StdioServerParameters(command=sys.executable, args=["-m", "arch_apps_mcp.server"],
                                       env={"PYTHONPATH": str(ROOT / "server" / "src"), "PATH": "/usr/bin:/bin",
                                            "ARCH_APPS_NO_AUTO_INSTALL": "1"})
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                tools = {t.name for t in (await s.list_tools()).tools}
                status = await s.call_tool("apps_status", {})
                blocked = await s.call_tool("rhino_run_python", {"code": "rs.DeleteObjects(x)"})
                return tools, status, blocked

    tools, status, blocked = asyncio.run(go())
    assert {"apps_status", "backup_file", "autocad_run_lisp", "rhino_run_python", "rhino_capture_view",
            "revit_query", "revit_set_parameters", "revit_run_python", "adobe_run_script"} <= tools
    assert len(tools) == 36 and {"project_timeline", "project_picture"} <= tools and {"project_status", "project_history", "project_save", "project_versions", "project_folder"} <= tools and "autocad_check_connection" in tools and "autocad_end_live" in tools and "autocad_read_result" not in tools and {"install_addons", "autocad_capture_view", "revit_capture_view", "adobe_capture", "open_app", "app_guide"} <= tools
    err = lambda r: getattr(r, "is_error", getattr(r, "isError", None))
    assert not err(status) and '"rhino"' in status.content[0].text
    assert err(blocked) and "allow_delete" in blocked.content[0].text


# ------------------------------------------------------------ automatic add-on install
from arch_apps_mcp import installer  # noqa: E402


@pytest.fixture
def fake_addons(tmp_path, monkeypatch):
    a = tmp_path / "addons"
    (a / "rhino" / "net48").mkdir(parents=True)
    (a / "rhino" / "net48" / "ArchApps.rhp").write_bytes(b"rhp48")
    (a / "rhino" / "net48" / "arch_apps_rhino_bridge.py").write_text("# bridge")
    (a / "rhino" / "net48" / "arch_apps_rhino_stop.py").write_text("# stop")
    (a / "rhino" / "net7.0").mkdir()
    (a / "rhino" / "net7.0" / "ArchApps.rhp").write_bytes(b"rhp7")
    for fw in ("net48", "net8"):
        (a / "revit" / fw).mkdir(parents=True)
        (a / "revit" / fw / "ArchApps.Revit.dll").write_bytes(fw.encode())
        (a / "revit" / fw / "IronPython.dll").write_bytes(b"ipy")
    (a / "revit" / "arch_apps_revit.py").write_text("# handler")
    import zipfile
    with zipfile.ZipFile(a / "revit" / "pylib.zip", "w") as z:
        z.writestr("json/__init__.py", "")
    monkeypatch.setattr(installer, "ADDONS", a)
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    return tmp_path


def test_install_windows(fake_addons, monkeypatch):
    t = fake_addons
    monkeypatch.setattr(installer, "IS_WIN", True); monkeypatch.setattr(installer, "IS_MAC", False)
    monkeypatch.setenv("APPDATA", str(t / "AppData"))
    monkeypatch.setenv("ProgramFiles", str(t / "PF"))
    (t / "AppData" / "McNeel" / "Rhinoceros" / "8.0").mkdir(parents=True)          # Rhino 8 used before
    (t / "PF" / "Autodesk" / "Revit 2024").mkdir(parents=True)                     # Revit 2024 installed
    (t / "AppData" / "Autodesk" / "Revit" / "Addins" / "2026").mkdir(parents=True)  # Revit 2026 used before
    res = installer.install_all()
    apps = {r["app"]: r for r in res}
    assert set(apps) == {"rhino 8", "revit 2024", "revit 2026"}, res
    rp = t / "AppData" / "McNeel" / "Rhinoceros" / "packages" / "8.0" / "ArchApps" / installer.__version__
    assert (rp / "ArchApps.rhp").read_bytes() == b"rhp7" and "name: ArchApps" in (rp / "manifest.yml").read_text()
    assert (rp.parent / "manifest.txt").read_text() == installer.__version__      # the version Rhino loads
    for year, fw in ((2024, "net48"), (2026, "net8")):
        xml = (t / "AppData" / "Autodesk" / "Revit" / "Addins" / str(year) / "ArchApps.addin").read_text()
        dll = Path(xml.split("<Assembly>")[1].split("</Assembly>")[0])
        assert dll.read_bytes() == fw.encode() and (dll.parent / "lib" / "json" / "__init__.py").exists()
        assert (dll.parent / "arch_apps_revit.py").exists()
    # second run: nothing to do
    again = {r["app"]: r["status"] for r in installer.install_all()}
    assert set(again.values()) == {"ready"}
    # an update goes to a new folder and the old one is cleaned up
    (installer.ADDONS / "revit" / "net8" / "ArchApps.Revit.dll").write_bytes(b"v2")
    installer.install_all()
    folders = list((settings.HOME / "revit" / "2026").iterdir())
    assert len(folders) == 1 and (folders[0] / "ArchApps.Revit.dll").read_bytes() == b"v2"
    assert (settings.HOME / "rhino" / "arch_apps_rhino_bridge.py").exists()


def test_install_mac(fake_addons, monkeypatch):
    t = fake_addons
    monkeypatch.setattr(installer, "IS_WIN", False); monkeypatch.setattr(installer, "IS_MAC", True)
    monkeypatch.setattr(installer, "_user_home", lambda: t / "home")
    base = t / "home" / "Library" / "Application Support" / "McNeel" / "Rhinoceros"
    (base / "7.0").mkdir(parents=True)
    res = installer.install_all()
    assert [r["app"] for r in res] == ["rhino 7"]
    plugin = base / "MacPlugIns" / "ArchApps.rhp"            # a folder: Rhino 7 only looks in the shared one
    assert (plugin / "ArchApps.rhp").read_bytes() == b"rhp48"
    assert (plugin / "arch_apps_rhino_bridge.py").exists() and (plugin / "arch_apps_rhino_stop.py").exists()
    assert json.loads((settings.HOME / "rhino" / "plugin.json").read_text()) == {"7": str(plugin / "ArchApps.rhp")}
    assert "Cmd+Q" in res[0]["status"] and installer.install_all()[0]["status"] == "ready"


def test_install_mac_rhino8_only(fake_addons, monkeypatch):
    t = fake_addons
    monkeypatch.setattr(installer, "IS_WIN", False); monkeypatch.setattr(installer, "IS_MAC", True)
    monkeypatch.setattr(installer, "_user_home", lambda: t / "home")
    base = t / "home" / "Library" / "Application Support" / "McNeel" / "Rhinoceros"
    old = base / "packages" / "8.0" / "ArchApps" / "0.7.5"   # where earlier versions put it
    old.mkdir(parents=True)
    other = base / "packages" / "8.0" / "Lunchbox"
    other.mkdir()
    (base / "8.0").mkdir()
    installer.install_all()
    plugin = base / "8.0" / "MacPlugIns" / "ArchApps.rhp"
    assert (plugin / "ArchApps.rhp").read_bytes() == b"rhp7"
    assert not old.exists() and other.exists() and not (base / "MacPlugIns").exists()
    (base / "7.0").mkdir()                                   # Rhino 7 added later: one shared copy
    installer.install_all()
    assert not plugin.exists() and (base / "MacPlugIns" / "ArchApps.rhp" / "ArchApps.rhp").exists()


def test_rhino8_gets_net7_build(fake_addons):
    assert installer.rhino_build_for("8.0") == installer.ADDONS / "rhino" / "net7.0" / "ArchApps.rhp"


def test_rhino7_gets_net48_build(fake_addons):
    assert installer.rhino_build_for("7.0") == installer.ADDONS / "rhino" / "net48" / "ArchApps.rhp"


def test_rhino_install_mac_paths_for_both(fake_addons, monkeypatch):
    t = fake_addons
    monkeypatch.setattr(installer, "IS_WIN", False); monkeypatch.setattr(installer, "IS_MAC", True)
    monkeypatch.setattr(installer, "_user_home", lambda: t / "home")
    base = t / "home" / "Library" / "Application Support" / "McNeel" / "Rhinoceros"
    (base / "7.0").mkdir(parents=True)
    (base / "8.0").mkdir(parents=True)
    res = installer.install_all()
    assert {r["app"] for r in res} == {"rhino 7", "rhino 8"}, res
    assert len({r["path"] for r in res}) == 1                # one copy, so Rhino 8 doesn't find it twice
    assert (base / "MacPlugIns" / "ArchApps.rhp" / "ArchApps.rhp").read_bytes() == b"rhp48"
    assert not (base / "8.0" / "MacPlugIns").exists() and not (base / "packages").exists()


def test_missing_net7_build_falls_back_to_net48(fake_addons, monkeypatch):
    t = fake_addons
    (installer.ADDONS / "rhino" / "net7.0" / "ArchApps.rhp").unlink()
    assert installer.rhino_build_for("8.0") == installer.ADDONS / "rhino" / "net48" / "ArchApps.rhp"
    monkeypatch.setattr(installer, "IS_WIN", False); monkeypatch.setattr(installer, "IS_MAC", True)
    monkeypatch.setattr(installer, "_user_home", lambda: t / "home")
    base = t / "home" / "Library" / "Application Support" / "McNeel" / "Rhinoceros"
    (base / "8.0").mkdir(parents=True)
    installer.install_all()
    assert (base / "8.0" / "MacPlugIns" / "ArchApps.rhp" / "ArchApps.rhp").read_bytes() == b"rhp48"


def test_install_before_build_is_harmless(tmp_path, monkeypatch):
    monkeypatch.setattr(installer, "ADDONS", tmp_path / "empty")
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.setattr(installer, "IS_WIN", False); monkeypatch.setattr(installer, "IS_MAC", True)
    monkeypatch.setattr(installer, "_user_home", lambda: tmp_path)
    assert all("not built" in r["status"] for r in installer.install_all())


def test_extension_manifest_matches_server():
    import asyncio
    from arch_apps_mcp.server import mcp
    m = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
    tools = {t.name for t in asyncio.run(mcp.list_tools())}
    assert {t["name"] for t in m["tools"]} == tools
    assert m["server"]["type"] == "uv" and m["manifest_version"] == "0.4"
    from arch_apps_mcp import __version__
    assert m["version"] == __version__


# ------------------------------------------------------------ know-how and opening apps
def test_guides_and_instructions():
    import asyncio
    from arch_apps_mcp import server
    text = server.mcp.instructions
    for must in ("apps_status", "open_app", "allow_delete", "capture", "A-WALL-EXT", "Hebrew", "app_guide"):
        assert must in text, must
    for topic in ("autocad", "rhino", "revit", "adobe", "setup"):
        assert len(server.app_guide(topic)) > 500
    tools = {t.name: t.annotations.model_dump(by_alias=True) for t in asyncio.run(server.mcp.list_tools())}
    assert tools["apps_status"]["readOnlyHint"] is True
    assert tools["revit_capture_view"]["readOnlyHint"] is True
    assert tools["open_app"]["readOnlyHint"] is False
    assert tools["rhino_run_python"]["readOnlyHint"] is False


def test_find_apps_windows(tmp_path, monkeypatch):
    from arch_apps_mcp import launcher
    pf = tmp_path / "x7c8z2024" / "PF"   # digits above the app folders must not count as a version
    for rel in (r"Autodesk/Revit 2024/Revit.exe", r"Autodesk/Revit 2026/Revit.exe", r"Rhino 7/System/Rhino.exe",
                r"Rhino 8/System/Rhino.exe", r"Adobe/Adobe Photoshop 2025/Photoshop.exe"):
        f = pf / rel; f.parent.mkdir(parents=True, exist_ok=True); f.write_text("")
    monkeypatch.setattr(launcher, "IS_WIN", True); monkeypatch.setattr(launcher, "IS_MAC", False)
    monkeypatch.setenv("ProgramFiles", str(pf))
    monkeypatch.setattr(launcher, "WIN_PATTERNS", {k: [p.replace("\\", "/") for p in v] for k, v in launcher.WIN_PATTERNS.items()})
    norm = lambda x: x.replace("\\", "/")
    assert norm(launcher.find("revit")[0]).endswith("Revit 2026/Revit.exe")
    assert norm(launcher.find("revit", "2024")[0]).endswith("Revit 2024/Revit.exe")
    assert norm(launcher.find("rhino")[0]).endswith("Rhino 8/System/Rhino.exe")
    assert launcher.find("photoshop") and launcher.find("indesign") == []
    started = []
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda args, **kw: started.append(args))
    launcher.launch("rhino", file=str(tmp_path / "house.3dm"), version="7")
    assert norm(started[-1][0]).endswith("Rhino 7/System/Rhino.exe") and started[-1][1].endswith("house.3dm")
    with pytest.raises(BridgeError, match="doesn't seem to be installed"):
        launcher.launch("indesign")


def test_open_app(monkeypatch, tmp_path):
    from arch_apps_mcp import launcher, server
    monkeypatch.setattr(settings, "HOME", tmp_path)
    state = {"open": False}
    monkeypatch.setattr(server, "_connected", lambda app: state["open"])
    def fake_launch(app, file="", version=""):
        state["open"] = True
        return "/Applications/Rhino 8.app"
    monkeypatch.setattr(launcher, "launch", fake_launch)
    monkeypatch.setattr(launcher, "WAIT", {k: 2 for k in launcher.WAIT})
    out = server.open_app("rhino")
    assert out["status"] == "open and connected" and state["open"]
    assert server.open_app("rhino")["status"] == "already open and connected"
    # the user asked to be asked first
    monkeypatch.setenv("ARCH_APPS_ASK_BEFORE_OPENING", "true")
    state["open"] = False
    with pytest.raises(BridgeError, match="user_confirmed=true"):
        server.open_app("rhino")
    assert server.open_app("rhino", user_confirmed=True)["status"] == "open and connected"
    with pytest.raises(BridgeError, match="File not found"):
        server.open_app("rhino", file=str(tmp_path / "nope.3dm"), user_confirmed=True)


def test_find_apps_mac_picks_the_real_app(tmp_path, monkeypatch):
    """AutoCAD's folder also holds Plot Style Editor and others: never open those instead."""
    from arch_apps_mcp import launcher
    apps = tmp_path / "Applications"
    for rel in ("Autodesk/AutoCAD 2026/AutoCAD 2026.app", "Autodesk/AutoCAD 2026/AutoCAD Plot Style Editor.app",
                "Autodesk/AutoCAD 2026/Reset AutoCAD 2026.app", "Autodesk/AutoCAD 2026/Uninstall AutoCAD 2026.app",
                "Autodesk/AutoCAD 2025/AutoCAD 2025.app",
                "Adobe Photoshop 2025/Adobe Photoshop 2025.app", "Adobe Photoshop 2025/Uninstall Adobe Photoshop 2025.app",
                "Adobe Illustrator 2025/Adobe Illustrator.app", "Rhino 8.app"):
        (apps / rel).mkdir(parents=True)
    pats = {k: [p.replace("/Applications", str(apps)) for p in v] for k, v in launcher.MAC_PATTERNS.items()}
    monkeypatch.setattr(launcher, "MAC_PATTERNS", pats)
    monkeypatch.setattr(launcher, "IS_WIN", False); monkeypatch.setattr(launcher, "IS_MAC", True)
    acad = launcher.find("autocad")
    assert [Path(a).name for a in acad] == ["AutoCAD 2026.app", "AutoCAD 2025.app"]
    assert Path(launcher.find("autocad", "2025")[0]).name == "AutoCAD 2025.app"
    assert [Path(a).name for a in launcher.find("photoshop")] == ["Adobe Photoshop 2025.app"]
    assert Path(launcher.find("illustrator")[0]).name == "Adobe Illustrator.app"
    assert Path(launcher.find("rhino")[0]).name == "Rhino 8.app"


@pytest.mark.parametrize("layout", [
    "Autodesk/roaming/AutoCAD 2026/R25.1/enu/Support",          # usual layout
    "Autodesk/AutoCAD 2026/R25.1/enu/support",                  # no roaming, lowercase
    "Autodesk/roaming/AutoCAD 2026/R25.1/@en@/Support",         # other language folder
    "Autodesk/AutoCAD 2026/Support",                            # flat
    "Autodesk/local/AutoCAD 2026/R25.1/heb/Support",
])
def test_autocad_mac_support_folder_found_anywhere(fake_addons, monkeypatch, layout):
    t = fake_addons
    (installer.ADDONS / "autocad").mkdir()
    for n in ("archapps_live.lsp", "archapps_live.scr", "archapps_stop.scr"):
        shutil.copy2(ADDONS / "autocad" / n, installer.ADDONS / "autocad" / n)
    monkeypatch.setattr(installer, "IS_WIN", False); monkeypatch.setattr(installer, "IS_MAC", True)
    monkeypatch.setattr(installer, "_user_home", lambda: t / "home")
    lib = t / "home" / "Library" / "Application Support"
    sup = lib / layout; sup.mkdir(parents=True)
    (lib / "Autodesk/roaming/AutoCAD LT 2026/R25.1/enu/Support").mkdir(parents=True)   # LT must be skipped
    (lib / "Autodesk/roaming/AutoCAD 2026/R25.1/enu/Plot Styles").mkdir(parents=True, exist_ok=True)
    res = installer.install_autocad_mac()
    assert [r["path"] for r in res] == [str(sup / "acaddoc.lsp")], res
    assert res[0]["app"] == "autocad 2026" and "defun c:CLAUDE" in (sup / "acaddoc.lsp").read_text()


def test_autocad_mac_nothing_found_reports_what_it_saw(fake_addons, monkeypatch):
    t = fake_addons
    (installer.ADDONS / "autocad").mkdir()
    for n in ("archapps_live.lsp", "archapps_live.scr", "archapps_stop.scr"):
        shutil.copy2(ADDONS / "autocad" / n, installer.ADDONS / "autocad" / n)
    monkeypatch.setattr(installer, "IS_WIN", False); monkeypatch.setattr(installer, "IS_MAC", True)
    monkeypatch.setattr(installer, "_user_home", lambda: t / "home")
    (t / "home/Library/Application Support/Autodesk/Weird/AutoCAD 2026/stuff").mkdir(parents=True)
    real = Path
    monkeypatch.setattr(installer, "Path", lambda *a: real("/") if a == ("/Applications/Autodesk",) else real(*a))
    res = installer.install_autocad_mac()
    assert "wasn't found" in res[0]["status"] and any("AutoCAD 2026" in x for x in res[0]["autodesk_folders_seen"])



def test_autocad_mac_idle_setting(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path)
    autocad_mac.write_settings()
    assert (tmp_path / "autocad" / "idle.txt").read_text().strip() == "600"
    monkeypatch.setenv("ARCH_APPS_AUTOCAD_IDLE_SECONDS", "45")
    autocad_mac.write_settings()
    assert (tmp_path / "autocad" / "idle.txt").read_text().strip() == "45"
    monkeypatch.setenv("ARCH_APPS_AUTOCAD_IDLE_SECONDS", "2")      # too short: clamped
    assert autocad_mac.idle_seconds() == 5
    live = (ADDONS / "autocad" / "archapps_live.lsp").read_text(encoding="utf-8")
    assert "idle.txt" in live and "(/ 10.0 1440.0)" not in live and lisp_balanced(live)
    assert "MILLISECS" in live and "aa-after-wait" in live      # a key press gives AutoCAD back
