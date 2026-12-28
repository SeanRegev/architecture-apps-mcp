"""ArchApps/autocad, the folder Claude and AutoCAD for Mac use to talk to each other."""
from __future__ import annotations

from pathlib import Path

from ....core import settings

FOLDER = "autocad"
HELPER = "Claude is connecting.dwg"  # the same name is in archapps_live.lsp
KNOCK_WORKED = "knock-ok.txt"


def create() -> Path:
    """The folder, created when it isn't there."""
    return settings.home(FOLDER)


def path(name: str = "") -> Path:
    """The folder, or a file in it, without creating anything: for when we only look."""
    return settings.HOME / FOLDER / name


def read(name: str) -> str:
    """The text of a file; "" when it isn't there."""
    try:
        return path(name).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def knock_works() -> bool:
    """True once connecting by itself has worked on this computer (and hasn't failed since)."""
    return path(KNOCK_WORKED).exists()
