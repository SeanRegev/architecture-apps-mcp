"""Revit bridge client (Windows; Revit doesn't exist on Mac).

Talks over local HTTP to the ArchApps pyRevit extension (bridges/revit), which uses
pyRevit Routes to run inside the open Revit session.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from .util import BridgeError

BASE = os.environ.get("ARCH_APPS_REVIT_URL", "http://127.0.0.1:48884/arch-apps")

NOT_RUNNING = (
    "Revit isn't connected. Revit must be open on this Windows computer with pyRevit "
    "installed, the ArchApps extension added, and pyRevit Settings > Routes switched on "
    "(see the connect-apps skill)."
)


def call(route: str, payload: dict | None = None, timeout: float = 180) -> dict:
    url = f"{BASE}/{route.strip('/')}/"
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="GET" if data is None else "POST",
        headers={"Content-Type": "application/json"},
    )
    # Never send localhost traffic through a proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            body = r.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        if e.code == 404:
            raise BridgeError(
                "pyRevit answered, but the ArchApps extension isn't loaded. Add the "
                "extension folder in pyRevit Settings > Custom Extension Directories and reload."
            )
    except (urllib.error.URLError, OSError) as e:
        if "timed out" in str(e).lower():
            raise BridgeError(
                "Revit didn't answer in time. It may be busy or showing a dialog; ask the user to check Revit."
            )
        raise BridgeError(NOT_RUNNING)
    try:
        resp = json.loads(body)
    except ValueError:
        raise BridgeError(f"Unexpected answer from Revit: {body[:300]}")
    if isinstance(resp, str):  # some pyRevit versions double-encode
        try:
            resp = json.loads(resp)
        except ValueError:
            pass
    if isinstance(resp, dict) and resp.get("ok") is False:
        raise BridgeError("Revit reported an error:\n" + str(resp.get("error", "unknown")))
    if isinstance(resp, dict) and "data" in resp and "ok" in resp:
        return resp["data"]
    return resp


def running() -> dict:
    try:
        return {"connected": True, **call("status", timeout=5)}
    except BridgeError as e:
        return {"connected": False, "note": str(e)}
