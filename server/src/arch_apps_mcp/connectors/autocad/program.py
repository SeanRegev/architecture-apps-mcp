"""Where AutoCAD is installed and how to recognise it."""
from __future__ import annotations

from ...app_windows import AUTOCAD
from ...core import programs

PROGRAM = programs.Program(
    windows=(r"{pf}\Autodesk\AutoCAD *\acad.exe",),
    mac=("/Applications/Autodesk/AutoCAD */AutoCAD [0-9][0-9][0-9][0-9].app",),
    start_seconds=120,
    windows_exe=AUTOCAD.exe,
    mac_window_names=AUTOCAD.mac,
    mac_window_skip=AUTOCAD.mac_skip,
)


def installed() -> list[str]:
    """Installed copies, newest first."""
    return programs.find_installed(PROGRAM)
