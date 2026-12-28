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


def test_a_version_is_read_from_the_apps_own_folders_on_windows(tmp_path, monkeypatch):
    root = tmp_path / "x7c8z2024" / "PF"   # digits above the app folders must not count as a version
    for year in (2024, 2026):
        exe = root / "Autodesk" / f"Revit {year}" / "Revit.exe"
        exe.parent.mkdir(parents=True)
        exe.write_text("")
    program = programs.Program(windows=(str(root / "Autodesk" / "Revit *" / "Revit.exe"),))
    monkeypatch.setattr(system, "name", lambda: "win")
    assert [Path(f).parent.name for f in programs.find_installed(program)] == ["Revit 2026", "Revit 2024"]
    assert [Path(f).parent.name for f in programs.find_installed(program, "2024")] == ["Revit 2024"]


def test_side_programs_in_the_apps_folder_are_never_picked(tmp_path, monkeypatch):
    """AutoCAD's folder also holds Plot Style Editor and others: never open those instead."""
    folder = tmp_path / "AutoCAD 2026"
    for name in ("AutoCAD 2026", "AutoCAD Plot Style Editor", "Reset AutoCAD 2026", "Uninstall AutoCAD 2026"):
        (folder / f"{name}.app").mkdir(parents=True)
    monkeypatch.setattr(system, "name", lambda: "mac")
    program = programs.Program(mac=(str(folder / "*.app"),))
    assert [Path(f).name for f in programs.find_installed(program)] == ["AutoCAD 2026.app"]


def test_starting_on_windows_detaches_and_passes_the_file(monkeypatch):
    started = []
    monkeypatch.setattr(system, "name", lambda: "win")
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: started.append((args, kw["creationflags"])))
    programs.start("Rhino.exe", "house.3dm")
    assert started == [(["Rhino.exe", "house.3dm"], 0x208)]


def test_a_program_list_that_cant_be_read_means_not_running(monkeypatch):
    def broken(*a, **k):
        raise OSError("no tasklist")

    monkeypatch.setattr(subprocess, "run", broken)
    assert programs.exe_is_running("Rhino.exe") is False
