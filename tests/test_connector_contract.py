"""Rules every connector keeps. A new app in registry.CONNECTORS is checked here by itself."""
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp.connectors import registry  # noqa: E402
from arch_apps_mcp.connectors.base import AppConnector, Document, Health, Reloaded, ToReload  # noqa: E402
from arch_apps_mcp.core import programs, settings, system  # noqa: E402
from arch_apps_mcp.core.errors import BridgeError  # noqa: E402
from glow_util import replace_ensure_running  # noqa: E402
from sample_connector import SampleConnector  # noqa: E402

GUIDES = ROOT / "server" / "src" / "arch_apps_mcp" / "guides"
ALL = [*registry.CONNECTORS, SampleConnector()]


@pytest.fixture(params=ALL, ids=lambda c: c.name)
def app(request, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_READ_ONLY", raising=False)
    return request.param


@pytest.fixture(params=["win", "mac"])
def computer(request, monkeypatch):
    monkeypatch.setattr(system, "name", lambda: request.param)
    return request.param


# ------------------------------------------------------------------ who it is
def test_it_says_who_it_is(app):
    assert re.fullmatch(r"[a-z][a-z0-9]*", app.name)
    assert app.label.strip() and (GUIDES / f"{app.guide}.md").is_file()
    assert app.program.windows or app.program.mac
    assert 0 < app.program.start_seconds <= 600


def test_its_program_can_be_recognised(app):
    if app.program.windows:
        assert app.program.windows_exe.lower().endswith(".exe")
        assert all("{pf}" in p for p in app.program.windows)
    if app.program.mac:
        assert all(p.startswith("/Applications/") for p in app.program.mac)
        assert app.program.mac_window_names and all(n == n.lower() for n in app.program.mac_window_names)


def test_names_are_unique():
    assert len(set(registry.names())) == len(registry.CONNECTORS)


def test_destructive_patterns_are_valid(app):
    for pattern in app.destructive:
        re.compile(pattern)


# ------------------------------------------------------------------ looking never disturbs the user
def test_looking_never_opens_the_app_or_shows_the_frame(app, computer, monkeypatch):
    """The pilot's bug: AutoCAD came forward while she worked in Rhino."""
    ran, frames = [], []

    def run(cmd, *a, **k):
        ran.append([str(x) for x in cmd])
        return subprocess.CompletedProcess(cmd, 1, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", run)
    replace_ensure_running(monkeypatch, lambda: frames.append(app.name))
    assert isinstance(app.status()["connected"], bool)
    assert isinstance(app.health(), Health)
    try:
        app.reachable()
    except BridgeError as e:
        assert str(e).strip()
    assert not [c for c in ran if Path(c[0]).name in ("open", *[Path(p).name for p in app.program.windows])]
    assert not frames


def test_status_explains_itself_when_not_connected(app):
    state = app.status()
    assert state["connected"] or state.get("note") or not app.is_running()


# ------------------------------------------------------------------ safety
def test_look_only_mode_refuses_every_script(app, monkeypatch):
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError):
        app.check_script("x = 1", True)


def test_deleting_needs_a_yes(app):
    with pytest.raises(BridgeError):
        app.check_script("os.remove('plan.dwg')", False)
    app.check_script("os.remove('plan.dwg')", True)


# ------------------------------------------------------------------ starting
def test_start_says_when_it_is_not_installed(app, computer, monkeypatch):
    monkeypatch.setattr(programs, "find_installed", lambda program, version="": [])
    with pytest.raises(BridgeError) as e:
        app.start()
    assert app.label in str(e.value)
    assert ("only exists on Windows" in str(e.value)) == (computer == "mac" and not app.program.mac)


def test_start_opens_the_newest_copy_or_the_wanted_version(app, computer, monkeypatch):
    if not app.exists_here:
        return
    started = []
    monkeypatch.setattr(programs, "find_installed",
                        lambda program, version="": [f"App {version}"] if version else ["App new", "App old"])
    monkeypatch.setattr(app, "running_copy", lambda: None)
    monkeypatch.setattr(programs, "start", lambda target, file="": started.append((target, file)))
    assert app.start("plan.dwg") == "App new" and app.start(version="7") == "App 7"
    assert started == [("App new", "plan.dwg"), ("App 7", "")]


# ------------------------------------------------------------------ the contract itself
def test_an_incomplete_connector_is_refused():
    class Half(AppConnector):
        name = "half"

    with pytest.raises(TypeError, match="abstract"):
        Half()


def test_the_sample_app_works_through_the_contract():
    s = SampleConnector()
    s.open_file("a.sk")
    assert s.documents() == [Document("a.sk", False, True)] and s.active_document() == "a.sk"
    s.open["a.sk"] = True
    assert s.reload([ToReload("a.sk", True)]) == [Reloaded("a.sk", "failed", "unsaved")]
    assert s.save(["a.sk"])[0].ok and s.reload([ToReload("a.sk", False)])[0].status == "closed"


def test_an_unknown_app_is_named_in_the_error():
    with pytest.raises(BridgeError, match="app must be one of"):
        registry.get("paint")
