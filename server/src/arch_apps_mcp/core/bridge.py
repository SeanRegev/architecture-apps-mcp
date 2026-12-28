"""One request to an add-on running inside an app, over a socket on this computer only."""
from __future__ import annotations

import json
import socket
import time

from .errors import BridgeError

ANSWER_GRACE = 1.0  # seconds past start_by, so the add-on can still say what happened to the request


def socket_call(port: int, req: dict, timeout: float, not_running: str, label: str) -> dict:
    """Send one JSON request line to an app's add-on on this computer and return its data.

    The request carries `start_by` (clock time). An add-on that gets to it later drops it: by then
    Claude has given up and may have sent it again, and a change must never run twice."""
    req = dict(req, start_by=time.time() + timeout)
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=3) as s:
            s.settimeout(timeout + ANSWER_GRACE)
            s.sendall(json.dumps(req).encode("utf-8") + b"\n")
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
    except ConnectionRefusedError:
        raise BridgeError(not_running)
    except (socket.timeout, TimeoutError, OSError) as e:
        raise BridgeError(
            f"{label} didn't answer in time ({e}). It may be busy or showing a dialog; "
            f"ask the user to press Esc or answer the dialog in {label}. If the request hadn't started "
            "yet, it was dropped. If it had, it may still finish: before repeating a change, look at "
            "the file to see whether it was already made."
        )
    if not buf.strip():
        raise BridgeError(f"{label} closed the connection without answering.")
    resp = json.loads(buf.decode("utf-8"))
    if not resp.get("ok"):
        raise BridgeError(f"{label} reported an error:\n" + str(resp.get("error", "unknown")))
    return resp.get("data", {})
