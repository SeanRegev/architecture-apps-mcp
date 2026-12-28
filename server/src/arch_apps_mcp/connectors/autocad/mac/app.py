"""The AutoCAD program on a Mac: which copy is open, and a picture of its window."""
from __future__ import annotations

import plistlib
import re
import subprocess
import time
from pathlib import Path

from ..program import PROGRAM, installed

ANY_AUTOCAD = r"AutoCAD [0-9]{4}\.app/Contents/MacOS"  # for pgrep -f


# ------------------------------------------------------------------ which copy is open (only looking)
def look() -> tuple[str | None, bool]:
    """(the AutoCAD that is open now, or None; whether macOS could tell)."""
    sure = True
    for app in installed():
        code = _pgrep(_process_pattern(app))
        if code == 0:
            return app, True
        sure = sure and code == 1  # 1: no such program; anything else: pgrep itself failed
    # Claude can't connect by itself to an AutoCAD outside the usual folder, but the user must hear
    # that work in it wasn't saved.
    return None, sure and _pgrep(ANY_AUTOCAD) == 1


def running_copy() -> str | None:
    """The AutoCAD that is open now. With several versions installed, never start another one."""
    return look()[0]


def copy_to_use() -> str | None:
    """The copy that is open, or else the newest."""
    copies = installed()
    return running_copy() or (copies[0] if copies else None)


def is_running() -> bool:
    """True also when macOS can't tell: calling it closed would open AutoCAD."""
    if not installed():
        return False
    app, sure = look()
    return app is not None or not sure


def _pgrep(pattern: str) -> int:
    """pgrep's exit code; -1 when it couldn't run."""
    try:
        return subprocess.run(["pgrep", "-f", pattern], capture_output=True, timeout=10).returncode
    except (OSError, subprocess.SubprocessError):
        return -1


def _process_pattern(app: str) -> str:
    """For pgrep -f (POSIX extended, so a space stays a space): the app's main program at the start of the
    command line, alone or with a file or an option after it. Not its helpers, and not another program
    that merely has this path among its arguments."""
    contents = app.rstrip("/") + "/Contents/"
    program = _main_program(contents + "Info.plist")
    path = re.sub(r"([][\\.^$*+?(){}|])", r"\\\1", contents + "MacOS/" + program)
    return f"^{path}( [-/]|$)" if program else f"^{path}"


def _main_program(info: str) -> str:
    """The app's own program file; "" when unreadable: then any program in the app's folder counts."""
    try:
        with open(info, "rb") as f:
            return str(plistlib.load(f)["CFBundleExecutable"])
    except Exception:  # noqa: BLE001 - a damaged file fails in many ways, and "" is the answer to all
        return ""


# ------------------------------------------------------------------ opening (brings AutoCAD forward)
def open_file(file: Path) -> None:
    """Without a known copy macOS picks the program for drawings: AutoCAD, wherever it is installed."""
    app = copy_to_use()
    subprocess.run(["open", "-a", app, str(file)] if app else ["open", str(file)], check=True)


# ------------------------------------------------------------------ its window
def window_id() -> int | None:
    """The main AutoCAD window (largest, on screen), without needing extra permissions."""
    try:
        import Quartz  # pyobjc, installed on Mac only
    except ImportError:
        return None
    options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    windows = Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or []
    main = max(filter(_is_main_window, windows), key=_area, default=None)
    return int(main.get("kCGWindowNumber")) if main is not None and _area(main) > 0 else None


def _is_main_window(window: dict) -> bool:
    owner = str(window.get("kCGWindowOwnerName", "")).lower()
    return (owner.startswith(PROGRAM.mac_window_names) and not any(w in owner for w in PROGRAM.mac_window_skip)
            and int(window.get("kCGWindowLayer", 1)) == 0)


def _area(window: dict) -> float:
    bounds = window.get("kCGWindowBounds", {})
    return float(bounds.get("Width", 0)) * float(bounds.get("Height", 0))


def photograph(png: Path) -> bool:
    """Picture of the AutoCAD window only, or of the whole screen with AutoCAD in front if the window
    can't be found. False: macOS didn't allow it."""
    window = window_id()
    if window:
        cmd = ["screencapture", "-x", "-o", "-l", str(window), str(png)]
    else:
        app = copy_to_use()
        if app:
            subprocess.run(["open", "-a", app], timeout=15)
            time.sleep(0.7)
        cmd = ["screencapture", "-x", "-m", str(png)]
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    return done.returncode == 0 and png.exists()
