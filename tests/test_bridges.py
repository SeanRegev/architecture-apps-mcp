"""Tests that run without the real apps: fake Rhino modules, a fake Revit web
address, a fake AppleScript runner, and Node standing in for ExtendScript."""
import importlib
import json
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

from arch_apps_mcp import adobe, autocad, revit, rhino, util  # noqa: E402
from arch_apps_mcp.util import BridgeError, guard  # noqa: E402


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
    guard("revit", "result = doc.Title", False, writes=False)
    with pytest.raises(BridgeError):
        guard("revit", "t = DB.Transaction(doc, 'x')", False, writes=False)


def test_backup(tmp_path):
    f = tmp_path / "plan.dwg"
    f.write_bytes(b"abc")
    out = util.backup_file(str(f))
    assert Path(out["backup"]).read_bytes() == b"abc" and "_backup-" in out["backup"]
    with pytest.raises(BridgeError):
        util.backup_file(str(tmp_path / "missing.dwg"))


# ------------------------------------------------------------ Rhino (real bridge file, fake Rhino)
@pytest.fixture
def rhino_bridge(monkeypatch):
    class Event(list):
        def __iadd__(self, h): self.append(h); return self
        def __isub__(self, h): self.remove(h); return self

    class Layer:
        IsDeleted, IsVisible, IsLocked, FullPath = False, True, False, "קירות::Exterior"
        Color = types.SimpleNamespace(R=255, G=0, B=16)

    class Doc:
        Name, Path, ModelUnitSystem, ModelAbsoluteTolerance = "house.3dm", "/x/house.3dm", "Centimeters", 0.01
        Layers = [Layer()]
        Objects = types.SimpleNamespace(Count=7, FindByLayer=lambda l: [1, 2, 3])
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
    sys.path.insert(0, str(ADDONS / "rhino"))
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
    out = rhino.call("python", code="print('שלום')\nresult = {'n': doc.Objects.Count, 'u': str(doc.ModelUnitSystem)}")
    assert out["result"] == {"n": 7, "u": "Centimeters"} and "שלום" in out["output"]
    assert rhino.call("command", command="_Zoom _Extents")["ran"] is True
    live = rhino.call("python", code="for i in range(3):\n    show(0)\nresult = 'live'")
    assert live["result"] == "live"


def test_rhino_script_error_is_reported(rhino_bridge):
    with pytest.raises(BridgeError, match="ZeroDivisionError"):
        rhino.call("python", code="1/0")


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
        def Commit(self): self.state = "done"; Transaction.log.append(("commit", self.name))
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
    uiapp = types.SimpleNamespace(Application=types.SimpleNamespace(VersionNumber="2025"),
                                  ActiveUIDocument=types.SimpleNamespace(Document=Doc()))
    call = lambda req: json.loads(mod.handle(json.dumps(req), uiapp))
    return call, els, Transaction


def test_revit_handler(fake_revit):
    call, els, T = fake_revit
    assert call({"op": "status"}) == {"ok": True, "data": {"revit_version": "2025", "document": "Tower"}}
    q = call({"op": "query", "category": "Doors", "parameters": ["Mark"]})["data"]
    assert q["total"] == 2 and q["elements"][0] == {"id": 1, "name": "דלת", "Mark": "D1"}
    dry = call({"op": "set_parameters", "dry_run": True, "changes": [{"id": 1, "parameter": "Mark", "value": "D9"}]})
    assert dry["data"]["will_change"] == 1 and els[0].params["Mark"].v == "D1"
    call({"op": "set_parameters", "dry_run": False, "changes": [{"id": 1, "parameter": "Mark", "value": "D9"}]})
    assert els[0].params["Mark"].v == "D9" and T.log[-1] == ("commit", "Claude: set parameters")
    run = call({"op": "run", "code": "print('hi')\nresult = {'t': doc.Title}", "transaction": ""})
    assert run["data"] == {"result": {"t": "Tower"}, "output": "hi\n"}
    bad = call({"op": "run", "code": "1/0", "transaction": "x"})
    assert bad["ok"] is False and "ZeroDivisionError" in bad["error"] and T.log[-1] == ("rollback", "Claude: x")
    assert call({"op": "query", "category": "Nonsense"})["ok"] is False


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
    assert socket_stub[-1] == {"category": "Doors", "limit": 5, "op": "query"}
    with pytest.raises(BridgeError, match="boom"):
        revit.call("run", {"code": "x"})


def test_revit_not_running(monkeypatch):
    monkeypatch.setattr(revit, "PORT", 9)
    out = revit.running()
    assert out["connected"] is False and "Always Load" in out["note"]


def test_bridge_scripts_stay_python2_compatible():
    for f in ("rhino/arch_apps_rhino_bridge.py",):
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


def test_adobe_not_open(monkeypatch):
    monkeypatch.setattr(adobe, "IS_MAC", True); monkeypatch.setattr(adobe, "IS_WIN", False)
    monkeypatch.setattr(adobe, "is_running", lambda a: False)
    with pytest.raises(BridgeError, match="isn't open"):
        adobe.info("illustrator")


# ------------------------------------------------------------ AutoCAD
def test_autocad_mac_fallback(monkeypatch, tmp_path):
    monkeypatch.setattr(autocad, "IS_WIN", False)
    monkeypatch.setattr(util, "HOME", tmp_path)
    out = autocad.run_lisp('(strcat "שלום" " world")')
    lsp = next((tmp_path / "autocad").glob("*.lsp")).read_text(encoding="utf-8-sig")
    assert "APPLOAD" in out["manual_step"] and "vl-catch-all-apply" in lsp and "\\" not in lsp.split("open")[1].split("\n")[0]
    with pytest.raises(BridgeError):
        autocad.read_result(out["job"])
    (tmp_path / "autocad" / f"job-{out['job']}.result.txt").write_text('"ok"')
    assert autocad.read_result(out["job"]) == {"result": '"ok"'}
    assert autocad.running()["connected"] is False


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
    assert len(tools) == 23 and "install_addons" in tools
    err = lambda r: getattr(r, "is_error", getattr(r, "isError", None))
    assert not err(status) and '"rhino"' in status.content[0].text
    assert err(blocked) and "allow_delete" in blocked.content[0].text


# ------------------------------------------------------------ automatic add-on install
from arch_apps_mcp import installer  # noqa: E402


@pytest.fixture
def fake_addons(tmp_path, monkeypatch):
    a = tmp_path / "addons"
    (a / "rhino").mkdir(parents=True)
    (a / "rhino" / "ArchApps.rhp").write_bytes(b"rhp")
    (a / "rhino" / "arch_apps_rhino_bridge.py").write_text("# bridge")
    for fw in ("net48", "net8"):
        (a / "revit" / fw).mkdir(parents=True)
        (a / "revit" / fw / "ArchApps.Revit.dll").write_bytes(fw.encode())
        (a / "revit" / fw / "IronPython.dll").write_bytes(b"ipy")
    (a / "revit" / "arch_apps_revit.py").write_text("# handler")
    import zipfile
    with zipfile.ZipFile(a / "revit" / "pylib.zip", "w") as z:
        z.writestr("json/__init__.py", "")
    monkeypatch.setattr(installer, "ADDONS", a)
    monkeypatch.setattr(util, "HOME", tmp_path / "ArchApps")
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
    assert (rp / "ArchApps.rhp").read_bytes() == b"rhp" and "name: ArchApps" in (rp / "manifest.yml").read_text()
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
    folders = list((util.HOME / "revit" / "2026").iterdir())
    assert len(folders) == 1 and (folders[0] / "ArchApps.Revit.dll").read_bytes() == b"v2"
    assert (util.HOME / "rhino" / "arch_apps_rhino_bridge.py").exists()


def test_install_mac(fake_addons, monkeypatch):
    t = fake_addons
    monkeypatch.setattr(installer, "IS_WIN", False); monkeypatch.setattr(installer, "IS_MAC", True)
    monkeypatch.setattr(installer, "_user_home", lambda: t / "home")
    base = t / "home" / "Library" / "Application Support" / "McNeel" / "Rhinoceros"
    (base / "7.0").mkdir(parents=True)
    res = installer.install_all()
    assert [r["app"] for r in res] == ["rhino 7"]
    assert (base / "packages" / "7.0" / "ArchApps" / installer.__version__ / "ArchApps.rhp").exists()


def test_install_before_build_is_harmless(tmp_path, monkeypatch):
    monkeypatch.setattr(installer, "ADDONS", tmp_path / "empty")
    monkeypatch.setattr(util, "HOME", tmp_path / "ArchApps")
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
