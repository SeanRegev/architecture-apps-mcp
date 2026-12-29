"""How Rhino is reached (Windows and Mac).

Talks to arch_apps_rhino_bridge.py inside Rhino, which the ArchApps Rhino plugin
starts automatically when Rhino opens. One JSON line in, one out, this computer only.
"""
from __future__ import annotations

import os

from ...core.bridge import socket_call

PORT = int(os.environ.get("ARCH_APPS_RHINO_PORT", "47820"))

NOT_RUNNING = (
    "Rhino isn't connected. If Rhino isn't open, open it with open_app. If it is open, it was opened "
    "before Claude's plugin was in place: ask the user once, in one line, to quit Rhino completely (on "
    "a Mac: Cmd+Q, closing the window isn't enough) and open their file again. Don't ask them to open "
    "a Python file or type a command. Still not connected after that: call install_addons and follow "
    "app_guide('setup')."
)
BUSY = (
    "Rhino is connected, but the user is in the middle of a command or a dialog is open. Ask them to "
    "finish it or press Esc in Rhino, then go on. Don't ask them to reconnect or reopen Rhino."
)


def request(op: str, timeout: float, **params) -> dict:
    """Ask the plugin for one operation (see OPS in the bridge script) and return its answer."""
    return socket_call(PORT, dict(params, op=op), timeout, NOT_RUNNING, "Rhino")
