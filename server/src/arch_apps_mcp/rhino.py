"""Rhino bridge client (Windows and Mac).

Talks to bridges/rhino/arch_apps_rhino_bridge.py, a small listener the user starts
inside Rhino. One JSON line in, one JSON line out, on this computer only.
"""
from __future__ import annotations

import json
import os
import socket

from .util import BridgeError

HOST = "127.0.0.1"
PORT = int(os.environ.get("ARCH_APPS_RHINO_PORT", "47820"))

NOT_RUNNING = (
    "Rhino isn't connected. Ask the user to open Rhino and start the bridge: type "
    "RunPythonScript, press Enter, and choose arch_apps_rhino_bridge.py "
    "(see the connect-apps skill to make it start automatically)."
)


def call(op: str, timeout: float = 120, **params) -> dict:
    req = dict(params, op=op)
    try:
        with socket.create_connection((HOST, PORT), timeout=3) as s:
            s.settimeout(timeout)
            s.sendall(json.dumps(req).encode("utf-8") + b"\n")
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
    except (ConnectionRefusedError, socket.timeout, TimeoutError, OSError) as e:
        if isinstance(e, ConnectionRefusedError):
            raise BridgeError(NOT_RUNNING)
        raise BridgeError(
            f"Rhino didn't answer in time ({e}). It may be busy or waiting inside a command; "
            "ask the user to press Esc in Rhino and try again."
        )
    if not buf.strip():
        raise BridgeError("Rhino closed the connection without answering.")
    resp = json.loads(buf.decode("utf-8"))
    if not resp.get("ok"):
        raise BridgeError("Rhino reported an error:\n" + str(resp.get("error", "unknown")))
    return resp.get("data", {})


def running() -> dict:
    try:
        d = call("ping", timeout=5)
        return {"connected": True, **d}
    except BridgeError as e:
        return {"connected": False, "note": str(e)}
