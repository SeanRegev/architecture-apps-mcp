"""RhinoConnector: its documents, tools and plugin, against a fake Rhino, and the real bridge file."""
import contextlib
import json
import runpy
import socket
import sys
import time
import types
from pathlib import Path

import pytest
from fakes import rhino as fakes
from toolcheck import Tools, golden, registered

from arch_apps_mcp import __version__, glow
from arch_apps_mcp.connectors import addons, base, registry
from arch_apps_mcp.connectors.base import CantAsk, Document, Health, Reloaded, Saved, ToReload
from arch_apps_mcp.connectors.rhino import RhinoConnector, client, setup
from arch_apps_mcp.core import programs, settings, system
from arch_apps_mcp.core.errors import BridgeError


@pytest.fixture(autouse=True)
def own_home(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_READ_ONLY", raising=False)


@pytest.fixture
def app():
    return RhinoConnector()


@pytest.fixture
def rhino(monkeypatch):
    fake = fakes.FakeRhino()
    monkeypatch.setattr(client, "request", fake.request)
    return fake


def activity_log() -> str:
    return (settings.HOME / "logs" / "activity.log").read_text(encoding="utf-8")


# ------------------------------------------------------------------ who it is
def test_it_is_registered():
    assert isinstance(registry.get("rhino"), RhinoConnector)


@pytest.mark.parametrize("code", ["rs.DeleteObjects(ids)", "_SelAll _Delete", "import os; os.remove('x')"])
def test_deleting_is_blocked(app, code):
    with pytest.raises(BridgeError):
        app.check_script(code, False)
    app.check_script(code, True)


def test_normal_work_is_allowed_except_in_look_only_mode(app, monkeypatch):
    app.check_script("rs.AddLayer('Walls')", False)
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError, match="Look only"):
        app.check_script("rs.AddLayer('Walls')", False)


def test_starting_a_wanted_version(app, tmp_path, monkeypatch):
    for version in ("7", "8"):
        exe = tmp_path / f"Rhino {version}" / "System" / "Rhino.exe"
        exe.parent.mkdir(parents=True)
        exe.write_text("")
    pattern = str(tmp_path / "Rhino *" / "System" / "Rhino.exe")
    monkeypatch.setattr(RhinoConnector, "program", programs.Program(windows=(pattern,)))
    monkeypatch.setattr(system, "name", lambda: "win")
    started = []
    monkeypatch.setattr(programs, "start", lambda target, file="": started.append((target, file)))
    assert Path(app.start()).parts[-3] == "Rhino 8"
    app.start("house.3dm", version="7")
    assert Path(started[-1][0]).parts[-3] == "Rhino 7" and started[-1][1] == "house.3dm"


# ------------------------------------------------------------------ is it there
def test_status_never_shows_the_frame_and_every_other_call_does(app, rhino, monkeypatch):
    frames = []

    @contextlib.contextmanager
    def working(name):
        frames.append(name)
        yield

    monkeypatch.setattr(glow, "working", working)
    rhino.add("/x/house.3dm")
    assert app.status() == {"connected": True, "rhino_version": "8.0", "document": "house.3dm"}
    assert app.reachable() and app.health() == Health(True, True, "house.3dm") and frames == []
    assert {timeout for _, timeout, _ in rhino.calls} == {5}
    app.call("info")
    assert frames == ["rhino"]


def test_nobody_on_the_port_means_not_running(app, monkeypatch):
    monkeypatch.setattr(client, "PORT", fakes.free_port())
    assert app.status() == {"connected": False, "note": client.NOT_RUNNING}


def test_not_running(app, rhino, monkeypatch):
    rhino.fail["ping"] = BridgeError(client.NOT_RUNNING)
    monkeypatch.setattr(app, "is_running", lambda: False)
    assert app.reachable() is False
    assert app.health().connected is False and app.health().running is False


def test_running_but_silent(app, rhino, monkeypatch):
    rhino.fail["ping"] = BridgeError("Rhino didn't answer in time.")
    monkeypatch.setattr(app, "is_running", lambda: True)
    with pytest.raises(CantAsk, match="didn't answer in time"):
        app.reachable()
    assert app.health() == Health(False, True, step="Close Rhino and open it again.")


def test_no_open_file_is_still_connected(app, rhino):
    assert app.health() == Health(True, True, "")


def test_the_notes_never_ask_for_a_python_file():
    for text in (client.NOT_RUNNING, client.BUSY):
        assert ".py" not in text and "ArchApps in" not in text and "RunPythonScript" not in text


# ------------------------------------------------------------------ documents
def test_documents_are_the_ones_with_a_file(app, rhino):
    rhino.add("/p/ground.3dm", modified=True)
    rhino.add("/p/back.3dm", active=False)
    rhino.add("", modified=True, active=False)
    assert app.documents() == [Document("/p/ground.3dm", True, True), Document("/p/back.3dm", False, False)]
    assert rhino.calls[-1][1] == base.ASK_SECONDS and rhino.calls[-1][2]["wait"] == base.ASK_SECONDS


def test_active_document(app, rhino):
    rhino.add("/p/ground.3dm")
    assert app.active_document() == "/p/ground.3dm"
    rhino.add("")
    assert app.active_document() is None


def test_save_only_the_wanted_documents(app, rhino):
    ground = rhino.add("/p/קומה.3dm", modified=True)
    other = rhino.add("/p/other.3dm", modified=True, active=False)
    assert app.save(["/p/קומה.3dm"]) == [Saved("/p/קומה.3dm", True)]
    assert (ground.saves, other.saves) == (1, 0) and rhino.calls[-1][1] == base.WORK_SECONDS


def test_save_that_rhino_refuses(app, rhino):
    rhino.add("/p/ground.3dm", modified=True, save_ok=False)
    assert app.save(["/p/ground.3dm"]) == [Saved("/p/ground.3dm", False, "Rhino didn't save it.")]


def test_rhino_7_without_save_writes_the_file(app, rhino):
    rhino.has_open_documents = False  # older Rhino: only the active document
    doc = rhino.add("/p/ground.3dm", modified=True, cls=fakes.OldRhinoDoc)
    assert app.save(["/p/ground.3dm"]) == [Saved("/p/ground.3dm", True)]
    assert doc.saves == 1 and doc.Modified is False


# ------------------------------------------------------------------ reload
GROUND = ToReload("/p/ground.3dm", True)
GONE = ToReload("/p/ground.3dm", False)


def test_reload_opens_the_file_again(app, rhino):
    old = rhino.add(GROUND.path)
    assert app.reload([GROUND, ToReload("/p/closed.3dm", True)]) == [Reloaded(GROUND.path, "reloaded")]
    assert rhino.active is not old
    assert ("open", base.WORK_SECONDS, {"wait": base.WORK_SECONDS, "path": GROUND.path}) in rhino.calls
    rhino.open_works = False
    assert app.reload([GROUND]) == [Reloaded(GROUND.path, "failed", "reopen")]


def test_reload_never_throws_away_unsaved_work(app, rhino):
    doc = rhino.add(GROUND.path, modified=True)
    for item in (GROUND, GONE):
        assert app.reload([item]) == [Reloaded(GROUND.path, "failed", "unsaved")]
    assert rhino.docs == [doc] and set(rhino.ops()) == {"python"}


def test_reload_closes_a_file_that_is_gone(app, rhino):
    rhino.add(GONE.path)
    assert app.reload([GONE]) == [Reloaded(GONE.path, "closed")]
    assert rhino.calls[-2][2]["command"] == "_-New _None _Enter"
    rhino.add(GONE.path)
    rhino.new_works = False
    assert app.reload([GONE]) == [Reloaded(GONE.path, "failed", "close")]


def test_reload_leaves_documents_that_are_not_in_front(app, rhino):
    rhino.add("/p/back.3dm", active=False)
    rhino.add("/p/gone.3dm", active=False)
    assert app.reload([ToReload("/p/back.3dm", True), ToReload("/p/gone.3dm", False)]) == [
        Reloaded("/p/back.3dm", "failed", "reopen"), Reloaded("/p/gone.3dm", "failed", "close")]
    assert rhino.ops() == ["python"]


def test_reload_on_a_mac_never_closes(app, rhino):
    rhino.on_mac, rhino.open_works = True, False  # a Mac only brings an open file to the front
    rhino.add(GROUND.path)
    assert app.reload([GROUND]) == [Reloaded(GROUND.path, "failed", "reopen")]
    assert app.reload([GONE]) == [Reloaded(GONE.path, "failed", "close")]
    assert "command" not in rhino.ops()


def test_reload_reports_an_error_and_logs_an_unexpected_one(app, rhino):
    rhino.add(GROUND.path)
    rhino.fail["open"] = BridgeError("Rhino reported an error:\nno")
    assert app.reload([GROUND]) == [Reloaded(GROUND.path, "failed", error="Rhino reported an error:\nno")]
    rhino.fail["open"] = ValueError("")
    assert app.reload([GROUND]) == [Reloaded(GROUND.path, "failed", error="Rhino didn't answer: ValueError")]
    assert "rhino | reload FAILED" in activity_log()


# ------------------------------------------------------------------ opening and pictures
def test_look_only_mode_never_imports_into_the_open_model(app, rhino, monkeypatch):
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError, match="Look only"):
        app.open_file("/p/אתר.dwg")
    assert rhino.calls == []
    app.open_file("/p/house.3DM")  # opening a model only looks
    assert rhino.calls == [("open", 120, {"path": str(Path("/p/house.3DM"))})]


def test_picture_is_taken_and_its_file_removed(app, rhino, tmp_path):
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"PNG")
    rhino.answers["capture"] = {"path": str(shot)}
    assert app.picture(800) == b"PNG" and not shot.exists()
    assert rhino.calls == [("capture", 60, {"width": 800, "height": 600, "zoom_extents": False})]


# ------------------------------------------------------------------ tools
def test_tools_are_exactly_the_golden_ones(app):
    assert registered(app) == golden("rhino_") and len(golden("rhino_")) == 6


def test_looking_tools(app, rhino, tmp_path):
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"PNG-rhino")
    rhino.answers.update(info={"name": "house"}, layers={"layers": [{"name": "Walls"}]},
                         capture={"path": str(shot)})
    tools = Tools(app)
    assert tools["rhino_info"]() == {"name": "house"}
    assert tools["rhino_layers"]() == [{"name": "Walls"}]
    assert tools["rhino_capture_view"](800, 600).data == b"PNG-rhino"
    assert rhino.calls == [("info", 20, {}), ("layers", 30, {}),
                           ("capture", 60, {"width": 800, "height": 600, "zoom_extents": False})]
    assert tools.changes == []


def test_changing_tools_keep_a_version_first(app, rhino):
    rhino.answers.update(python={"result": 1}, command={"ran": True})
    tools = Tools(app)
    assert tools["rhino_run_python"]("result = 1", timeout_seconds=5) == {"result": 1, "auto_version": "v1"}
    assert tools["rhino_run_command"]("_-Layer _New Walls _Enter") == {"ran": True, "auto_version": "v1"}
    assert rhino.calls == [("python", 5, {"code": "result = 1"}),
                           ("command", 120, {"command": "_-Layer _New Walls _Enter"})]
    assert tools.changes == ["rhino", "rhino"]
    assert "rhino | run_python" in activity_log() and "rhino | run_command" in activity_log()


def test_changing_tools_refuse_deleting_before_anything_else(app, rhino):
    tools = Tools(app)
    with pytest.raises(BridgeError, match="allow_delete"):
        tools["rhino_run_python"]("rs.DeleteObjects(ids)")
    with pytest.raises(BridgeError, match="allow_delete"):
        tools["rhino_run_command"]("_SelAll _Delete")
    assert rhino.calls == [] and tools.changes == [] and not (settings.HOME / "logs").exists()


def test_open_tool(app, rhino, tmp_path):
    tools = Tools(app)
    with pytest.raises(BridgeError, match="File not found"):
        tools["rhino_open"](str(tmp_path / "nope.dxf"))
    site = tmp_path / "site.dxf"
    site.write_text("0\nEOF\n")
    tools["rhino_open"](str(site))
    assert rhino.calls == [("open", 120, {"path": str(site)})] and "rhino | open" in activity_log()


# ------------------------------------------------------------------ installing the plugin
@pytest.fixture
def shipped(tmp_path, monkeypatch):
    """The plugin files as the package ships them."""
    folder = tmp_path / "addons"
    for build, content in (("net48", b"rhp48"), ("net7.0", b"rhp7")):
        (folder / "rhino" / build).mkdir(parents=True)
        (folder / "rhino" / build / "ArchApps.rhp").write_bytes(content)
    (folder / "rhino" / "net48" / "arch_apps_rhino_bridge.py").write_text("# bridge")
    (folder / "rhino" / "net48" / "arch_apps_rhino_stop.py").write_text("# stop")
    monkeypatch.setattr(addons, "ADDONS", folder)
    return folder / "rhino"


@pytest.fixture
def windows(tmp_path, monkeypatch):
    """A Windows computer without Rhino. -> Rhino's folder for this user"""
    monkeypatch.setattr(system, "name", lambda: "win")
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData"))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "PF"))
    return tmp_path / "AppData" / "McNeel" / "Rhinoceros"


@pytest.fixture
def mac(tmp_path, monkeypatch):
    """A Mac without Rhino. -> Rhino's folder for this user"""
    monkeypatch.setattr(system, "name", lambda: "mac")
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    return tmp_path / "home" / "Library" / "Application Support" / "McNeel" / "Rhinoceros"


def installed_plugins() -> dict:
    return json.loads((settings.HOME / "rhino" / "plugin.json").read_text())


def test_install_on_windows(app, shipped, windows):
    (windows / "8.0").mkdir(parents=True)
    package = windows / "packages" / "8.0" / "ArchApps"
    (package / "0.0.1").mkdir(parents=True)  # an earlier version
    folder = package / __version__
    assert app.install_addon() == [{"app": "rhino 8", "path": str(folder), "status": setup.REOPEN}]
    assert (folder / "ArchApps.rhp").read_bytes() == b"rhp7"
    assert "name: ArchApps" in (folder / "manifest.yml").read_text()
    assert (package / "manifest.txt").read_text() == __version__  # the version Rhino loads
    assert not (package / "0.0.1").exists()
    assert (settings.HOME / "rhino" / "arch_apps_rhino_bridge.py").exists()
    assert installed_plugins() == {"8": str(folder / "ArchApps.rhp")}
    assert app.install_addon()[0]["status"] == "ready"
    (shipped / "net7.0" / "ArchApps.rhp").write_bytes(b"new")
    assert app.install_addon()[0]["status"] == setup.REOPEN
    assert (folder / "ArchApps.rhp").read_bytes() == b"new"


def test_install_finds_a_rhino_that_was_never_opened(app, shipped, windows, tmp_path):
    (tmp_path / "PF" / "Rhino 7").mkdir(parents=True)
    assert [r["app"] for r in app.install_addon()] == ["rhino 7"]


def test_install_waits_while_rhino_holds_the_file(app, shipped, windows, monkeypatch):
    (windows / "8.0").mkdir(parents=True)

    def locked(src, dest):
        raise PermissionError("in use")

    monkeypatch.setattr(addons, "put_file", locked)
    status = app.install_addon()[0]["status"]
    assert status == "update waiting: ask the user to quit Rhino, then call install_addons (in use)"


def test_install_on_a_mac_with_rhino_7(app, shipped, mac):
    (mac / "7.0").mkdir(parents=True)
    result = app.install_addon()
    plugin = mac / "MacPlugIns" / "ArchApps.rhp"  # a folder: Rhino 7 only looks in the shared one
    assert [r["app"] for r in result] == ["rhino 7"] and "Cmd+Q" in result[0]["status"]
    assert (plugin / "ArchApps.rhp").read_bytes() == b"rhp48"
    assert (plugin / "arch_apps_rhino_bridge.py").exists() and (plugin / "arch_apps_rhino_stop.py").exists()
    assert installed_plugins() == {"7": str(plugin / "ArchApps.rhp")}
    assert app.install_addon()[0]["status"] == "ready"


def test_install_on_a_mac_with_rhino_8_and_later_7(app, shipped, mac):
    old = mac / "packages" / "8.0" / "ArchApps" / "0.7.5"  # where earlier versions put it
    other = mac / "packages" / "8.0" / "Lunchbox"
    for folder in (old, other, mac / "8.0"):
        folder.mkdir(parents=True)
    app.install_addon()
    own = mac / "8.0" / "MacPlugIns" / "ArchApps.rhp"
    assert (own / "ArchApps.rhp").read_bytes() == b"rhp7"
    assert not old.exists() and other.exists() and not (mac / "MacPlugIns").exists()
    (mac / "7.0").mkdir()
    result = app.install_addon()
    assert [r["app"] for r in result] == ["rhino 7", "rhino 8"]
    assert len({r["path"] for r in result}) == 1  # one copy, so Rhino 8 doesn't find it twice
    assert (mac / "MacPlugIns" / "ArchApps.rhp" / "ArchApps.rhp").read_bytes() == b"rhp48" and not own.exists()


def test_each_rhino_gets_its_build(shipped):
    assert setup.build_for("7.0") == shipped / "net48" / "ArchApps.rhp"
    assert setup.build_for("8.0") == shipped / "net7.0" / "ArchApps.rhp"
    (shipped / "net7.0" / "ArchApps.rhp").unlink()
    assert setup.build_for("8.0") == shipped / "net48" / "ArchApps.rhp"


def test_install_without_a_build_says_so(app, windows, tmp_path, monkeypatch):
    monkeypatch.setattr(addons, "ADDONS", tmp_path / "empty")
    (windows / "8.0").mkdir(parents=True)
    assert app.install_addon() == [{"app": "rhino 8", "status": setup.NO_BUILD}]


# ------------------------------------------------------------------ the real bridge file
@pytest.fixture
def host(monkeypatch):
    running = fakes.BridgeHost(monkeypatch)
    monkeypatch.setattr(client, "PORT", running.port)
    yield running
    running.close()


ADD_ONE = "doc.Objects.append(doc.new_object(1))"


def test_bridge_roundtrip(app, host):
    assert app.status()["connected"] is True
    assert app.call("info")["units"] == "Centimeters"
    layers = app.call("layers")["layers"]
    assert layers[0] == {"name": "קירות::Exterior", "color": "#ff0010", "visible": True,
                         "locked": False, "objects": 3}
    assert layers[1]["name"] == "Interior"
    code = "print('שלום')\nresult = {'n': doc.Objects.Count, 'u': str(doc.ModelUnitSystem)}"
    out = app.call("python", code=code)
    assert out["result"] == {"n": 7, "u": "Centimeters"} and "שלום" in out["output"]
    assert app.call("command", command="_Zoom _Extents")["ran"] is True
    assert app.call("python", code="for i in range(3):\n    show(0)\nresult = 'live'")["result"] == "live"
    changes = app.call("python", code=f"for i in range(2):\n    {ADD_ONE}")["changes"]
    assert changes["objects_by_layer"] == {"Interior": 2}
    assert (changes["objects_before"], changes["objects_after"]) == (7, 9)


def test_bridge_reports_a_script_error(app, host):
    with pytest.raises(BridgeError, match="ZeroDivisionError"):
        app.call("python", code="1/0")


def test_bridge_never_runs_a_timed_out_script_later(app, host):
    """Rhino is busy, Claude gives up and sends the script again: it runs once, not twice."""
    host.bridge.busy = True  # a command or dialog holds Rhino
    with pytest.raises(BridgeError, match="dropped; nothing was changed"):
        app.call("python", timeout=0.3, code=ADD_ONE)
    host.bridge.busy = False
    changes = app.call("python", timeout=10, code=ADD_ONE)["changes"]
    assert (changes["objects_before"], changes["objects_after"]) == (7, 8)
    assert app.call("info")["objects"] == 8


def test_bridge_drops_a_late_request_even_if_the_client_is_gone(app, host):
    host.bridge.busy = True
    request = {"op": "python", "code": ADD_ONE, "start_by": time.time() + 0.2}
    with socket.create_connection(("127.0.0.1", host.port)) as s:
        s.sendall(json.dumps(request).encode() + b"\n")
    time.sleep(0.5)
    host.bridge.busy = False
    assert app.call("info")["objects"] == 7


def test_bridge_says_a_slow_script_is_still_running(app, host):
    with pytest.raises(BridgeError, match="still working"):
        app.call("python", timeout=0.3, code=f"import time; time.sleep(1)\n{ADD_ONE}")
    assert app.call("info", timeout=10)["objects"] == 8  # it did finish, once


def test_bridge_job_is_either_run_or_dropped(host):
    script = host.script
    late = script.Job({"start_by": time.time() - 1})
    assert late.start() is False and late.give_up()["error"] == script.DROPPED
    given_up = script.Job({"start_by": time.time() + 60})
    assert given_up.give_up()["error"] == script.DROPPED and given_up.start() is False
    finished = script.Job({"wait": 5})
    assert finished.wait_seconds() == 5 and finished.start() is True
    finished.box["ok"] = True
    finished.done.set()
    assert finished.give_up() == {"ok": True}  # done at the last moment: the real answer


def test_bridge_in_the_middle_of_a_command_is_busy_not_disconnected(app, host, monkeypatch):
    monkeypatch.setattr(host.script, "PING_WAIT", 0.2)
    host.bridge.busy = True
    state = app.status()
    assert state["connected"] is True and state["busy"] is True and "press Esc" in state["note"]
    host.bridge.busy = False
    state = app.status()
    assert state["connected"] is True and state["document"] == "house.3dm" and "busy" not in state


def test_bridge_with_no_file_open_is_connected(app, host, monkeypatch):
    opened = []

    def open_doc(path):
        opened.append(path)
        host.rhino.RhinoDoc.ActiveDoc = types.SimpleNamespace(Name="house.3dm")

    monkeypatch.setattr(host.rhino, "RhinoDoc", types.SimpleNamespace(ActiveDoc=None, Open=open_doc))
    assert app.status() == {"connected": True, "rhino_version": "8.0", "document": None}
    with pytest.raises(BridgeError, match="No file is open in Rhino"):
        app.call("info")
    with pytest.raises(BridgeError, match="Open a Rhino file first"):
        app.call("open", path="/x/site.dwg")
    assert app.call("open", path="/x/house.3dm")["ok"] is True and opened == ["/x/house.3dm"]


def test_bridge_is_woken_up_but_never_inside_a_command(app, host, monkeypatch):
    """Rhino in the background may not become idle: the bridge asks its main thread directly."""
    in_command = [True]
    host.rhino.RhinoApp.Idle.clear()  # no Idle at all
    command = types.SimpleNamespace(InCommand=lambda: in_command[0])
    monkeypatch.setattr(host.rhino, "Commands", types.SimpleNamespace(Command=command), raising=False)
    monkeypatch.setattr(sys.modules["System"], "Action", lambda f: f, raising=False)
    host.rhino.RhinoApp.InvokeOnUiThread = lambda f: f()
    with pytest.raises(BridgeError, match="dropped"):
        app.call("info", timeout=0.3)  # the user is drawing: hands off
    in_command[0] = False
    assert app.call("info", timeout=5)["objects"] == 7
    host.rhino.RhinoApp.Idle += host.bridge.idle  # so the fixture can take it off again


# ------------------------------------------------------------------ the bridge started by hand
@pytest.fixture
def by_hand(host, monkeypatch, tmp_path):
    """The bridge script as Rhino runs it: a port of its own and a plugin list. -> (script, loaded, plugin)"""
    script = host.script
    monkeypatch.setattr(script, "PORT", fakes.free_port())
    monkeypatch.setattr(script, "HOME", str(tmp_path))
    host.rhino.RhinoApp.ExeVersion = 8
    loaded = []
    monkeypatch.setattr(sys.modules["System"], "Guid", lambda g: g, raising=False)
    plugin_api = types.SimpleNamespace(Find=lambda g: "plugin" if loaded else None, LoadPlugIn=loaded.append)
    monkeypatch.setattr(host.rhino, "PlugIns", types.SimpleNamespace(PlugIn=plugin_api), raising=False)
    plugin = tmp_path / "ArchApps.rhp"
    plugin.write_text("x")
    (tmp_path / "rhino").mkdir()
    (tmp_path / "rhino" / "plugin.json").write_text(json.dumps({"8": str(plugin)}))
    yield script, loaded, str(plugin)
    started = sys.modules["scriptcontext"].sticky.get(script.KEY)
    if started:
        started.stop()


def test_connecting_twice_never_disconnects(by_hand, capsys):
    script, loaded, plugin = by_hand
    sticky = sys.modules["scriptcontext"].sticky
    script.start()
    first = sticky[script.KEY]
    assert loaded == [plugin] and "by itself" in capsys.readouterr().out  # added to Rhino for good
    script.start()
    assert sticky[script.KEY] is first and first.alive and "already connected" in capsys.readouterr().out
    runpy.run_path(str(fakes.ADDON / "arch_apps_rhino_stop.py"))
    assert sticky[script.KEY] is None and first.alive is False
    script.start()
    assert sticky[script.KEY].alive and loaded == [plugin]


def test_a_second_rhino_window_says_so(by_hand, host, monkeypatch, capsys):
    script, loaded, _ = by_hand
    monkeypatch.setattr(script, "PORT", host.port)  # the first window's bridge has it
    script.start()
    assert "another Rhino is open" in capsys.readouterr().out and loaded == []


def test_a_plugin_that_cant_be_added_doesnt_stop_the_connection(by_hand, tmp_path):
    script, loaded, _ = by_hand
    (tmp_path / "rhino" / "plugin.json").write_text("{}")
    assert script.add_plugin() is False
    (tmp_path / "rhino" / "plugin.json").unlink()
    script.start()
    assert sys.modules["scriptcontext"].sticky[script.KEY].alive and loaded == []


@pytest.mark.parametrize("name", ['a" _Enter _-SelAll _Delete ".3dm', "a\n_Delete.3dm", "a\r_Delete.dwg"])
def test_a_file_name_cannot_start_a_rhino_command(monkeypatch, name):
    sent = []
    monkeypatch.setattr(client, "request", lambda op, *a, **k: sent.append(op) or {})
    with pytest.raises(BridgeError, match="rename the file"):
        RhinoConnector().open_file("/villa/" + name)
    assert sent == []


def test_the_bridge_scripts_stay_python2_compatible():
    """Rhino 7 runs them with Python 2.7."""
    for name in ("arch_apps_rhino_bridge.py", "arch_apps_rhino_stop.py"):
        code = (fakes.ADDON / name).read_text(encoding="utf-8")
        compile(code, name, "exec")
        assert not any(new in code for new in (' f"', " f'", "nonlocal", "->")), name
