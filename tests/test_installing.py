"""connectors/installing.py: every app's part is installed, and one that fails stops nothing."""
import threading

import pytest
from fakes.connector import FakeConnector

from arch_apps_mcp.connectors import addons, installing, registry
from arch_apps_mcp.connectors.autocad import setup
from arch_apps_mcp.core import system


@pytest.fixture
def apps(monkeypatch):
    connectors = [FakeConnector("one"), FakeConnector("two")]
    monkeypatch.setattr(registry, "CONNECTORS", tuple(connectors))
    monkeypatch.setattr(installing, "_last", {})
    for c in connectors:
        monkeypatch.setattr(c, "install_addon", lambda c=c: [{"app": c.name, "status": "ready"}], raising=False)
    return connectors


def test_all_apps_are_installed_and_remembered(apps):
    ready = [{"app": "one", "status": "ready"}, {"app": "two", "status": "ready"}]
    assert installing.last_results() == []
    assert installing.install_all() == ready == installing.last_results()
    assert installing.install_all() == ready  # not listed twice


def test_one_that_fails_does_not_stop_the_others(apps, monkeypatch):
    def broken():
        raise OSError("disk full")
    monkeypatch.setattr(apps[0], "install_addon", broken)
    assert installing.install_all() == [{"app": "one", "status": "setup failed: disk full"},
                                        {"app": "two", "status": "ready"}]


def test_only_what_was_missing_is_tried_again(apps, monkeypatch):
    tried = []
    answers = iter(["The folder wasn't found.", "ready"])
    monkeypatch.setattr(apps[0], "install_addon", lambda: [{"app": "one", "status": next(answers)}])
    monkeypatch.setattr(apps[1], "install_addon", lambda: tried.append(1) or [{"app": "two", "status": "ready"}])
    installing.install_all()
    installing.install_missing()
    installing.install_missing()
    assert [r["status"] for r in installing.last_results()] == ["ready", "ready"] and tried == [1]


@pytest.mark.parametrize("off", ["1", "true", ""])
def test_it_runs_in_the_background_unless_switched_off(monkeypatch, off):
    ran = threading.Event()
    monkeypatch.setattr(installing, "install_all", ran.set)
    monkeypatch.setenv("ARCH_APPS_NO_AUTO_INSTALL", off)
    installing.install_in_background()
    assert ran.wait(0.3 if off else 5) is (not off)


def test_autocad_without_its_shipped_part_installs_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(system, "name", lambda: "mac")
    monkeypatch.setattr(addons, "ADDONS", tmp_path / "empty")
    assert setup.install() == []


def test_nothing_missing_means_no_waiting_for_a_running_installation(apps):
    done = threading.Event()
    with installing._lock:  # another thread is installing
        threading.Thread(target=lambda: (installing.install_missing(), done.set()), daemon=True).start()
        assert done.wait(5)
