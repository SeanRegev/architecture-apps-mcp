"""How to recognise each app's window: the one table the connectors and the blue frame (glow/) share.

Only data, and no imports of the package, so the frame's small helper process starts fast. A new app gets
one entry here; its connector takes label and Program fields from it."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AppWindow:
    """One app's name and window. No names for a computer: the app doesn't exist there."""

    label: str
    exe: str = ""                       # Windows program file, e.g. "Rhino.exe"
    mac: tuple[str, ...] = ()           # lower-case starts of the app's name in the window list
    mac_skip: tuple[str, ...] = ()      # words in the name that mean "not this window"
    # On a Mac this app itself writes what it is doing in this ArchApps folder, and reads stop.txt
    # there, instead of using the markers in ArchApps/glow.
    mac_live_folder: str | None = None


AUTOCAD = AppWindow("AutoCAD", "acad.exe", ("autocad",), ("plot style",), mac_live_folder="autocad")
RHINO = AppWindow("Rhino", "Rhino.exe", ("rhinoceros", "rhino "))
REVIT = AppWindow("Revit", "Revit.exe")
ILLUSTRATOR = AppWindow("Illustrator", "Illustrator.exe", ("adobe illustrator",))
INDESIGN = AppWindow("InDesign", "InDesign.exe", ("adobe indesign",))
PHOTOSHOP = AppWindow("Photoshop", "Photoshop.exe", ("adobe photoshop",))

# name (the connector's) -> window facts, in the order the apps are listed
APP_WINDOWS: dict[str, AppWindow] = {
    "autocad": AUTOCAD,
    "rhino": RHINO,
    "revit": REVIT,
    "illustrator": ILLUSTRATOR,
    "indesign": INDESIGN,
    "photoshop": PHOTOSHOP,
}
