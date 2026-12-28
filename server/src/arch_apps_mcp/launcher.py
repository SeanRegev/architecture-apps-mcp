"""Finds and opens the apps on Windows and Mac, then waits until they are connected."""
from __future__ import annotations

import glob
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from .core.errors import BridgeError

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

APPS = ("autocad", "rhino", "revit", "illustrator", "indesign", "photoshop")
LABELS = {"autocad": "AutoCAD", "rhino": "Rhino", "revit": "Revit",
          "illustrator": "Illustrator", "indesign": "InDesign", "photoshop": "Photoshop"}

# Where each app is usually installed. "*" is the version (year or number).
WIN_PATTERNS = {
    "autocad": [r"{pf}\Autodesk\AutoCAD *\acad.exe"],
    "rhino": [r"{pf}\Rhino *\System\Rhino.exe"],
    "revit": [r"{pf}\Autodesk\Revit *\Revit.exe"],
    "illustrator": [r"{pf}\Adobe\Adobe Illustrator *\Support Files\Contents\Windows\Illustrator.exe"],
    "indesign": [r"{pf}\Adobe\Adobe InDesign *\InDesign.exe"],
    "photoshop": [r"{pf}\Adobe\Adobe Photoshop *\Photoshop.exe"],
}
MAC_PATTERNS = {
    "autocad": ["/Applications/Autodesk/AutoCAD */AutoCAD [0-9][0-9][0-9][0-9].app"],
    "rhino": ["/Applications/Rhino *.app", "/Applications/Rhinoceros.app"],
    "revit": [],
    "illustrator": ["/Applications/Adobe Illustrator */Adobe Illustrator*.app"],
    "indesign": ["/Applications/Adobe InDesign */Adobe InDesign*.app"],
    "photoshop": ["/Applications/Adobe Photoshop */Adobe Photoshop*.app"],
}

# How long each app usually takes before it can be connected.
WAIT = {"revit": 240, "autocad": 120, "rhino": 90, "illustrator": 90, "indesign": 90, "photoshop": 90}


def _app_part(path: str) -> str:
    """The app's own folders (e.g. "Rhino 7/System/Rhino.exe"): only there does a number mean
    the version. Higher folders can hold any digits (a user name, a temporary folder)."""
    return "/".join(Path(path.replace("\\", "/")).parts[-3:])


def _version_key(path: str) -> tuple:
    nums = [int(n) for n in re.findall(r"\d+", _app_part(path))]
    return tuple(nums) if nums else (0,)


# Other programs that live in the same folders as the apps (they must never be opened instead).
NOT_THE_APP = ("plot style", "uninstall", "helper", "utility", "utilities", "license", "migrat",
               "reset", "reference manager", "batch", "updater", "crash", "report", "viewer")


def _is_main_app(path: str) -> bool:
    name = Path(path).name.lower()
    return not any(w in name for w in NOT_THE_APP)


def _prefer_folder_match(path: str) -> int:
    """'AutoCAD 2026/AutoCAD 2026.app' (app named like its folder) comes first."""
    p = Path(path)
    return 1 if p.stem.lower() == p.parent.name.lower() else 0


def find(app: str, version: str = "") -> list[str]:
    """Installed copies of an app, newest first. version narrows it (e.g. "2025", "8")."""
    if IS_WIN:
        roots = {os.environ.get("ProgramFiles", r"C:\Program Files"), r"C:\Program Files"}
        pats = [p.format(pf=r) for r in roots for p in WIN_PATTERNS[app]]
    elif IS_MAC:
        pats = MAC_PATTERNS[app]
    else:
        return []
    found = [m for m in {m for p in pats for m in glob.glob(p)} if _is_main_app(m)]
    found.sort(key=lambda m: (_version_key(m), _prefer_folder_match(m)), reverse=True)
    if version:
        found = [f for f in found if re.search(rf"(?<!\d){re.escape(version)}(?!\d)", _app_part(f))]
    return found


def open_copy(app: str) -> str | None:
    """AutoCAD on a Mac: the copy that is open now, so another installed version isn't started."""
    if IS_WIN or app != "autocad":
        return None
    from . import autocad_mac
    return autocad_mac.running_app()


def launch(app: str, file: str = "", version: str = "") -> str:
    copies = find(app, version)
    if not copies:
        if IS_MAC and app == "revit":
            raise BridgeError("Revit only exists on Windows.")
        want = f" {version}" if version else ""
        raise BridgeError(f"{LABELS[app]}{want} doesn't seem to be installed on this computer.")
    target = copies[0] if version else open_copy(app) or copies[0]
    args = [str(Path(file).expanduser())] if file else []
    if IS_WIN:
        flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        subprocess.Popen([target, *args], creationflags=flags, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.run(["open", "-a", target, *args], check=True, timeout=30)
    return target


def wait_until(check, seconds: float, interval: float = 2.0) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        try:
            if check():
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False
