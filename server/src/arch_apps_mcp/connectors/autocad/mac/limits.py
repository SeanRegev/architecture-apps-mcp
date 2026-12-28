"""How long live mode lasts without work, so AutoCAD always goes back to the user.

With ARCH_APPS_HOST=app (Parti runs the bridge) everything is shorter. The user's own settings,
ARCH_APPS_KEEPALIVE_MAX and ARCH_APPS_AUTOCAD_IDLE_SECONDS, go first."""
from __future__ import annotations

import contextlib
import os

from . import folder

EXTENSION_DEFAULT = "600"  # the Claude extension always sends this, so it isn't the user's own choice


def _setting(name: str) -> str:
    return os.environ.get(name, "").strip()


def _app_host() -> bool:
    return _setting("ARCH_APPS_HOST").lower() == "app"


def keepalive_max() -> float:
    """Seconds the health checks go on after Claude's last real step."""
    try:
        return max(60.0, min(float(_setting("ARCH_APPS_KEEPALIVE_MAX")), 7200.0))
    except ValueError:
        if folder.knock_works():
            return 120.0
        return 900.0 if _app_host() else 7200.0


def idle_seconds() -> int:
    """Seconds live mode waits for work before it ends itself."""
    wanted = _setting("ARCH_APPS_AUTOCAD_IDLE_SECONDS")
    if folder.knock_works() and wanted in ("", EXTENSION_DEFAULT):
        return 60  # Claude can come back by itself, so AutoCAD goes back to the user soon
    try:
        seconds = int(float(wanted))
    except ValueError:
        seconds = 120 if _app_host() else 600
    return max(5, min(seconds, 3600))


def write_for_autocad() -> None:
    """Tell the AutoCAD side. Without the file it uses its own default, so a full disk is no problem."""
    with contextlib.suppress(OSError):
        (folder.create() / "idle.txt").write_text(f"{idle_seconds()}\n", encoding="utf-8")
