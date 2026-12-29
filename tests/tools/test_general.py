"""tools/general.py: which apps are open, opening one, setup, guides and backups, for any app."""
from pathlib import Path

import pytest
from fakes.connector import FakeConnector, install
from fakes.rhino import FakeRhino

from arch_apps_mcp.connectors import installing, registry
from arch_apps_mcp.connectors.rhino import client
from arch_apps_mcp.core import settings
from arch_apps_mcp.core.errors import BridgeError
from arch_apps_mcp.tools import general


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    for name in ("ARCH_APPS_READ_ONLY", "ARCH_APPS_ASK_BEFORE_OPENING"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(installing, "_last", {})


@pytest.fixture
def draw(monkeypatch):
    """The only app; starting it is written down and makes it run."""
    app = FakeConnector("draw", "Draw")
    install(monkeypatch, app)

    def start(file="", version=""):
        app.calls.append(("start", file, version))
        app.running = True
        return "/apps/Draw.app"

    monkeypatch.setattr(app, "start", start)
    return app


def activity() -> str:
    return (settings.HOME / "logs" / "activity.log").read_text(encoding="utf-8")


# ------------------------------------------------------------------ apps_status
def test_status_of_all_apps(monkeypatch):
    install(monkeypatch, FakeConnector("draw"), FakeConnector("model", running=False))
    out = general.apps_status()
    assert list(out) == ["draw", "model", "addons", "read_only_mode", "activity_log"]
    assert out["draw"] == {"connected": True} and out["model"] == {"connected": False}
    assert out["addons"] == [] and out["read_only_mode"] is False
    assert out["activity_log"] == str(settings.HOME / "logs" / "activity.log")


def test_status_names_the_six_apps(monkeypatch):
    for connector in registry.CONNECTORS:
        monkeypatch.setattr(connector, "status", lambda: {"connected": False})
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    out = general.apps_status()
    assert {"autocad", "rhino", "revit", "illustrator", "indesign", "photoshop"} < set(out)
    assert out["read_only_mode"] is True


def test_status_finishes_a_setup_that_was_too_early(draw, monkeypatch):
    answers = iter(["The settings folder wasn't found", "installed"])
    monkeypatch.setattr(draw, "install_addon", lambda: [{"app": "draw", "status": next(answers)}])
    installing.install_all()
    assert general.apps_status()["addons"] == [{"app": "draw", "status": "installed"}]
    assert general.apps_status()["addons"] == [{"app": "draw", "status": "installed"}]


# ------------------------------------------------------------------ open_app
def test_already_open(draw):
    assert general.open_app("draw") == {"app": "draw", "status": "already open and connected"}
    assert draw.calls == []


def test_a_file_opens_in_the_app_that_is_open(draw, tmp_path):
    file = tmp_path / "וילה.dwg"
    file.write_bytes(b"x")
    assert general.open_app("draw", file=str(file)) == {
        "app": "draw", "status": "opened the file in the app that was already open", "file": str(file)}
    assert draw.front.path == str(file) and "draw | open_app (file in open app)" in activity()


def test_starts_the_app_and_waits_until_it_is_connected(draw, tmp_path):
    draw.running = False
    file = tmp_path / "plan.dwg"
    file.write_bytes(b"x")
    assert general.open_app("draw", file=str(file), version="2025") == {
        "app": "draw", "started": "/apps/Draw.app", "file": str(file), "status": "open and connected"}
    assert draw.calls == [("start", str(file), "2025")] and "draw | open_app (started)" in activity()


def test_an_app_that_starts_slowly(draw, monkeypatch):
    draw.running = False
    waited = []
    monkeypatch.setattr(general, "wait_until", lambda check, seconds: waited.append(seconds))
    out = general.open_app("draw")
    assert out["file"] is None and out["status"].startswith("still starting; check again with apps_status")
    assert waited == [draw.program.start_seconds]


def test_an_app_with_its_own_steps_after_a_start(draw, monkeypatch):
    """AutoCAD on a Mac: the setup is finished, and nobody waits for a connection."""
    draw.running = False
    monkeypatch.setattr(draw, "after_start", lambda: {"setup": ["done"], "status": "started."})
    monkeypatch.setattr(general, "wait_until", lambda *a: pytest.fail("must not wait"))
    assert general.open_app("draw") == {"app": "draw", "started": "/apps/Draw.app", "file": None,
                                        "setup": ["done"], "status": "started."}


def test_asks_first_when_the_user_wants_that(draw, monkeypatch):
    monkeypatch.setenv("ARCH_APPS_ASK_BEFORE_OPENING", "1")
    draw.running = False
    with pytest.raises(BridgeError, match=r'"Open Draw\?"\) and call again with user_confirmed=true'):
        general.open_app("draw")
    assert draw.calls == []
    assert general.open_app("draw", user_confirmed=True)["status"] == "open and connected"


def test_a_missing_file_starts_nothing(draw, tmp_path):
    draw.running = False
    with pytest.raises(BridgeError, match="File not found"):
        general.open_app("draw", file=str(tmp_path / "nope.dwg"))
    assert draw.calls == []


def test_look_only_mode_never_imports_into_the_open_rhino_model(tmp_path, monkeypatch):
    rhino = FakeRhino()
    monkeypatch.setattr(client, "request", rhino.request)
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    site, house = tmp_path / "אתר.dwg", tmp_path / "house.3DM"
    site.write_text("x")
    house.write_text("x")
    with pytest.raises(BridgeError, match="Look only"):
        general.open_app("rhino", str(site))
    assert "open" not in rhino.ops()
    general.open_app("rhino", str(house))  # opening a model only looks
    assert "open" in rhino.ops()


# ------------------------------------------------------------------ setup, guides, backups
def test_install_addons(draw, monkeypatch):
    monkeypatch.setattr(draw, "install_addon", lambda: [{"app": "draw", "status": "ready"}])
    assert general.install_addons() == [{"app": "draw", "status": "ready"}]


@pytest.mark.parametrize("topic", ["architect", "autocad", "rhino", "revit", "adobe", "setup"])
def test_every_guide_is_there(topic):
    assert topic in general.GuideTopic.__args__ and len(general.app_guide(topic)) > 500


def test_backup(tmp_path):
    plan = tmp_path / "plan.dwg"
    plan.write_bytes(b"abc")
    backup = Path(general.backup_file(str(plan))["backup"])
    assert backup.read_bytes() == b"abc" and "_backup-" in backup.name
    with pytest.raises(BridgeError):
        general.backup_file(str(tmp_path / "missing.dwg"))
