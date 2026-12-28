"""The apps that can get a frame, and how to find each one's main window."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ..core import system

Platform = Literal["mac", "win"]


@dataclass(frozen=True)
class AppWindow:
    """How to recognise an app's window. No names for a computer: the app doesn't exist there."""

    label: str
    mac: tuple[str, ...] = ()           # lower-case starts of the app's name in the window list
    win: tuple[str, ...] = ()           # program files, lower case
    mac_skip: tuple[str, ...] = ()      # words in the name that mean "not this window"
    # On a Mac this app itself writes what it is doing in this ArchApps folder, and reads stop.txt
    # there, instead of using the markers in ArchApps/glow.
    mac_live_folder: str | None = None

    def exists_on(self, plat: Platform) -> bool:
        return bool(self.mac if plat == "mac" else self.win)

    def live_folder(self, plat: Platform) -> str | None:
        """The folder the app reports in by itself, or None when it uses the markers in glow/."""
        return self.mac_live_folder if plat == "mac" else None


APPS: dict[str, AppWindow] = {
    "autocad": AppWindow("AutoCAD", mac=("autocad",), win=("acad.exe",), mac_skip=("plot style",),
                         mac_live_folder="autocad"),
    "rhino": AppWindow("Rhino", mac=("rhinoceros", "rhino "), win=("rhino.exe",)),
    "revit": AppWindow("Revit", win=("revit.exe",)),
    "illustrator": AppWindow("Illustrator", mac=("adobe illustrator",), win=("illustrator.exe",)),
    "indesign": AppWindow("InDesign", mac=("adobe indesign",), win=("indesign.exe",)),
    "photoshop": AppWindow("Photoshop", mac=("adobe photoshop",), win=("photoshop.exe",)),
}


def platform() -> Platform | None:
    """The computer the frame is drawn on; None where there is no frame (e.g. Linux)."""
    if system.is_mac():
        return "mac"
    if system.is_windows():
        return "win"
    return None


def apps_for(plat: Platform) -> list[str]:
    return [name for name, window in APPS.items() if window.exists_on(plat)]


def app_for_exe(exe_path: str) -> str | None:
    """Windows: the app a program file belongs to."""
    program = exe_path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return next((name for name, window in APPS.items() if program in window.win), None)


def button_title(app: str) -> str:
    return f"Claude is working in {APPS[app].label}  ·  Stop"


def stopped_title(app: str) -> str:
    """What the button says right after the user pressed it."""
    return f"Giving {APPS[app].label} back…"
