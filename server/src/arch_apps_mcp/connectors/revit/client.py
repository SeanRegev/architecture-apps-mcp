"""The socket to the ArchApps add-in inside Revit: one JSON line in, one out, this computer only."""
from __future__ import annotations

import os

from ...core.bridge import socket_call

PORT = int(os.environ.get("ARCH_APPS_REVIT_PORT", "47821"))

NOT_RUNNING = (
    "Revit isn't connected. Revit must be open on this Windows computer. The ArchApps add-in "
    "installs itself, so if Revit was already open when Claude started, ask the user to close "
    "and reopen Revit once. The first time, Revit asks about the ArchApps add-in: they should "
    "click 'Always Load'."
)

MAX_WAIT = 590  # the add-in stops waiting after 10 minutes; give up just before it does


def send(op: str, payload: dict | None, timeout: float) -> dict:
    """Ask the add-in to do one thing and return its answer."""
    return socket_call(PORT, dict(payload or {}, op=op), min(timeout, MAX_WAIT), NOT_RUNNING, "Revit")
