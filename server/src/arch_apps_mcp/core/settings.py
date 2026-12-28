"""The ArchApps folder and the switches the user can set."""
from __future__ import annotations

import os
from pathlib import Path

HOME = Path(os.environ.get("ARCH_APPS_HOME", Path.home() / "ArchApps"))


def home(sub: str = "") -> Path:
    p = HOME / sub if sub else HOME
    p.mkdir(parents=True, exist_ok=True)
    return p


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


def read_only() -> bool:
    return _flag("ARCH_APPS_READ_ONLY")


def ask_before_opening() -> bool:
    return _flag("ARCH_APPS_ASK_BEFORE_OPENING")
