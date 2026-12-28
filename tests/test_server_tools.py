"""The tools Claude sees (server.py), with every app replaced by a recorder: each tool reaches
the right app with the right arguments, the delete guard and the activity log are in the way,
and anything unexpected comes back to Claude as a readable message."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import adobe, autocad, installer, launcher, revit, rhino, server  # noqa: E402
from arch_apps_mcp.core import settings  # noqa: E402
from arch_apps_mcp.core.errors import BridgeError  # noqa: E402


@pytest.fixture
def apps(tmp_path, monkeypatch):
    """Fake apps that write down every call. calls[-1] is the last one."""
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    for v in ("ARCH_APPS_READ_ONLY", "ARCH_APPS_ASK_BEFORE_OPENING"):
        monkeypatch.delenv(v, raising=False)
    calls: list[tuple] = []
    connected = {"autocad": True, "rhino": True, "revit": True, "illustrator": True}
    monkeypatch.setattr(server.time, "sleep", lambda s: None)

    def rec(name, answer=None):
        def f(*a, **kw):
            calls.append((name, a, kw))
            return answer(*a, **kw) if callable(answer) else answer
        return f

    pic = tmp_path / "pic.png"

    def rhino_call(op, **kw):
        if op == "capture":
            pic.write_bytes(b"PNG-rhino")
            return {"path": str(pic)}
        return {"layers": [{"name": "Walls"}]} if op == "layers" else {"op": op}

    def revit_call(op, payload=None, timeout=180):
        if op == "capture":
            pic.write_bytes(b"PNG-revit")
            return {"path": str(pic)}
        return {"op": op}

    monkeypatch.setattr(autocad, "running", lambda: {"connected": connected["autocad"]})
    monkeypatch.setattr(autocad.mac, "ensure_live", lambda: None)  # on a Mac: already connected
    monkeypatch.setattr(rhino, "running", lambda: {"connected": connected["rhino"]})
    monkeypatch.setattr(revit, "running", lambda: {"connected": connected["revit"]})
    monkeypatch.setattr(adobe, "is_running", lambda app: connected.get(app, False))
    monkeypatch.setattr(adobe, "running", lambda: {"photoshop": {"connected": False}})
    for name in ("info", "layers", "entities", "run_commands", "run_lisp", "check_connection",
                 "end_live", "open_file"):
        monkeypatch.setattr(autocad, name, rec(f"autocad.{name}", {"ok": name}))
    monkeypatch.setattr(autocad, "capture", rec("autocad.capture", b"PNG-acad"))
    monkeypatch.setattr(rhino, "call", rec("rhino.call", rhino_call))
    monkeypatch.setattr(revit, "call", rec("revit.call", revit_call))
    monkeypatch.setattr(adobe, "info", rec("adobe.info", {"name": "board.ai"}))
    monkeypatch.setattr(adobe, "run_jsx", rec("adobe.run_jsx", 7))
    monkeypatch.setattr(adobe, "capture", rec("adobe.capture", (b"PNG-adobe", "Artboard 1")))
    monkeypatch.setattr(adobe, "open_file", rec("adobe.open_file", "board.ai"))
    monkeypatch.setattr(launcher, "launch", rec("launch", lambda app, f, v: f"/apps/{app}"))
    monkeypatch.setattr(launcher, "wait_until", lambda check, s: check())
    monkeypatch.setattr(installer, "install_all", rec("install_all", [{"app": "rhino", "status": "ok"}]))
    monkeypatch.setattr(installer, "LAST", [])
    return calls, connected


def activity() -> str:
    f = settings.HOME / "logs" / "activity.log"
    return f.read_text(encoding="utf-8") if f.exists() else ""


def test_unexpected_errors_reach_claude_as_readable_messages():
    @server.tool(read_only=True, title="Boom")
    def boom() -> dict:
        raise KeyError("layer")

    @server.tool
    def plain() -> dict:
        raise BridgeError("already readable")

    with pytest.raises(BridgeError, match="KeyError: 'layer'"):
        boom()
    with pytest.raises(BridgeError, match="^already readable$"):
        plain()


@pytest.mark.parametrize("topic", ["autocad", "rhino", "revit", "adobe", "setup"])
def test_every_guide_is_there(topic):
    assert len(server.app_guide(topic)) > 200


def test_apps_status(apps, monkeypatch):
    out = server.apps_status()
    assert out["autocad"] == {"connected": True} and out["photoshop"] == {"connected": False}
    assert out["read_only_mode"] is False and out["activity_log"].endswith("activity.log")


def test_apps_status_finishes_autocad_setup_on_a_mac(apps, monkeypatch):
    monkeypatch.setattr(autocad, "IS_WIN", False)
    monkeypatch.setattr(installer, "LAST", [{"app": "autocad", "status": "AutoCAD wasn't found"},
                                            {"app": "rhino", "status": "ok"}])
    monkeypatch.setattr(installer, "install_autocad_mac", lambda: [{"app": "autocad", "status": "installed"}])
    assert server.apps_status()["addons"] == [{"app": "rhino", "status": "ok"},
                                              {"app": "autocad", "status": "installed"}]


def test_open_app_asks_first_when_the_user_wants_that(apps, monkeypatch):
    monkeypatch.setenv("ARCH_APPS_ASK_BEFORE_OPENING", "1")
    with pytest.raises(BridgeError, match='"Open Rhino\\?"'):
        server.open_app("rhino")
    assert server.open_app("rhino", user_confirmed=True)["status"] == "already open and connected"


def test_open_app_missing_file(apps, tmp_path):
    with pytest.raises(BridgeError, match="File not found"):
        server.open_app("rhino", file=str(tmp_path / "nope.3dm"))


@pytest.mark.parametrize("app,expect", [
    ("autocad", "autocad.open_file"), ("rhino", "rhino.call"),
    ("revit", "revit.call"), ("illustrator", "adobe.open_file"),
])
def test_open_app_opens_the_file_in_the_open_app(apps, tmp_path, app, expect):
    calls, _ = apps
    f = tmp_path / "project.file"
    f.write_bytes(b"x")
    out = server.open_app(app, file=str(f))
    assert out["status"].startswith("opened the file") and calls[-1][0] == expect
    assert "open_app (file in open app)" in activity()


def test_open_app_starts_the_app_and_waits(apps, monkeypatch):
    calls, connected = apps
    connected["revit"] = False
    out = server.open_app("revit", version="2025")
    assert calls[-1] == ("launch", ("revit", "", "2025"), {})
    assert out["started"] == "/apps/revit" and out["status"].startswith("still starting")
    connected["indesign"] = False
    with_connect = []

    def wait(check, s):
        connected["indesign"] = True
        with_connect.append(s)
        return check()

    monkeypatch.setattr(launcher, "wait_until", wait)
    assert server.open_app("indesign")["status"] == "open and connected"
    assert with_connect == [launcher.WAIT["indesign"]]


def test_open_app_autocad_on_a_mac_finishes_setup_and_asks_for_nothing(apps, monkeypatch):
    _, connected = apps
    connected["autocad"] = False
    monkeypatch.setattr(autocad, "IS_WIN", False)
    answers = iter([[{"status": "AutoCAD wasn't found"}], [{"status": "installed"}]])
    monkeypatch.setattr(installer, "install_autocad_mac", lambda: next(answers))
    out = server.open_app("autocad")
    assert out["setup"] == [{"status": "installed"}] and "connects by itself" in out["status"]


def test_install_addons_and_backup(apps, tmp_path):
    assert server.install_addons() == [{"app": "rhino", "status": "ok"}]
    f = tmp_path / "plan.3dm"
    f.write_bytes(b"3dm")
    assert Path(server.backup_file(str(f))["backup"]).read_bytes() == b"3dm"


def test_autocad_tools(apps):
    calls, _ = apps
    assert server.autocad_info() == {"ok": "info"}
    assert server.autocad_layers() == {"ok": "layers"}
    server.autocad_entities("A-WALL", 50)
    assert calls[-1] == ("autocad.entities", ("A-WALL", 50), {})
    server.autocad_run_commands(["_.-LAYER _M A-WALL _C 1  "])
    server.autocad_run_lisp("(+ 1 2)", timeout_seconds=9)
    assert calls[-1] == ("autocad.run_lisp", ("(+ 1 2)", 9), {})
    assert server.autocad_capture_view(zoom_extents=True).data == b"PNG-acad"
    server.autocad_check_connection()
    server.autocad_end_live()
    server.autocad_open("C:/plan.dwg")
    log = activity()
    assert "autocad | run_commands" in log and "(+ 1 2)" in log and "autocad | end_live" in log


def test_deletes_are_stopped_unless_allowed(apps):
    calls, _ = apps
    with pytest.raises(BridgeError):
        server.autocad_run_commands(["_.ERASE _ALL  "])
    with pytest.raises(BridgeError):
        server.autocad_run_lisp("(entdel e)")
    with pytest.raises(BridgeError):
        server.rhino_run_python("rs.DeleteObjects(ids)")
    with pytest.raises(BridgeError):
        server.rhino_run_command("_SelAll _Delete")
    with pytest.raises(BridgeError):
        server.revit_run_python("doc.Delete(el.Id)", transaction_name="x")
    with pytest.raises(BridgeError):
        server.adobe_run_script("illustrator", "doc.layers[0].remove();")
    assert calls == []                                   # nothing reached an app
    server.autocad_run_lisp("(entdel e)", allow_delete=True)
    assert calls[-1][0] == "autocad.run_lisp"


def test_read_only_mode_blocks_changes_but_not_looking(apps, monkeypatch):
    calls, _ = apps
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError):
        server.rhino_run_python("rs.AddLayer('x')")
    with pytest.raises(BridgeError):
        server.revit_set_parameters([{"id": 1, "parameter": "Mark", "value": "A"}], dry_run=False)
    server.revit_set_parameters([{"id": 1, "parameter": "Mark", "value": "A"}])   # preview is fine
    with pytest.raises(BridgeError):
        server.revit_run_python("result = doc.Title")        # no script at all: any could change something
    server.revit_query("Walls")                              # reading is fine
    assert [c[1][0] for c in calls] == ["set_parameters", "query"]


def test_read_only_mode_blocks_importing_into_the_open_rhino_model(apps, tmp_path, monkeypatch):
    calls, _ = apps
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    dwg, model = tmp_path / "אתר.dwg", tmp_path / "house.3DM"
    dwg.write_text("x")
    model.write_text("x")
    with pytest.raises(BridgeError, match="Look only"):
        server.rhino_open(str(dwg))
    with pytest.raises(BridgeError, match="Look only"):
        server.open_app("rhino", str(dwg))
    assert calls == []                                       # nothing reached Rhino
    server.rhino_open(str(model))                            # opening a model only looks
    server.open_app("rhino", str(model))
    assert [c[1] for c in calls] == [("open",), ("open",)]


def test_rhino_tools(apps, tmp_path):
    calls, _ = apps
    server.rhino_info()
    assert server.rhino_layers() == [{"name": "Walls"}]
    server.rhino_run_python("result = 1", timeout_seconds=5)
    assert calls[-1] == ("rhino.call", ("python",), {"timeout": 5, "code": "result = 1"})
    server.rhino_run_command("_-Layer _New Walls _Enter")
    assert server.rhino_capture_view(800, 600).data == b"PNG-rhino"
    with pytest.raises(BridgeError, match="File not found"):
        server.rhino_open(str(tmp_path / "nope.dxf"))
    f = tmp_path / "site.dxf"
    f.write_text("0\nEOF\n")
    server.rhino_open(str(f))
    assert calls[-1] == ("rhino.call", ("open",), {"path": str(f)})


def test_revit_tools(apps):
    calls, _ = apps
    server.revit_info()
    server.revit_query("Doors", ["Fire Rating"], 10)
    assert calls[-1] == ("revit.call", ("query", {"category": "Doors", "parameters": ["Fire Rating"],
                                                  "limit": 10}), {})
    server.revit_query("Walls")
    assert calls[-1][1][1]["parameters"] == []
    server.revit_set_parameters([{"id": 1, "parameter": "Mark", "value": "A"}], dry_run=False)
    assert "revit | set_parameters" in activity()
    server.revit_run_python("t = 1", transaction_name="Renumber doors")
    assert "run_python [Renumber doors]" in activity()
    assert server.revit_capture_view("A101").data == b"PNG-revit"


def test_adobe_tools(apps):
    calls, _ = apps
    assert server.adobe_info("illustrator") == {"name": "board.ai"}
    assert server.adobe_run_script("indesign", "return 7;") == {"result": 7}
    assert server.adobe_capture("illustrator", "Artboard 1").data == b"PNG-adobe"
    assert server.adobe_open("photoshop", "/x/site.psd") == {"opened": "board.ai"}
    log = activity()
    assert "indesign | run_script" in log and "photoshop | open" in log


def test_main_installs_then_serves(monkeypatch):
    order = []
    monkeypatch.setattr(installer, "install_in_background", lambda: order.append("install"))
    monkeypatch.setattr(server.mcp, "run", lambda: order.append("run"))
    server.main()
    assert order == ["install", "run"]
