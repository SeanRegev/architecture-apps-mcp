"""The blue frame must never stay on when Claude isn't working: helpers left over from an older
version, and markers left over from a step that was interrupted."""
import os
import shutil
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import glow  # noqa: E402
from arch_apps_mcp.connectors.autocad.mac import live as live_mode  # noqa: E402
from arch_apps_mcp.core import settings  # noqa: E402
from arch_apps_mcp.glow import apps, helper_process, markers  # noqa: E402


@pytest.fixture
def g(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path / "Arch Apps")
    monkeypatch.setattr(apps, "platform", lambda: "mac")
    monkeypatch.setattr(helper_process, "_last_spawn", 0.0)
    monkeypatch.delenv("ARCH_APPS_GLOW", raising=False)
    seen = types.SimpleNamespace(started=[], killed=[], d=settings.home("glow"))
    monkeypatch.setattr(helper_process.subprocess, "Popen", lambda cmd, **kw: seen.started.append(cmd))
    monkeypatch.setattr(helper_process.subprocess, "run", lambda cmd, **kw: seen.killed.append(cmd))
    return seen


def test_a_helper_from_the_old_version_is_replaced_at_once(g):
    (g.d / helper_process.ALIVE_FILE).write_text(str(time.time()))             # how 0.7.5 and before wrote it
    helper_process._last_spawn = time.time()
    assert glow.ensure_running() and len(g.started) == 1 and g.killed[0][:2] == ["pkill", "-f"]


def test_only_our_own_old_helper_is_ended(g):
    (g.d / helper_process.ALIVE_FILE).write_text(str(time.time()))
    assert glow.retire_other()
    import re
    pattern = g.killed[0][2]
    assert re.search(pattern, f"/x/python -m arch_apps_mcp.glow --home {settings.HOME}")
    for other in ("/x/python -m arch_apps_mcp.glow --home /Users/else/ArchApps",
                  f"/x/python -m arch_apps_mcp.glow --home {settings.HOME}2", "/x/python run_server.py"):
        assert not re.search(pattern, other)


def test_a_helper_from_a_later_version_is_told_to_end_itself(g):
    alive = helper_process.AliveFile(g.d)
    alive.touch(time.time())
    assert glow.retire_other() is False and not alive.replaced()     # same version: stays
    assert glow.ensure_running() and not g.started
    (g.d / helper_process.ALIVE_FILE).write_text(f"{time.time()} otherbuild")
    assert glow.ensure_running() and len(g.started) == 1 and not g.killed
    assert (g.d / helper_process.WANT_FILE).read_text() == helper_process.BUILD and not alive.replaced()
    (g.d / helper_process.WANT_FILE).write_text("newer")
    assert alive.replaced()


def test_switching_the_frame_off_ends_a_running_helper(g, monkeypatch):
    alive = helper_process.AliveFile(g.d)
    alive.touch(time.time())
    monkeypatch.setenv("ARCH_APPS_GLOW", "false")
    assert glow.retire_other() and alive.replaced()
    monkeypatch.delenv("ARCH_APPS_GLOW")
    assert glow.ensure_running() and not alive.replaced()            # and on again


def test_nothing_to_retire_and_windows(g, monkeypatch):
    assert glow.retire_other() is False and not g.killed
    monkeypatch.setattr(apps, "platform", lambda: "win")
    (g.d / helper_process.ALIVE_FILE).write_text(str(time.time()))
    assert glow.retire_other() is False and not g.killed


def test_a_failing_pkill_never_blocks_work(g, monkeypatch):
    def boom(*a, **k):
        raise subprocess.TimeoutExpired("pkill", 5)
    monkeypatch.setattr(helper_process.subprocess, "run", boom)
    (g.d / helper_process.ALIVE_FILE).write_text(str(time.time()))
    assert glow.ensure_running() is True


def test_an_unexpected_problem_is_noted_and_never_blocks_work(g, monkeypatch):
    def boom(cmd, **kw):
        raise RuntimeError("something new")
    monkeypatch.setattr(helper_process.subprocess, "Popen", boom)
    assert glow.ensure_running() is False
    assert "something new" in (settings.HOME / "logs" / "activity.log").read_text(encoding="utf-8")


def test_a_change_in_any_file_of_the_frame_is_a_new_version(tmp_path):
    package = tmp_path / "glow"
    shutil.copytree(Path(glow.__file__).parent, package, ignore=shutil.ignore_patterns("__pycache__"))
    assert helper_process._build(package) == helper_process.BUILD    # the same files: the same version
    files = sorted(package.glob("*.py"))
    assert len(files) > 5
    for file in files:
        before = helper_process._build(package)
        file.write_bytes(file.read_bytes() + b"# changed\n")
        assert helper_process._build(package) != before, file.name


def test_the_helper_starts_without_loading_the_server():
    """It must be quick and small: mcp is only needed for the message about Stop."""
    code = "import sys, arch_apps_mcp.glow.__main__; sys.exit('mcp' in sys.modules)"
    env = dict(os.environ, PYTHONPATH=str(ROOT / "server" / "src"))
    assert subprocess.run([sys.executable, "-c", code], env=env, timeout=60).returncode == 0


def test_an_interrupted_step_does_not_keep_the_frame_on(g):
    d = settings.home("autocad")
    now = time.time()
    job, live = d / "job-abc.busy", d / "live.txt"
    live.write_text("2 1")
    job.write_text("1")
    os.utime(live, (now - 30, now - 30))                             # really running: no heartbeat meanwhile
    assert markers.should_show(settings.HOME, "autocad", "mac") and live_mode.job_running()
    os.utime(job, (now - 30, now - 30))
    os.utime(live, (now, now))                                       # AutoCAD went on: the step is over
    assert not markers.should_show(settings.HOME, "autocad", "mac") and not live_mode.job_running()


def test_autocad_clears_its_own_marker_and_skips_a_dropped_step():
    live = (ROOT / "server/src/arch_apps_mcp/addons/autocad/archapps_live.lsp").read_text(encoding="utf-8")
    run = live[live.index("(defun aa-run "):live.index(";; Live mode ends by itself")]
    assert run.index('".result.txt"') < run.index('(vl-file-delete (strcat *aa-dir* "job-" id ".busy"))')
    assert '(findfile (strcat *aa-dir* "job-" id ".lsp"))' in live
