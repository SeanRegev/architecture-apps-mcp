"""Starting the helper that draws the frames, replacing one from another version, and recognising it."""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from ..core import activity, settings
from . import apps
from .files import age, folder, folder_path

ALIVE_FILE = "glow.alive"
WANT_FILE = "glow.want"         # which version of the helper should run; another one ends itself
ALIVE_FOR = 3.0                 # a running helper wrote ALIVE_FILE less than this long ago
START_AGAIN_AFTER = 10.0        # seconds before a helper that doesn't show up is started again

_last_spawn = 0.0


def _build(package: Path) -> str:
    """The version of the frame's code: it changes when any file of this package changes."""
    code = hashlib.sha256()
    for file in sorted(package.glob("*.py"), key=lambda f: f.name):
        code.update(file.name.encode() + b"\0" + file.read_bytes() + b"\0")
    return code.hexdigest()[:12]


BUILD = _build(Path(__file__).parent)


def enabled() -> bool:
    """False when the user switched the frame off."""
    return os.environ.get("ARCH_APPS_GLOW", "").strip().lower() not in ("0", "false", "no")


class AliveFile:
    """Tells the server the helper is running (glow.alive, touched every second)."""

    def __init__(self, glow_folder: Path):
        self.path, self.last = glow_folder / ALIVE_FILE, 0.0

    def touch(self, now: float) -> None:
        if now - self.last < 1.0:
            return
        self.last = now
        try:
            self.path.write_text(f"{now} {BUILD}", encoding="utf-8")
        except OSError:
            pass  # tried again in a second

    def replaced(self) -> bool:
        """Another version was started, or the frame was switched off: this helper should end."""
        try:
            return self.path.with_name(WANT_FILE).read_text(encoding="utf-8").strip() not in ("", BUILD)
        except OSError:
            return False


def _helper_build(alive: Path) -> str:
    """The version that wrote glow.alive ("" for helpers from before versions were noted)."""
    try:
        return (alive.read_text(encoding="utf-8").split() + ["", ""])[1]
    except OSError:
        return ""


def _end_mac_helper_without_version() -> None:
    """End a helper that is too old to know WANT_FILE, by its command line."""
    pattern = "arch_apps_mcp[.]glow --home " + re.escape(str(settings.HOME)) + "$"
    subprocess.run(["pkill", "-f", pattern], capture_output=True, timeout=5)


def retire_other() -> bool:
    """End a helper that another version of this extension left running: it follows that version's
    rules (up to 0.7.5 it showed the frame whenever AutoCAD was connected). True if there was one."""
    alive = folder_path() / ALIVE_FILE
    if age(alive, time.time()) >= ALIVE_FOR:
        return False
    build = _helper_build(alive)
    if build == BUILD and enabled():
        return False
    try:
        wanted = BUILD if enabled() else "none"
        alive.with_name(WANT_FILE).write_text(wanted, encoding="utf-8")  # newer helpers end themselves
        if not build:
            if apps.platform() != "mac":
                return False  # Windows: its rules are the same, and it ends after two quiet minutes
            _end_mac_helper_without_version()
        alive.unlink(missing_ok=True)
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def _start(plat: apps.Platform) -> None:
    """Start the helper on its own, so it outlives this server and shows no console window."""
    options: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                     "stderr": subprocess.DEVNULL, "close_fds": True}
    if plat == "win":
        options["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # detached, own group, no console
    else:
        options["start_new_session"] = True
    # _end_mac_helper_without_version() and older versions look for exactly this command line.
    subprocess.Popen([sys.executable, "-m", "arch_apps_mcp.glow", "--home", str(settings.HOME)], **options)


def ensure_running() -> bool:
    """Start the helper if it isn't running. Never raises: the glow must not block any work."""
    global _last_spawn
    plat = apps.platform()
    if plat is None or not enabled():
        return False
    try:
        glow_folder = folder()
        retired = retire_other()
        now = time.time()
        if age(glow_folder / ALIVE_FILE, now) < ALIVE_FOR:
            return True
        if not retired and now - _last_spawn < START_AGAIN_AFTER:  # starting, or failed recently: don't pile up
            return False
        _last_spawn = now
        (glow_folder / WANT_FILE).write_text(BUILD, encoding="utf-8")
        _start(plat)
        return True
    except OSError:
        return False
    except Exception as e:
        activity.error("glow", "start the blue frame", e)
        return False
