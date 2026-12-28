"""Revit client (Windows; Revit doesn't exist on Mac).

Talks to the ArchApps Revit add-in, which installs itself into Revit 2023-2026 and
starts with Revit. One JSON line in, one out, this computer only.
"""
from __future__ import annotations

import os

from .core.bridge import socket_call
from .core.errors import BridgeError

PORT = int(os.environ.get("ARCH_APPS_REVIT_PORT", "47821"))

NOT_RUNNING = (
    "Revit isn't connected. Revit must be open on this Windows computer. The ArchApps add-in "
    "installs itself, so if Revit was already open when Claude started, ask the user to close "
    "and reopen Revit once. The first time, Revit asks about the ArchApps add-in: they should "
    "click 'Always Load'."
)


MAX_WAIT = 590  # the add-in stops waiting after 10 minutes; give up just before it does


def call(op: str, payload: dict | None = None, timeout: float = 180) -> dict:
    timeout = min(timeout, MAX_WAIT)
    if op == "status":  # only checking the connection: no blue frame
        return socket_call(PORT, dict(payload or {}, op=op), timeout, NOT_RUNNING, "Revit")
    from . import glow
    with glow.working("revit"):  # the blue frame shows around Revit while Claude works in it
        return socket_call(PORT, dict(payload or {}, op=op), timeout, NOT_RUNNING, "Revit")


def running() -> dict:
    try:
        return {"connected": True, **call("status", timeout=5)}
    except BridgeError as e:
        return {"connected": False, "note": str(e)}
