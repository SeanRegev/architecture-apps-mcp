"""The apps that can get a frame, and how to find each one's main window."""
from __future__ import annotations

from typing import Literal

from ..app_windows import APP_WINDOWS as APPS
from ..core import system

Platform = Literal["mac", "win"]


def platform() -> Platform | None:
    """The computer the frame is drawn on; None where there is no frame (e.g. Linux)."""
    if system.is_mac():
        return "mac"
    if system.is_windows():
        return "win"
    return None


def apps_for(plat: Platform) -> list[str]:
    return [name for name, window in APPS.items() if (window.mac if plat == "mac" else window.exe)]


def live_folder(app: str, plat: Platform) -> str | None:
    """The folder the app reports in by itself, or None when it uses the markers in glow/."""
    return APPS[app].mac_live_folder if plat == "mac" else None


def app_for_exe(exe_path: str) -> str | None:
    """Windows: the app a program file belongs to."""
    program = exe_path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return next((name for name, window in APPS.items() if program == window.exe.lower()), None)


def button_title(app: str) -> str:
    return f"Claude is working in {APPS[app].label}  ·  Stop"


def stopped_title(app: str) -> str:
    """What the button says right after the user pressed it."""
    return f"Giving {APPS[app].label} back…"
