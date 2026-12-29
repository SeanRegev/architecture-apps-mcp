"""Illustrator, InDesign and Photoshop through their connectors: a fake COM app on Windows, a fake
osascript on a Mac, and (when node is installed) the real ExtendScript against a fake Adobe DOM."""
import asyncio
import functools
import inspect
import json
import re
import shutil
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest
from mcp.types import ToolAnnotations

try:  # mcp 2.x
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP

from arch_apps_mcp import glow
from arch_apps_mcp.connectors import registry
from arch_apps_mcp.connectors.adobe import IllustratorConnector, InDesignConnector, PhotoshopConnector
from arch_apps_mcp.connectors.adobe import base as adobe_base
from arch_apps_mcp.connectors.adobe import client, scripts
from arch_apps_mcp.connectors.adobe.base import AdobeConnector
from arch_apps_mcp.connectors.base import Document, Health, Reloaded, Saved, Toolbox, ToReload
from arch_apps_mcp.core import programs, settings, system
from arch_apps_mcp.core.errors import BridgeError

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node isn't installed")
SNAPSHOT = Path(__file__).resolve().parents[1] / "snapshots" / "tool_surface.json"
CONNECTORS = (IllustratorConnector, InDesignConnector, PhotoshopConnector)
every_app = pytest.mark.parametrize("connector", [c() for c in CONNECTORS], ids=lambda c: c.name)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_READ_ONLY", raising=False)


def on_computer(monkeypatch, name):
    monkeypatch.setattr(system, "name", lambda: name)


def done(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def ok(result):
    return json.dumps({"ok": True, "result": result})


@pytest.fixture
def com(monkeypatch):
    """Windows with an open Adobe app that answers every script with state["answer"]."""
    on_computer(monkeypatch, "win")
    monkeypatch.setattr(programs, "exe_is_running", lambda exe: True)
    state = {"answer": ok("done"), "calls": [], "active": True}

    class App:
        def DoJavaScript(self, script):
            state["calls"].append(("DoJavaScript", script))
            return state["answer"]

        def DoScript(self, script, language):
            state["calls"].append(("DoScript", language))
            return state["answer"]

    def get_active(progid):
        if not state["active"]:
            raise OSError("not registered as active")
        return App()

    win32 = types.ModuleType("win32com.client")
    win32.GetActiveObject = get_active
    win32.Dispatch = lambda progid: state["calls"].append(("Dispatch", progid)) or App()
    package = types.ModuleType("win32com")
    package.client = win32
    pythoncom = types.ModuleType("pythoncom")
    pythoncom.CoInitialize = lambda: None
    monkeypatch.setitem(sys.modules, "win32com", package)
    monkeypatch.setitem(sys.modules, "win32com.client", win32)
    monkeypatch.setitem(sys.modules, "pythoncom", pythoncom)
    return state


@pytest.fixture
def mac(monkeypatch):
    """A Mac with every Adobe app open. Set state["run"] to answer the scripts."""
    on_computer(monkeypatch, "mac")
    state = {"run": lambda args, **kw: done(ok(None)), "calls": []}

    def run(args, **kw):
        if "is running" in args[-1]:
            return done("true\n")
        state["calls"].append(args)
        return state["run"](args, **kw)

    monkeypatch.setattr(subprocess, "run", run)
    return state


def answering(monkeypatch, connector, result):
    """Let `connector` answer every script with `result`. -> [(code, timeout), ...]"""
    seen = []

    def run_script(code, timeout=120):
        seen.append((code, timeout))
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(connector, "run_script", run_script)
    monkeypatch.setattr(connector, "is_running", lambda: True)
    return seen


# ------------------------------------------------------------------ who they are
def test_the_registry_has_them_in_order():
    adobe = [c.name for c in registry.CONNECTORS if isinstance(c, AdobeConnector)]
    assert adobe == ["illustrator", "indesign", "photoshop"]


@every_app
def test_scripts_that_delete_need_a_yes(connector):
    for code in ("doc.layers[0].remove();", "d.close(SaveOptions.DONOTSAVECHANGES)", "x.deleteAll ()",
                 "d.close(SaveOptions.NO)"):
        with pytest.raises(BridgeError, match="Blocked"):
            connector.check_script(code, False)
        connector.check_script(code, True)
    connector.check_script("doc.layers.add().name='text';", False)


@pytest.mark.parametrize("computer", ["win", "mac"])
@every_app
def test_installed_copies_are_found(connector, computer, tmp_path, monkeypatch):
    on_computer(monkeypatch, computer)
    asked = []
    monkeypatch.setattr(programs.glob, "glob", lambda p: asked.append(p) or [])
    assert connector.installed() == []
    assert asked and all(f"Adobe {connector.label} *" in p for p in asked)
    assert connector.program.start_seconds == 90


# ------------------------------------------------------------------ is the app open?
def test_is_running_on_windows(monkeypatch):
    on_computer(monkeypatch, "win")
    seen = []
    monkeypatch.setattr(subprocess, "run",
                        lambda args, **kw: seen.append(args) or done("Photoshop.exe  1234 Console"))
    photoshop = PhotoshopConnector()
    assert photoshop.is_running() and photoshop.reachable() and photoshop.status() == {"connected": True}
    assert seen[0][:3] == ["tasklist", "/FI", "IMAGENAME eq Photoshop.exe"]
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: done("INFO: No tasks are running"))
    assert not photoshop.is_running() and photoshop.status() == {"connected": False}


def test_is_running_on_a_mac_and_when_asking_fails(monkeypatch):
    on_computer(monkeypatch, "mac")
    seen = []
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: seen.append(args) or done("true\n"))
    assert IllustratorConnector().is_running()
    assert seen == [["osascript", "-e", 'application id "com.adobe.illustrator" is running']]

    def broken(args, **kw):
        raise subprocess.TimeoutExpired(args, 10)

    monkeypatch.setattr(subprocess, "run", broken)
    assert IllustratorConnector().is_running() is False


@every_app
def test_on_another_computer_it_is_never_open(connector, monkeypatch):
    on_computer(monkeypatch, "other")
    assert connector.status() == {"connected": False} and connector.health() == Health(False, False)
    with pytest.raises(BridgeError, match="only run on Windows and Mac"):
        connector.run_script("return 1;")


@every_app
def test_a_closed_app_is_explained(connector, monkeypatch):
    on_computer(monkeypatch, "win")
    monkeypatch.setattr(connector, "is_running", lambda: False)
    with pytest.raises(BridgeError, match=f"{connector.label} isn't open. Ask the user to open it"):
        connector.info()
    assert connector.active_document() is None


# ------------------------------------------------------------------ Windows (COM)
def test_windows_runs_javascript_in_each_app(com):
    assert PhotoshopConnector().run_script("return 1;") == "done"
    assert com["calls"][-1][0] == "DoJavaScript" and "return 1;" in com["calls"][-1][1]
    InDesignConnector().run_script("return 1;")
    assert com["calls"][-1] == ("DoScript", 1246973031)  # InDesign: JavaScript, not VBScript
    com["active"] = False  # running but not registered: attach
    IllustratorConnector().run_script("return 1;")
    assert ("Dispatch", "Illustrator.Application") in com["calls"]


@pytest.mark.parametrize("answer,message", [
    ("not json at all", "Unexpected answer from Photoshop"),
    (json.dumps({"ok": False, "error": "ReferenceError: x", "line": 3}),
     r"script error \(line 3\): ReferenceError"),
    (json.dumps({"ok": False, "error": "no doc"}), "script error: no doc"),
])
def test_script_problems_are_explained(com, answer, message):
    com["answer"] = answer
    with pytest.raises(BridgeError, match=message):
        PhotoshopConnector().run_script("return x;")


def test_an_app_that_refuses_the_script(com, monkeypatch):
    def refuse(progid):
        raise RuntimeError("Call was rejected by callee")

    monkeypatch.setattr(client, "attach", refuse)
    with pytest.raises(BridgeError, match="Illustrator didn't accept the script: Call was rejected"):
        IllustratorConnector().run_script("return 1;")


def test_the_frame_shows_while_a_script_runs_and_stop_is_respected(com, monkeypatch):
    glow.markers.press_stop(settings.HOME, "photoshop", "win")
    with pytest.raises(BridgeError, match="pressed Stop"):
        PhotoshopConnector().run_script("return 1;")
    assert com["calls"] == []


# ------------------------------------------------------------------ Mac (osascript)
def test_mac_runs_each_app_through_applescript(mac):
    mac["run"] = lambda args, **kw: done(ok({"name": "board.indd"}) + "\n")
    assert InDesignConnector().run_script("return 1;", 30) == {"name": "board.indd"}
    script = " ".join(mac["calls"][-1])
    assert 'application id "com.adobe.InDesign"' in script and "do script js language javascript" in script
    assert "with timeout of 30 seconds" in script
    PhotoshopConnector().run_script("return 1;")
    assert "do javascript js" in mac["calls"][-1]


def test_mac_script_file_is_removed_also_after_an_error(mac):
    files = []

    def fail(args, **kw):
        files.append(Path(args[2].split('POSIX file "')[1].split('"')[0]))
        assert "return 'שלום';" in files[0].read_text(encoding="utf-8")
        return done(returncode=1, stderr="boom")

    mac["run"] = fail
    with pytest.raises(BridgeError, match="InDesign reported an error: boom"):
        InDesignConnector().run_script("return 'שלום';")
    assert files and not files[0].exists()


def test_mac_automation_permission_is_explained(mac):
    mac["run"] = lambda args, **kw: done(
        returncode=1, stderr="execution error: Not authorized to send Apple events to Adobe Photoshop. (-1743)")
    with pytest.raises(BridgeError, match="Privacy & Security > Automation"):
        PhotoshopConnector().run_script("return 1;")


def test_mac_time_limit(mac):
    def slow(args, **kw):
        assert kw["timeout"] == 11
        raise subprocess.TimeoutExpired(args, kw["timeout"])

    mac["run"] = slow
    with pytest.raises(BridgeError, match="InDesign didn't finish in time"):
        InDesignConnector().run_script("return 1;", timeout=1)


# ------------------------------------------------------------------ health: a real round-trip
def test_health_needs_a_real_answer_and_never_shows_the_frame(com, monkeypatch):
    monkeypatch.setattr(AdobeConnector, "working", lambda self: pytest.fail("health must not show the frame"))
    com["answer"] = ok(1)
    assert PhotoshopConnector().health() == Health(True, True)
    assert "__s" in com["calls"][-1][1]
    silent = Health(False, True, step="Close Photoshop and open it again.")
    for answer in (json.dumps({"ok": False, "error": "x"}), "not json", None):
        com["answer"] = answer
        assert PhotoshopConnector().health() == silent

    def refuse(progid):
        raise RuntimeError("COM refused")

    monkeypatch.setattr(client, "attach", refuse)
    assert PhotoshopConnector().health() == silent
    assert not settings.HOME.exists()  # looking never creates folders


def test_health_gives_up_in_time(com, monkeypatch):
    never = threading.Event()
    monkeypatch.setattr(adobe_base, "PROBE_SECONDS", 0.2)
    monkeypatch.setattr(client, "attach", lambda progid: never.wait(5))
    started = time.monotonic()
    health = PhotoshopConnector().health()
    never.set()
    assert health.running and not health.connected and time.monotonic() - started < 3


def test_health_of_a_closed_app_asks_nothing(com, monkeypatch):
    monkeypatch.setattr(programs, "exe_is_running", lambda exe: False)
    assert PhotoshopConnector().health() == Health(False, False) and com["calls"] == []


# ------------------------------------------------------------------ documents
@every_app
def test_documents_save_and_reload(connector, monkeypatch):
    seen = answering(monkeypatch, connector, [{"path": "/p/a", "unsaved": True, "active": True}])
    assert connector.documents() == [Document("/p/a", True, True)] and seen[-1][1] == 10

    seen = answering(monkeypatch, connector, [
        {"path": "/p/a", "ok": True}, {"path": "/p/b", "ok": False, "error": "disk full"}])
    assert connector.save(["/p/a", "/p/b"]) == [Saved("/p/a", True), Saved("/p/b", False, "disk full")]
    assert 'var P=["/p/a", "/p/b"],' in seen[-1][0] and seen[-1][1] == 120

    seen = answering(monkeypatch, connector, [
        {"path": "/p/a", "status": "failed", "why": "unsaved"}, {"path": "/p/b", "status": "closed"}])
    assert connector.reload([ToReload("/p/a", True), ToReload("/p/b", False)]) == [
        Reloaded("/p/a", "failed", "unsaved"), Reloaded("/p/b", "closed")]
    assert '[{"path": "/p/a", "exists": true}, {"path": "/p/b", "exists": false}]' in seen[-1][0]
    assert seen[-1][1] == 120


@every_app
def test_nothing_open(connector, monkeypatch):
    answering(monkeypatch, connector, None)
    assert connector.documents() == [] and connector.save([]) == [] and connector.reload([]) == []
    answering(monkeypatch, connector, "")
    assert connector.active_document() is None
    seen = answering(monkeypatch, connector, "/p/a")
    assert connector.active_document() == "/p/a" and seen[0][1] == 10


def test_an_app_that_cannot_answer_says_why(monkeypatch):
    connector = IllustratorConnector()
    answering(monkeypatch, connector, BridgeError("Illustrator script error: boom"))
    with pytest.raises(BridgeError, match="boom"):
        connector.documents()


def test_open_file(monkeypatch, tmp_path):
    connector = IllustratorConnector()
    with pytest.raises(BridgeError, match="File not found"):
        connector.open_file(str(tmp_path / "nope.svg"))
    file = tmp_path / "plan.svg"
    file.write_text("<svg/>")
    seen = answering(monkeypatch, connector, "plan.svg")
    assert connector.open_file(str(file)) == {"opened": "plan.svg"}
    assert json.dumps(str(file)) in seen[0][0]


@every_app
def test_pictures(connector, mac):
    scripts_run = []

    def export(args, **kw):
        js = Path(args[2].split('POSIX file "')[1].split('"')[0]).read_text(encoding="utf-8")
        scripts_run.append(js)
        target = Path(json.loads(js.split("new File(")[1].split(")")[0]))
        # Illustrator adds the artboard's name to the file name
        target.with_name(f"{target.stem}-A3.png").write_bytes(b"\x89PNG-board")
        return done(ok({"document": "board"}))

    mac["run"] = export
    assert connector.capture("A3") == b"\x89PNG-board" and "MAX=1600" in scripts_run[-1]
    assert connector.picture(800) == b"\x89PNG-board" and "MAX=800" in scripts_run[-1]
    assert "No document is open." in scripts_run[-1]


# ------------------------------------------------------------------ the real ExtendScript, in node
def node(program, *args):
    return subprocess.run([NODE, *args], input=program, capture_output=True, text=True, encoding="utf-8",
                          timeout=30)


@needs_node
@pytest.mark.parametrize("code,expected", [
    ("return {name:'לוח A3', n:[1,2.5,null], q:'a\"b\\\\c\\n'};",
     {"ok": True, "result": {"name": "לוח A3", "n": [1, 2.5, None], "q": 'a"b\\c\n'}}),
    ("var x = 1;", {"ok": True, "result": None}),
    ("return 1/0;", {"ok": True, "result": None}),
])
def test_the_wrapper_returns_json(code, expected):
    out = node("process.stdout.write(eval(" + json.dumps(client.wrap(code)) + "));").stdout
    assert out.isascii() and json.loads(out) == expected


@needs_node
def test_the_wrapper_reports_errors():
    code = json.dumps(client.wrap("undefinedThing.name;"))
    out = json.loads(node(f"process.stdout.write(eval({code}));").stdout)
    assert out["ok"] is False and "undefinedThing" in out["error"]


@needs_node
@every_app
def test_info_and_picture_scripts_parse(connector):
    for body in (scripts.info(connector.label, connector.info_details),
                 scripts.capture(connector.capture_script, "/tmp/x.png", 1600, "")):
        result = node("function f(){" + body + "}", "--check", "-")
        assert result.returncode == 0, result.stderr


FAKE_DOM = r"""
function F(p){this.fsName=p;this.exists=EXISTS.indexOf(p)>=0;}
function File(p){return new F(p);}
var log=[];
function Doc(p,saved,modified){this.fullName=p?new F(p):null;this.saved=saved;this.modified=modified;this.name=p;}
Doc.prototype.save=function(){if(this.fullName.fsName.indexOf('fail')>=0)throw new Error('disk full');
  this.saved=true;this.modified=false;log.push('save '+this.fullName.fsName);
  if(this.fullName.fsName.indexOf('renamed')>=0)this.fullName=new F('/p/copy.x');};
Doc.prototype.close=function(o){log.push('close '+this.fullName.fsName+' '+o);
  var i=app.documents.indexOf(this);app.documents.splice(i,1);};
Doc.prototype.revert=function(){log.push('revert '+this.fullName.fsName);};
Doc.prototype.activate=function(){app._active=this;};
var SaveOptions={DONOTSAVECHANGES:'nosave',NO:'no'};var DialogModes={NO:'dlgno'};
var UserInteractionLevel={DONTDISPLAYALERTS:'quiet'};var UserInteractionLevels={NEVER_INTERACT:'never'};
var app={documents:DOCS,displayDialogs:'all',userInteractionLevel:'all',
  scriptPreferences:{userInteractionLevel:'all'},
  open:function(f){var d=new Doc(f.fsName,true,false);this.documents.push(d);this._active=d;
    log.push('open '+f.fsName);return d;}};
Object.defineProperty(app,'activeDocument',{
  get:function(){if(!this._active)throw new Error('none');return this._active;},
  set:function(d){this._active=d;}});
for(var k=0;k<DOCS.length;k++)if(!DOCS[k].fullName)
  Object.defineProperty(DOCS[k],'fullName',{get:function(){throw new Error('not saved');}});
"""


def run_in_fake_app(code, docs, exists, active):
    docs_js = ",".join(f"new Doc({json.dumps(p)},{json.dumps(s)},{json.dumps(m)})" for p, s, m in docs)
    result = node(
        f"var EXISTS={json.dumps(exists)};var DOCS=[{docs_js}];{FAKE_DOM}app._active=DOCS[{active}]||null;"
        f"var __out=eval({json.dumps(client.wrap(code))});"
        "console.log(JSON.stringify({out:JSON.parse(__out),log:log,dialogs:[app.displayDialogs,"
        "app.userInteractionLevel,app.scriptPreferences.userInteractionLevel],"
        "front:app._active&&app._active.fullName.fsName}));")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@needs_node
@every_app
def test_the_document_scripts_really_run(connector):
    uses_modified = connector.name == "indesign"  # InDesign looks at `modified`, the others at `saved`
    changed = (uses_modified, uses_modified)
    docs = [("/p/a.x", *changed), ("/p/b.x", True, False), ("", False, True), ("/p/fail.x", False, True),
            ("/p/renamed.x", True, False)]
    res = run_in_fake_app(scripts.list_documents(connector.dialect), docs, [], 1)
    assert res["out"]["result"] == [
        {"path": "/p/a.x", "unsaved": True, "active": False}, {"path": "/p/b.x", "unsaved": False, "active": True},
        {"path": "/p/fail.x", "unsaved": True, "active": False},
        {"path": "/p/renamed.x", "unsaved": False, "active": False}]

    wanted = ["/p/a.x", "/p/fail.x", "/p/renamed.x"]
    res = run_in_fake_app(scripts.save_documents(connector.dialect, wanted), docs, [], 0)
    saved, failed, renamed = res["out"]["result"]
    assert saved == {"path": "/p/a.x", "ok": True}
    assert failed["ok"] is False and "disk full" in failed["error"]
    assert renamed["error"] == "it was saved under another name: /p/copy.x"
    assert res["dialogs"] == ["all", "all", "all"]  # put back afterwards

    items = [{"path": "/p/a.x", "exists": True}, {"path": "/p/b.x", "exists": True},
             {"path": "/p/gone.x", "exists": True}, {"path": "/p/fail.x", "exists": False}]
    docs = [("/p/a.x", *changed), ("/p/b.x", True, False), ("/p/fail.x", True, False), ("/p/c.x", True, False)]
    res = run_in_fake_app(scripts.reload_documents(connector.dialect, items), docs, ["/p/b.x"], 3)
    assert res["out"]["result"] == [{"path": "/p/a.x", "status": "failed", "why": "unsaved"},
                                    {"path": "/p/b.x", "status": "reloaded"},
                                    {"path": "/p/fail.x", "status": "closed"}]
    assert ("revert /p/b.x" in res["log"]) == (connector.name == "photoshop")
    assert res["front"] == "/p/c.x" and res["dialogs"] == ["all", "all", "all"]


# ------------------------------------------------------------------ the tools
class Tools:
    """A small MCP server with a toolbox like the real one, and what toolbox.change was asked."""

    def __init__(self):
        self.mcp = FastMCP("test")
        self.functions = {}
        self.changes = []
        self.box = Toolbox(tool=self.tool, change=self.change)

    def tool(self, fn=None, *, read_only=False, title=None):
        def register(f):
            hints = ToolAnnotations(title=title or f.__name__.replace("_", " ").capitalize(),
                                    readOnlyHint=read_only, openWorldHint=False,
                                    destructiveHint=False if read_only else None)

            @functools.wraps(f)
            def wrapper(*args, **kwargs):
                return f(*args, **kwargs)

            self.functions[f.__name__] = f
            wrapper.__doc__ = inspect.cleandoc(wrapper.__doc__)  # like the real one
            return self.mcp.tool(annotations=hints)(wrapper)

        return register(fn) if fn is not None else register

    def change(self, connector, run):
        log = (settings.HOME / "logs" / "activity.log").read_text(encoding="utf-8")
        assert f"{connector.name} | run_script" in log  # written down before anything changes
        self.changes.append(connector.name)
        return {**run(), "auto_version": "v1"}

    def surface(self):
        listed = [t.model_dump(by_alias=True, mode="json") for t in asyncio.run(self.mcp.list_tools())]
        return {t["name"]: t for t in listed}


@pytest.fixture
def tools():
    made = Tools()
    for connector in registry.CONNECTORS:
        if isinstance(connector, AdobeConnector):
            connector.register_tools(made.box)
    return made


def test_the_tools_look_exactly_as_before(tools):
    golden = {t["name"]: t for t in json.loads(SNAPSHOT.read_text(encoding="utf-8"))["tools"]
              if t["name"].startswith("adobe_")}
    surface = tools.surface()
    assert surface.keys() == golden.keys() and len(golden) == 4
    for name, expected in golden.items():
        for key in ("description", "inputSchema", "outputSchema", "annotations"):
            assert surface[name][key] == expected[key], (name, key)


def test_only_the_first_adobe_connector_registers_them():
    for connector in registry.CONNECTORS:
        if isinstance(connector, AdobeConnector) and connector.name != "illustrator":
            made = Tools()
            connector.register_tools(made.box)
            assert made.functions == {}


def test_the_tools_reach_the_right_app(tools, monkeypatch, tmp_path):
    illustrator, indesign, photoshop = (registry.get(n) for n in ("illustrator", "indesign", "photoshop"))
    call = tools.functions
    seen = answering(monkeypatch, illustrator, {"name": "board.ai"})
    assert call["adobe_info"]("illustrator") == {"name": "board.ai"} and seen[0][1] == 30

    seen = answering(monkeypatch, indesign, 7)
    answer = call["adobe_run_script"]("indesign", "return 7;", timeout_seconds=9)
    assert answer == {"result": 7, "auto_version": "v1"}
    assert seen == [("return 7;", 9)] and tools.changes == ["indesign"]

    monkeypatch.setattr(illustrator, "capture", lambda which, size: f"{which} {size}".encode())
    assert call["adobe_capture"]("illustrator", "Artboard 1").data == b"Artboard 1 1600"

    file = tmp_path / "site.psd"
    file.write_bytes(b"x")
    answering(monkeypatch, photoshop, "site.psd")
    assert call["adobe_open"]("photoshop", str(file)) == {"opened": "site.psd"}
    log = (settings.HOME / "logs" / "activity.log").read_text(encoding="utf-8")
    assert re.search(r"indesign \| run_script\nreturn 7;", log) and "photoshop | open" in log


def test_a_blocked_script_changes_nothing(tools):
    with pytest.raises(BridgeError, match="Blocked"):
        tools.functions["adobe_run_script"]("illustrator", "doc.layers[0].remove();")
    assert tools.changes == [] and not (settings.HOME / "logs").exists()
