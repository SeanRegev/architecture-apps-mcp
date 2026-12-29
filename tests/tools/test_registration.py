"""tools/registration.py: every tool gives readable errors, and every change keeps a version first."""
import contextlib

import pytest
from fakes.claude import call
from fakes.connector import FakeConnector, install

from arch_apps_mcp.connectors import registry
from arch_apps_mcp.core import settings
from arch_apps_mcp.core.errors import BridgeError
from arch_apps_mcp.tools import registration
from arch_apps_mcp.versions import project, sync

AUTO = {"auto_version": "abcd1234", "file": "model.3dm", "project": "Villa"}


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_READ_ONLY", raising=False)


# ------------------------------------------------------------------ tool
def test_errors_reach_claude_as_readable_messages():
    @registration.tool(read_only=True, title="Boom")
    def boom() -> dict:
        raise KeyError("layer")

    @registration.tool
    def plain() -> dict:
        raise BridgeError("already readable")

    with pytest.raises(BridgeError, match="^KeyError: 'layer'$"):
        call("boom")
    with pytest.raises(BridgeError, match="^already readable$"):
        call("plain")


def test_a_tool_runs_inside_every_apps_one_call(monkeypatch):
    steps = []

    class Watched(FakeConnector):
        @contextlib.contextmanager
        def one_call(self):
            steps.append(f"{self.name} in")
            try:
                yield
            finally:
                steps.append(f"{self.name} out")

    install(monkeypatch, Watched("draw"), Watched("model"))

    @registration.tool
    def work(fails: bool = False) -> dict:
        steps.append("work")
        if fails:
            raise BridgeError("no")
        return {}

    around = ["draw in", "model in", "work", "model out", "draw out"]
    call("work")
    assert steps == around
    steps.clear()
    with pytest.raises(BridgeError):
        call("work", fails=True)
    assert steps == around


def test_an_older_sdk_without_screens_gets_the_plain_tool(monkeypatch):
    monkeypatch.setattr(registration, "apps", None)
    assert registration._meta("ui://x", ["model"]) == {}


# ------------------------------------------------------------------ change
@pytest.fixture
def draw(monkeypatch):
    app = FakeConnector("draw", "Draw")
    install(monkeypatch, app)
    return app


def test_connects_then_keeps_a_version_then_changes(draw, monkeypatch):
    order = []
    monkeypatch.setattr(draw, "before_change", lambda: order.append("connect"))
    monkeypatch.setattr(sync, "version_before_change", lambda app: order.append(app) or AUTO)
    out = registration.change(draw, lambda: order.append("change") or {"result": 1})
    assert order == ["connect", "draw", "change"] and out == {"result": 1, "auto_version": AUTO}


def test_an_app_that_lets_nobody_in_is_not_changed(draw, monkeypatch):
    def busy():
        raise BridgeError("The user is in the middle of a command")

    monkeypatch.setattr(draw, "before_change", busy)
    with pytest.raises(BridgeError, match="middle of a command"):
        registration.change(draw, lambda: pytest.fail("must not run"))
    assert draw.calls == []


@pytest.mark.parametrize("auto,result", [(None, {"n": 1}), (AUTO, "text"), (AUTO, None)])
def test_the_result_stays_as_it_is(draw, monkeypatch, auto, result):
    monkeypatch.setattr(sync, "version_before_change", lambda app: auto)
    assert registration.change(draw, lambda: result) == result


@pytest.mark.parametrize("problem", [RuntimeError("disk full"), BridgeError("project locked")])
def test_a_version_that_cant_be_kept_never_stops_the_change(draw, tmp_path, monkeypatch, problem):
    plan = tmp_path / "plan.dwg"
    plan.write_bytes(b"x")
    draw.add(plan)
    asked = []

    def fail(*args):
        asked.append(args)
        raise problem

    monkeypatch.setattr(project, "find_project", fail)
    assert registration.change(draw, lambda: {"n": 1}) == {"n": 1} and asked
    draw.fail["active_document"] = problem
    assert registration.change(draw, lambda: {"n": 1}) == {"n": 1}


# ------------------------------------------------------------------ the real tools of all apps
@pytest.fixture
def apps(monkeypatch):
    """The real apps, with only the call into the program replaced. -> every step, in order"""
    steps = []

    def patch(name, method, answer):
        monkeypatch.setattr(registry.get(name), method, lambda *a, **k: steps.append(("app", name)) or answer)

    answer = {"result": 1, "changes": {}, "layers": []}
    for connector in registry.CONNECTORS:
        monkeypatch.setattr(connector, "before_change", lambda: None)
    for method in ("run_lisp", "run_commands", "info"):
        patch("autocad", method, answer)
    for name in ("rhino", "revit"):
        patch(name, "call", answer)
    for name in ("illustrator", "indesign", "photoshop"):
        patch(name, "run_script", 1)
        patch(name, "info", {})
    monkeypatch.setattr(sync, "version_before_change", lambda app: steps.append(("version", app)) or AUTO)
    return steps


SET_MARK = [{"id": 1, "parameter": "Mark", "value": "A"}]


@pytest.mark.parametrize("app,name,args", [
    ("autocad", "autocad_run_lisp", {"code": '(command "_.LINE" "0,0" "10,0" "")'}),
    ("autocad", "autocad_run_commands", {"commands": ["_.-LAYER _M A-WALL  "]}),
    ("rhino", "rhino_run_python", {"code": "result = rs.AddLine((0,0,0),(1,0,0))"}),
    ("rhino", "rhino_run_command", {"command": "_-Layer _New Walls _Enter"}),
    ("revit", "revit_set_parameters", {"changes": SET_MARK, "dry_run": False}),
    ("revit", "revit_run_python", {"code": "result = 1", "transaction_name": "rename rooms"}),
    ("illustrator", "adobe_run_script", {"app": "illustrator", "code": "return 1;"}),
    ("indesign", "adobe_run_script", {"app": "indesign", "code": "return 1;"}),
    ("photoshop", "adobe_run_script", {"app": "photoshop", "code": "return 1;"}),
])
def test_every_changing_tool_keeps_a_version_first(apps, monkeypatch, app, name, args):
    assert call(name, **args)["auto_version"] == AUTO
    assert apps == [("version", app), ("app", app)]
    apps.clear()
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError, match="Look only"):
        call(name, **args)
    assert apps == []


@pytest.mark.parametrize("name,args", [
    ("rhino_info", {}), ("revit_info", {}), ("autocad_info", {}), ("rhino_layers", {}),
    ("adobe_info", {"app": "illustrator"}), ("revit_query", {"category": "Doors"}),
    ("revit_set_parameters", {"changes": SET_MARK}), ("revit_run_python", {"code": "result = doc.Title"}),
])
def test_looking_and_previews_keep_no_version(apps, name, args):
    out = call(name, **args)
    assert [step for step, _ in apps] == ["app"] and "auto_version" not in out


@pytest.mark.parametrize("name,args", [
    ("autocad_run_commands", {"commands": ["_.ERASE _ALL  "]}),
    ("autocad_run_lisp", {"code": "(entdel e)"}),
    ("rhino_run_python", {"code": "rs.DeleteObjects(rs.AllObjects())"}),
    ("rhino_run_command", {"command": "_SelAll _Delete"}),
    ("revit_run_python", {"code": "doc.Delete(el.Id)", "transaction_name": "x"}),
    ("adobe_run_script", {"app": "illustrator", "code": "doc.layers[0].remove();"}),
])
def test_deleting_needs_a_yes_before_anything_happens(apps, name, args):
    with pytest.raises(BridgeError, match="allow_delete"):
        call(name, **args)
    assert apps == []
    call(name, **args, allow_delete=True)
    assert [step for step, _ in apps] == ["version", "app"]
