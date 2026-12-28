"""The shared helpers in core/."""
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server" / "src"))

from arch_apps_mcp.core import activity, programs, settings, system, timing  # noqa: E402

ACAD = "/Applications/Autodesk/AutoCAD 2026/AutoCAD 2026.app"


def test_time_limit_gives_the_value_the_error_or_gives_up():
    assert timing.run_with_limit(lambda: 7, 5) == 7
    with pytest.raises(ValueError, match="no"):
        timing.run_with_limit(lambda: (_ for _ in ()).throw(ValueError("no")), 5)
    with pytest.raises(timing.TimeLimit, match="0.05 seconds"):
        timing.run_with_limit(lambda: time.sleep(1), 0.05)


def test_wait_until_ignores_errors_while_the_app_starts():
    answers = iter([OSError(), False, True])

    def check():
        a = next(answers)
        if isinstance(a, Exception):
            raise a
        return a

    assert timing.wait_until(check, 5, 0.001)
    assert not timing.wait_until(lambda: False, 0.01, 0.001)


@pytest.mark.parametrize("line, running", [
    (f"{ACAD}/Contents/MacOS/AutoCAD", True),
    (f"{ACAD}/Contents/MacOS/Helpers/AcEventSync", False),
    (f"/usr/bin/tail {ACAD}/Contents/MacOS/AutoCAD", False),
    ("/Applications/Rhino 8.app/Contents/MacOS/Rhinoceros", False),
])
def test_only_the_main_program_counts_as_running_on_a_mac(monkeypatch, line, running):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, line + "\n", ""))
    assert programs.mac_app_is_running(ACAD) is running


def test_installed_copies_newest_first_without_other_programs(monkeypatch):
    program = programs.Program(mac=("/Applications/Rhino *.app",))
    monkeypatch.setattr(system, "name", lambda: "mac")
    monkeypatch.setattr(programs.glob, "glob", lambda p: [
        "/Applications/Rhino 7.app", "/Applications/Rhino 8.app", "/Applications/Rhino 8 Uninstaller.app"])
    assert programs.find_installed(program) == ["/Applications/Rhino 8.app", "/Applications/Rhino 7.app"]
    assert programs.find_installed(program, "7") == ["/Applications/Rhino 7.app"]


def test_hidden_errors_are_written_to_the_activity_log(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path)
    try:
        raise KeyError("layers")
    except KeyError as e:
        activity.error("rhino", "automatic version", e)
    text = (tmp_path / "logs" / "activity.log").read_text(encoding="utf-8")
    assert "automatic version FAILED" in text and "KeyError: 'layers'" in text
