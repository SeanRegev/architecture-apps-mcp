"""The ArchApps/glow folder, which the server and the helper use to talk to each other."""
from __future__ import annotations

import time
from pathlib import Path

from ..core import settings

FOLDER = "glow"


def folder() -> Path:
    """The folder, created when it isn't there."""
    return settings.home(FOLDER)


def folder_path() -> Path:
    """The folder without creating it, for when we only look."""
    return settings.HOME / FOLDER


def age(path: Path, now: float) -> float:
    """Seconds since the file was written; endless when there is no such file."""
    try:
        return now - path.stat().st_mtime
    except OSError:
        return float("inf")


def log(home: Path, message: str) -> None:
    """Note a problem in the helper's own log. A full disk must not stop the helper."""
    try:
        with open(home / "logs" / "glow.log", "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + message + "\n")
    except OSError:
        pass
