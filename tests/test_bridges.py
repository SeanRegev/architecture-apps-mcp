"""Tests that run without the real apps: fake Rhino modules, a fake Revit web
address, a fake AppleScript runner, and Node standing in for ExtendScript."""
import http.server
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

    app = types.SimpleNamespace(Idle=Event(), Version="8.0", RunScript=lambda c, e: True,
                                ClearCommandHistoryWindow=lambda: None, CommandHistoryWindowText="done")
    fake = types.ModuleType("Rhino")
    fake.RhinoApp, fake.RhinoDoc = app, types.SimpleNamespace(ActiveDoc=Doc())
    sticky = types.ModuleType("scriptcontext"); sticky.sticky = {}; sticky.doc = None
    for name, mod in (("Rhino", fake), ("System", types.ModuleType("System")),
                      ("rhinoscriptsyntax", types.ModuleType("rhinoscriptsyntax")), ("scriptcontext", sticky)):
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setenv("ARCH_APPS_RHINO_PORT", "47899")
    sys.path.insert(0, str(ROOT / "bridges" / "rhino"))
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


def test_rhino_script_error_is_reported(rhino_bridge):
    with pytest.raises(BridgeError, match="ZeroDivisionError"):
        rhino.call("python", code="1/0")


def test_rhino_not_running(monkeypatch):
    monkeypatch.setattr(rhino, "PORT", 47898)
    assert rhino.running()["connected"] is False


# ------------------------------------------------------------ Revit (fake pyRevit Routes address)
@pytest.fixture
def revit_stub(monkeypatch):
    seen = {}

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def _send(self, obj, code=200):
            raw = json.dumps(obj).encode()
            self.send_response(code); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def do_GET(self):
            if self.path == "/arch-apps/status/":
                self._send({"ok": True, "data": {"revit_version": "2025", "document": "Tower"}})
            else:
                self._send({"exception": "not found"}, 404)
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen[self.path] = body
            if self.path == "/arch-apps/run/":
                self._send({"ok": False, "error": "Traceback: boom"})
            else:
                self._send({"ok": True, "data": {"total": 2, "elements": [{"id": 1, "name": "דלת"}]}})

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(revit, "BASE", f"http://127.0.0.1:{srv.server_address[1]}/arch-apps")
    yield seen
    srv.shutdown()


def test_revit_client(revit_stub):
    assert revit.running() == {"connected": True, "revit_version": "2025", "document": "Tower"}
    out = revit.call("query", {"category": "Doors", "parameters": ["Mark"], "limit": 5})
    assert out["elements"][0]["name"] == "דלת"
    assert revit_stub["/arch-apps/query/"]["category"] == "Doors"
    with pytest.raises(BridgeError, match="boom"):
        revit.call("run", {"code": "x"})
    with pytest.raises(BridgeError, match="extension isn't loaded"):
        revit.call("nope")


def test_revit_not_running(monkeypatch):
    monkeypatch.setattr(revit, "BASE", "http://127.0.0.1:9/arch-apps")
    assert revit.running()["connected"] is False


def test_bridge_scripts_stay_python2_compatible():
    for f in ("bridges/rhino/arch_apps_rhino_bridge.py", "bridges/revit/ArchApps.extension/startup.py"):
        src = (ROOT / f).read_text(encoding="utf-8")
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
                                       env={"PYTHONPATH": str(ROOT / "server" / "src"), "PATH": "/usr/bin:/bin"})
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
    assert len(tools) == 22
    err = lambda r: getattr(r, "is_error", getattr(r, "isError", None))
    assert not err(status) and '"rhino"' in status.content[0].text
    assert err(blocked) and "allow_delete" in blocked.content[0].text
