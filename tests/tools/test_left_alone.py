"""The real tools on a Mac with AutoCAD open: Claude connects before a change, does nothing while the user is
in a command, and work in other apps leaves AutoCAD alone."""
import pytest
from fakes.autocad import APP, Mac, fresh_computer, set_up
from fakes.claude import call
from fakes.connector import png
from fakes.rhino import FakeRhino

from arch_apps_mcp.connectors import installing, registry
from arch_apps_mcp.connectors.autocad.mac import connecting, folder
from arch_apps_mcp.connectors.autocad.mac.backend import MacAutocad
from arch_apps_mcp.connectors.revit import client as revit_client
from arch_apps_mcp.connectors.rhino import client as rhino_client
from arch_apps_mcp.core.errors import BridgeError
from arch_apps_mcp.versions import sync


@pytest.fixture
def mac(tmp_path, monkeypatch):
    """AutoCAD is open in the background, and Claude can connect to it by itself. Every program that is
    started is written down in mac.ran."""
    fresh_computer(monkeypatch, tmp_path, "mac")
    monkeypatch.setattr(connecting, "KNOCK_WAIT", 0.3)
    monkeypatch.setattr(installing, "_last", {})
    monkeypatch.setattr(registry.get("autocad"), "_mac", MacAutocad())
    computer = Mac(monkeypatch)
    computer._osascript = computer._ps = lambda cmd: 0  # asked about the other apps: they aren't open
    set_up(tmp_path, monkeypatch)
    return computer


def came_forward(mac: Mac) -> list[list[str]]:
    return [cmd for cmd in mac.ran if cmd[0] == "open"]


def test_connects_before_the_automatic_version(mac, monkeypatch):
    """The drawing's name, and so its project, is only known from inside AutoCAD."""
    steps = []

    def version(app):
        steps.append(("version", app, len(came_forward(mac))))
        return {"auto_version": "a1"}

    monkeypatch.setattr(sync, "version_before_change", version)
    monkeypatch.setattr(registry.get("autocad"), "run_lisp", lambda *a: steps.append("change") or {"result": 1})
    assert call("autocad_run_lisp", "(+ 1 1)") == {"result": 1, "auto_version": {"auto_version": "a1"}}
    assert steps == [("version", "autocad", 1), "change"]


def test_nothing_runs_when_the_user_is_in_a_command(mac, monkeypatch):
    mac.user_in_command = True
    monkeypatch.setattr(sync, "version_before_change", lambda app: pytest.fail("must not run"))
    monkeypatch.setattr(registry.get("autocad"), "run_lisp", lambda *a: pytest.fail("must not run"))
    with pytest.raises(BridgeError, match="middle of a command"):
        call("autocad_run_lisp", "(+ 1 1)")


def test_one_tool_call_brings_autocad_forward_once(mac, monkeypatch):
    autocad = registry.get("autocad")

    def run_lisp(*args):
        for _ in range(2):
            folder.path("live.txt").unlink(missing_ok=True)  # live mode ended in the middle of the call
            with pytest.raises(BridgeError, match="Call the tool again"):
                autocad.connect()
        return {}

    monkeypatch.setattr(sync, "version_before_change", lambda app: None)
    monkeypatch.setattr(autocad, "run_lisp", run_lisp)
    call("autocad_run_lisp", "(+ 1 1)")
    assert len(came_forward(mac)) == 1
    autocad.connect()  # the next call may
    assert len(came_forward(mac)) == 2


@pytest.fixture
def model(tmp_path, monkeypatch):
    """The model the user works on in Rhino, in a folder of its own."""
    path = tmp_path / "villa" / "model.3dm"
    path.parent.mkdir()
    path.write_bytes(b"one")
    rhino = FakeRhino()
    rhino.on_mac, rhino.open_works = True, False  # opening is only answered, the model stays as it is
    rhino.add(path, modified=True)
    view = tmp_path / "view.png"

    def request(op, timeout, **params):
        if op == "capture":
            view.write_bytes(png(8, 6))
            return {"path": str(view)}
        return {"layers": []} if op == "layers" else rhino.request(op, timeout, **params)

    def no_revit(*args):
        raise BridgeError(revit_client.NOT_RUNNING)

    monkeypatch.setattr(rhino_client, "request", request)
    monkeypatch.setattr(revit_client, "send", no_revit)
    return path


def test_work_in_rhino_never_opens_autocad(mac, model):
    folder.path("knock-ok.txt").write_text("yes")  # connecting by itself has worked on this computer
    project = str(model.parent)
    assert call("apps_status")["rhino"]["connected"]
    call("rhino_info")
    call("rhino_layers")
    call("rhino_run_python", "result = 1")
    call("rhino_run_command", "_Line 0,0 1,1")
    model.write_bytes(b"model")
    call("rhino_capture_view")
    started = call("project_save", project, "first", start_project="Villa")
    model.write_bytes(b"two")
    saved = call("project_save", project, "second")
    call("project_status", project)
    call("project_history", project)
    call("rhino_open", str(model))

    assert mac.ran and came_forward(mac) == []
    for out in (started, saved):  # Claude can say that unsaved AutoCAD work isn't in the version
        skipped = [s for s in out["apps"]["skipped"] if s["app"] == "autocad"]
        assert len(skipped) == 1 and "AutoCAD" in skipped[0]["reason"]

    registry.get("autocad").connect()  # the same computer does open it for a real step
    assert came_forward(mac) == [["open", "-a", APP, str(folder.path(folder.HELPER))]]


@pytest.mark.parametrize("code", ["doc.Save()", "getattr(doc, 'Sa' + 've')()", "result = doc.Title"])
def test_look_only_runs_no_script_in_revit(monkeypatch, tmp_path, code):
    """A script can always find a way to change something, so none runs (same as the other apps)."""
    fresh_computer(monkeypatch, tmp_path, "win")
    ran = []
    monkeypatch.setattr(revit_client, "send", lambda op, *a: ran.append(op) or {"result": 1})
    call("revit_run_python", code)
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError, match="Look only"):
        call("revit_run_python", code)
    call("revit_info")  # reading still works
    assert ran == ["run", "info"]
