"""Rhino client (Windows and Mac).

Talks to arch_apps_rhino_bridge.py inside Rhino, which the ArchApps Rhino plugin
starts automatically when Rhino opens. One JSON line in, one out, this computer only.
"""
from __future__ import annotations

import os

from .util import BridgeError, socket_call

PORT = int(os.environ.get("ARCH_APPS_RHINO_PORT", "47820"))

NOT_RUNNING = (
    "Rhino isn't connected. Rhino must be open on this computer. The ArchApps plugin installs "
    "itself and connects when Rhino opens, so if Rhino was already open when Claude started, "
    "ask the user to close and reopen Rhino once. If it still isn't connected, they can type "
    "ArchApps in Rhino's command line."
)


def call(op: str, timeout: float = 120, **params) -> dict:
    if op == "ping":  # only checking the connection: no blue frame
        return socket_call(PORT, dict(params, op=op), timeout, NOT_RUNNING, "Rhino")
    from . import glow
    with glow.working("rhino"):  # the blue frame shows around Rhino while Claude works in it
        return socket_call(PORT, dict(params, op=op), timeout, NOT_RUNNING, "Rhino")


def running() -> dict:
    try:
        return {"connected": True, **call("ping", timeout=5)}
    except BridgeError as e:
        return {"connected": False, "note": str(e)}
