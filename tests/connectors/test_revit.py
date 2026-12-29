"""The Revit connector: a stand-in add-in socket, and fake Revit API objects that run the real scripts."""
import asyncio
import functools
import glob
import inspect
import json
import socketserver
import sys
import threading
import time
import types
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server" / "src"))

from mcp.types import ToolAnnotations  # noqa: E402

try:  # mcp 2.x
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP

from arch_apps_mcp import __version__, glow  # noqa: E402
from arch_apps_mcp.connectors import registry  # noqa: E402
from arch_apps_mcp.connectors.base import (  # noqa: E402
    CantAsk,
    Document,
    Health,
    Reloaded,
    Saved,
    Toolbox,
    ToReload,
)
from arch_apps_mcp.connectors.revit import RevitConnector, client, setup  # noqa: E402
from arch_apps_mcp.core import programs, settings, system  # noqa: E402
from arch_apps_mcp.core.errors import BridgeError  # noqa: E402

SNAPSHOT = ROOT / "tests" / "snapshots" / "tool_surface.json"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_READ_ONLY", raising=False)


@pytest.fixture
def revit():
    return RevitConnector()


def activity() -> str:
    f = settings.HOME / "logs" / "activity.log"
    return f.read_text(encoding="utf-8") if f.exists() else ""


def test_it_is_registered():
    assert isinstance(registry.get("revit"), RevitConnector)


# ------------------------------------------------------------------ the socket
@pytest.fixture
def addin(monkeypatch):
    seen = []

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            req = json.loads(self.rfile.readline())
            seen.append(req)
            resp = {"ok": False, "error": "Traceback: boom"} if req["op"] == "run" else \
                {"ok": True, "data": {"revit_version": "2025", "document": "Tower"}}
            self.wfile.write(json.dumps(resp).encode() + b"\n")

    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(client, "PORT", server.server_address[1])
    yield seen
    server.shutdown()


def test_the_client(addin, revit):
    assert revit.status() == {"connected": True, "revit_version": "2025", "document": "Tower"}
    assert revit.reachable() and revit.health() == Health(True, True, "Tower")
    revit.call("query", {"category": "Doors", "limit": 5})
    sent = dict(addin[-1])
    assert 0 < sent.pop("start_by") - time.time() <= 180     # the add-in drops it after this
    assert sent == {"category": "Doors", "limit": 5, "op": "query"}
    revit.open_file("~/x.rvt")
    assert addin[-1]["path"] == str(Path("~/x.rvt").expanduser())
    assert 180 < addin[-1]["start_by"] - time.time() < 600
    revit.call("open", {"path": "x"}, timeout=2000)          # the add-in itself waits 10 minutes at most
    assert addin[-1]["start_by"] - time.time() < 600
    with pytest.raises(BridgeError, match="boom"):
        revit.call("run", {"code": "x"})


def test_not_running(revit, monkeypatch):
    monkeypatch.setattr(client, "PORT", 9)
    monkeypatch.setattr(programs, "is_running", lambda program: False)
    state = revit.status()
    assert state["connected"] is False and "Always Load" in state["note"]
    assert revit.reachable() is False
    assert revit.health() == Health(False, False)


def test_open_but_not_connected_says_always_load(revit, monkeypatch):
    monkeypatch.setattr(client, "PORT", 9)
    monkeypatch.setattr(programs, "is_running", lambda program: True)
    assert revit.health() == Health(False, True, step="Reopen Revit and click Always Load.")


def test_an_add_in_that_answers_badly_is_reported(revit, monkeypatch):
    def silent(op, payload, timeout):
        raise BridgeError("Revit didn't answer in time.")

    monkeypatch.setattr(client, "send", silent)
    with pytest.raises(CantAsk, match="didn't answer in time"):
        revit.reachable()


def test_the_frame_shows_for_work_not_for_connection_checks(revit, monkeypatch):
    seen = []
    monkeypatch.setattr(client, "socket_call", lambda *a, **k: {})
    monkeypatch.setattr(glow, "working", lambda app: seen.append(app) or threading.Lock())
    revit.status()
    assert seen == []
    revit.call("run", {"code": "x"})
    assert seen == ["revit"]


def test_where_it_is_installed(revit, tmp_path, monkeypatch):
    for year in (2024, 2026):
        exe = tmp_path / "Autodesk" / f"Revit {year}" / "Revit.exe"
        exe.parent.mkdir(parents=True)
        exe.write_text("")
    monkeypatch.setattr(system, "name", lambda: "win")
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    look = glob.glob  # Windows patterns, on whatever system the tests run
    monkeypatch.setattr(glob, "glob", lambda pattern: look(pattern.replace("\\", "/")))
    assert Path(revit.installed()[0]).parent.name == "Revit 2026"
    assert Path(revit.installed("2024")[0]).parent.name == "Revit 2024"
    assert revit.program.start_seconds == 240
    monkeypatch.setattr(system, "name", lambda: "mac")
    assert revit.installed() == [] and not revit.exists_here


# ------------------------------------------------------------------ documents (the real scripts run)
class VDoc:
    def __init__(self, path, modified=False, linked=False, read_only=False, family=False):
        self.PathName, self.IsModified, self.IsLinked, self.IsReadOnly = path, modified, linked, read_only
        self.IsFamilyDocument = family
        self.saves = 0
        self.fail_close = False
        self.owner = None

    def Equals(self, other):
        return self is other

    def Save(self):
        self.saves += 1
        self.IsModified = False

    def Close(self, save):
        assert save is False
        if self.fail_close:
            raise Exception("Revit can't close it now")
        self.owner.docs.remove(self)


class FakeRevit:
    def __init__(self):
        self.docs: list[VDoc] = []
        self.active: VDoc | None = None
        self.opened: list[str] = []
        self.limits: list[float] = []

    def add(self, path, active=False, **kw):
        d = VDoc(path, **kw)
        d.owner = self
        self.docs.append(d)
        if active:
            self.active = d
        return d

    def OpenAndActivateDocument(self, path):
        self.opened.append(path)
        self.active = next((x for x in self.docs if x.PathName == path), None) or self.add(path)

    def send(self, op, payload, timeout):
        assert op == "run" and payload["transaction"] == ""
        self.limits.append(timeout)
        fake = self

        class Application:
            @property
            def Documents(self):
                return list(fake.docs)

        uiapp = types.SimpleNamespace(
            ActiveUIDocument=types.SimpleNamespace(Document=self.active) if self.active else None,
            Application=Application(),
            OpenAndActivateDocument=fake.OpenAndActivateDocument,
        )
        ns = {"result": None, "uiapp": uiapp, "doc": self.active}
        exec(compile(payload["code"], "<claude>", "exec"), ns)
        return {"result": ns["result"], "output": "", "changes": {}}


@pytest.fixture
def fake(monkeypatch):
    fake = FakeRevit()
    monkeypatch.setattr(client, "send", fake.send)
    return fake


def test_documents_are_projects_with_a_file(revit, fake):
    fake.add("model.rvt", active=True)
    fake.add("other.rvt", modified=True)
    fake.add("link.rvt", linked=True)
    fake.add("door.rfa", family=True)
    fake.add("")
    assert revit.documents() == [Document("model.rvt", False, True), Document("other.rvt", True, False)]
    assert revit.active_document() == "model.rvt"
    assert fake.limits == [10.0, 10.0]


def test_no_active_document(revit, fake):
    assert revit.active_document() is None and revit.documents() == []


def test_save(revit, fake):
    model = fake.add("model.rvt", modified=True)
    fake.add("locked.rvt", modified=True, read_only=True)
    other = fake.add("כיתה.rvt", modified=True)
    assert revit.save(["model.rvt", "locked.rvt"]) == [
        Saved("model.rvt", True), Saved("locked.rvt", False, "it is open read-only")]
    assert model.saves == 1 and other.saves == 0
    assert revit.save(["כיתה.rvt"]) == [Saved("כיתה.rvt", True)]
    assert fake.limits == [120.0, 120.0]


def test_reload(revit, fake):
    front = fake.add("model.rvt", active=True)
    fake.add("other.rvt")
    fake.add("gone.rvt")
    fake.add("busy.rvt", modified=True)
    fake.add("stuck.rvt").fail_close = True
    items = [ToReload("model.rvt", True), ToReload("other.rvt", True), ToReload("gone.rvt", False),
             ToReload("busy.rvt", True), ToReload("stuck.rvt", True), ToReload("never-open.rvt", True)]
    assert revit.reload(items) == [
        Reloaded("model.rvt", "failed", "reopen"),
        Reloaded("other.rvt", "reloaded"),
        Reloaded("gone.rvt", "closed"),
        Reloaded("busy.rvt", "failed", "unsaved"),
        Reloaded("stuck.rvt", "failed", error="Revit can't close it now"),
    ]
    assert fake.opened == ["other.rvt", "model.rvt"]  # the user's view is back in front
    assert fake.active is front and fake.limits == [120.0]


def test_the_active_document_that_is_gone(revit, fake):
    fake.add("gone.rvt", active=True)
    assert revit.reload([ToReload("gone.rvt", False)]) == [Reloaded("gone.rvt", "failed", "close")]


# ------------------------------------------------------------------ pictures and setup
def test_picture_takes_the_file_revit_wrote(revit, tmp_path, monkeypatch):
    asked = []

    def send(op, payload, timeout):
        asked.append((op, payload, timeout))
        (tmp_path / "pic - Floor Plan.png").write_bytes(b"PNG")  # Revit adds the view's name
        return {"path": str(tmp_path / "pic.png")}

    monkeypatch.setattr(client, "send", send)
    assert revit.picture(800) == b"PNG"
    assert asked == [("capture", {"view": "", "size": 800}, 180)]
    assert not list(tmp_path.glob("pic*.png"))


def test_install(revit, tmp_path, monkeypatch):
    addons = tmp_path / "addons"
    for framework in ("net48", "net8"):
        (addons / framework).mkdir(parents=True)
        (addons / framework / "ArchApps.Revit.dll").write_bytes(framework.encode())
    (addons / "arch_apps_revit.py").write_text("# handler")
    with zipfile.ZipFile(addons / "pylib.zip", "w") as z:
        z.writestr("json/__init__.py", "")
    monkeypatch.setattr(setup, "REVIT", addons)
    monkeypatch.setattr(system, "name", lambda: "win")
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData"))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "PF"))
    addins = tmp_path / "AppData" / "Autodesk" / "Revit" / "Addins"
    (tmp_path / "PF" / "Autodesk" / "Revit 2024").mkdir(parents=True)  # installed
    (addins / "2026").mkdir(parents=True)                              # used before

    result = revit.install_addon()
    assert [(r["app"], r["status"]) for r in result] == [
        ("revit 2024", "installed; reopen Revit if it is open"),
        ("revit 2026", "installed; reopen Revit if it is open")]
    for year, framework in ((2024, "net48"), (2026, "net8")):
        xml = (addins / str(year) / "ArchApps.addin").read_text()
        dll = Path(xml.split("<Assembly>")[1].split("</Assembly>")[0])
        assert dll.read_bytes() == framework.encode() and dll.parent.name.startswith(__version__)
        assert (dll.parent / "lib" / "json" / "__init__.py").exists()
        assert (dll.parent / "arch_apps_revit.py").exists()
    assert {r["status"] for r in revit.install_addon()} == {"ready"}

    (addons / "net8" / "ArchApps.Revit.dll").write_bytes(b"v2")  # an update: new folder, old one gone
    revit.install_addon()
    folders = list((settings.HOME / "revit" / "2026").iterdir())
    assert len(folders) == 1 and (folders[0] / "ArchApps.Revit.dll").read_bytes() == b"v2"

    (addons / "net48" / "ArchApps.Revit.dll").unlink()
    assert revit.install_addon()[0] == {"app": "revit 2024", "status": "add-in not built yet"}
    monkeypatch.setattr(system, "name", lambda: "mac")
    assert revit.install_addon() == []


# ------------------------------------------------------------------ the tools
def _server(connector):
    """A fresh MCP server with the connector's tools, registered as server.py registers them."""
    mcp = FastMCP("test")
    registered, events = {}, []

    def tool(fn=None, *, read_only=False, title=None):
        def add(f):
            hints = ToolAnnotations(title=title or f.__name__.replace("_", " ").capitalize(),
                                    readOnlyHint=read_only,
                                    destructiveHint=False if read_only else None, openWorldHint=False)
            @functools.wraps(f)
            def wrapper(*args, **kwargs):  # server.py wraps every tool like this
                return f(*args, **kwargs)

            registered[f.__name__] = wrapper
            wrapper.__doc__ = inspect.cleandoc(wrapper.__doc__)  # like the real one
            return mcp.tool(annotations=hints)(wrapper)

        return add(fn) if fn is not None else add

    def change(app, run):
        events.append(("version", app.name))
        return {**run(), "auto_version": "v1"}

    connector.register_tools(Toolbox(tool=tool, change=change))
    return mcp, registered, events


def test_the_tools_look_the_same_to_claude(revit):
    mcp, registered, _ = _server(revit)
    golden = {t["name"]: t for t in json.loads(SNAPSHOT.read_text(encoding="utf-8"))["tools"]
              if t["name"].startswith("revit_")}
    listed = [t.model_dump(by_alias=True, mode="json", exclude_none=False) for t in asyncio.run(mcp.list_tools())]
    assert {t["name"] for t in listed} == set(golden) == set(registered)
    for t in listed:
        want = golden[t["name"]]
        for key in ("title", "description", "inputSchema", "outputSchema", "annotations"):
            assert t.get(key) == want[key], (t["name"], key)


@pytest.fixture
def tools(revit, tmp_path, monkeypatch):
    _, registered, events = _server(revit)

    def send(op, payload, timeout):
        events.append((op, payload, timeout))
        if op == "capture":
            (tmp_path / "pic.png").write_bytes(b"PNG-revit")
            return {"path": str(tmp_path / "pic.png")}
        return {"op": op}

    monkeypatch.setattr(client, "send", send)
    return registered, events


CHANGES = [{"id": 1, "parameter": "Mark", "value": "A"}]


def test_reading_tools(tools):
    registered, events = tools
    assert registered["revit_info"]() == {"op": "info"}
    registered["revit_query"]("Doors", ["Fire Rating"], 10)
    registered["revit_query"]("Walls")
    assert events == [("info", None, 180),
                      ("query", {"category": "Doors", "parameters": ["Fire Rating"], "limit": 10}, 180),
                      ("query", {"category": "Walls", "parameters": [], "limit": 500}, 180)]
    assert registered["revit_capture_view"]("A101").data == b"PNG-revit"
    assert events[-1] == ("capture", {"view": "A101", "size": 1600}, 180)


def test_changes_keep_a_version_first(tools):
    registered, events = tools
    assert registered["revit_set_parameters"](CHANGES, dry_run=False)["auto_version"] == "v1"
    assert events == [("version", "revit"), ("set_parameters", {"changes": CHANGES, "dry_run": False}, 180)]
    events.clear()
    out = registered["revit_run_python"]("t = 1", transaction_name="Renumber doors", timeout_seconds=5)
    assert out["auto_version"] == "v1"
    assert events == [("version", "revit"), ("run", {"code": "t = 1", "transaction": "Renumber doors"}, 5)]
    assert "revit | set_parameters" in activity() and "run_python [Renumber doors]" in activity()


def test_previews_and_reading_code_keep_no_version(tools):
    registered, events = tools
    assert "auto_version" not in registered["revit_set_parameters"](CHANGES)
    assert "auto_version" not in registered["revit_run_python"]("result = doc.Title")
    assert [e[0] for e in events] == ["set_parameters", "run"]
    assert "run_python [read]" in activity()


def test_deleting_is_refused_before_anything_happens(tools):
    registered, events = tools
    with pytest.raises(BridgeError):
        registered["revit_run_python"]("doc.Delete(el.Id)", transaction_name="x")
    assert events == [] and activity() == ""
    registered["revit_run_python"]("doc.Delete(el.Id)", transaction_name="x", allow_delete=True)
    assert events[-1][0] == "run"


def test_look_only(tools, monkeypatch):
    registered, events = tools
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError):
        registered["revit_set_parameters"](CHANGES, dry_run=False)
    with pytest.raises(BridgeError):
        registered["revit_run_python"]("result = doc.Title")  # any script could change something
    registered["revit_set_parameters"](CHANGES)               # the preview is fine
    registered["revit_query"]("Walls")
    assert [e[0] for e in events] == ["set_parameters", "query"]
