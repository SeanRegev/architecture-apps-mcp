"""Finding, starting and spotting the programs themselves on Windows and Mac."""
from __future__ import annotations

import glob
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import system

# Programs that live in an app's folder but aren't the app.
_NOT_THE_APP = ("plot style", "uninstall", "helper", "utility", "utilities", "license", "migrat",
                "reset", "reference manager", "batch", "updater", "crash", "report", "viewer")


@dataclass(frozen=True)
class Program:
    """Where an app is installed, how long it takes to start, and how to recognise its window.

    Install patterns: "*" is the version (year or number); {pf} is the Program Files folder.
    An empty pattern list means the app doesn't exist on that computer."""

    windows: tuple[str, ...] = ()
    mac: tuple[str, ...] = ()
    start_seconds: int = 90
    windows_exe: str = ""                       # e.g. "Rhino.exe"
    mac_window_names: tuple[str, ...] = ()      # lower-case starts of the name in the window list
    mac_window_skip: tuple[str, ...] = ()       # ... and words that mean "not this window"


def _own_folders(path: str) -> str:
    """The app's own folders (e.g. "Rhino 7/System/Rhino.exe"): only there does a number mean the
    version. Higher folders can hold any digits (a user name, a temporary folder)."""
    return "/".join(Path(path.replace("\\", "/")).parts[-3:])


def _version_key(path: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", _own_folders(path))) or (0,)


def _is_the_app(path: str) -> bool:
    name = Path(path).name.lower()
    return not any(word in name for word in _NOT_THE_APP)


def _named_like_its_folder(path: str) -> bool:
    """"AutoCAD 2026/AutoCAD 2026.app" comes before other programs in that folder."""
    p = Path(path)
    return p.stem.lower() == p.parent.name.lower()


def find_installed(program: Program, version: str = "") -> list[str]:
    """Installed copies, newest first. version narrows it (e.g. "2025", "8")."""
    if system.is_windows():
        roots = {os.environ.get("ProgramFiles", r"C:\Program Files"), r"C:\Program Files"}
        patterns = [p.format(pf=root) for root in roots for p in program.windows]
    elif system.is_mac():
        patterns = list(program.mac)
    else:
        return []
    found = [f for f in {f for p in patterns for f in glob.glob(p)} if _is_the_app(f)]
    found.sort(key=lambda f: (_version_key(f), _named_like_its_folder(f)), reverse=True)
    if version:
        wanted = re.compile(rf"(?<!\d){re.escape(version)}(?!\d)")
        found = [f for f in found if wanted.search(_own_folders(f))]
    return found


def start(target: str, file: str = "") -> None:
    """Start a program, or bring it to the front, optionally with a file."""
    args = [str(Path(file).expanduser())] if file else []
    if system.is_windows():
        flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        subprocess.Popen([target, *args], creationflags=flags, close_fds=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.run(["open", "-a", target, *args], check=True, timeout=30)


def exe_is_running(exe: str) -> bool:
    """Windows: is a program with this file name running?"""
    try:
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {exe}", "/NH"],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return exe.lower() in out.lower()


def mac_app_is_running(app: str) -> bool:
    """Mac: is this app's main program running? Its helpers, and other programs that only mention it
    in their arguments, don't count."""
    folder = app.rstrip("/") + "/Contents/MacOS/"
    try:
        out = subprocess.run(["ps", "-axo", "comm="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return any(line.startswith(folder) and "/" not in line[len(folder):] for line in out.splitlines())


def is_running(program: Program) -> bool:
    """Is any installed copy of this program open?"""
    if system.is_windows():
        return bool(program.windows_exe) and exe_is_running(program.windows_exe)
    if system.is_mac():
        return any(mac_app_is_running(app) for app in find_installed(program))
    return False
