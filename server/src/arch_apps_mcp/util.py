"""Shared helpers: errors, the safety guard, the activity log and file backups."""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import shutil
import socket
import time
from pathlib import Path


try:  # mcp 2.x: only ToolError messages are shown to the model
    from mcp.server.mcpserver.exceptions import ToolError as _Base
except ImportError:  # mcp 1.x
    _Base = Exception


class BridgeError(_Base):
    """An error whose message is safe and useful to show to Claude and the user."""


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


# Patterns that suggest a script deletes or discards the user's work.
# This is a heuristic safety net, not a sandbox: the skill also tells Claude to ask first.
_COMMON = [r"\bos\.(remove|unlink|rmdir)\b", r"\bshutil\.rmtree\b", r"\bFile\.Delete\b"]
_DESTRUCTIVE = {
    "autocad": [
        r"(^|[\s_.\-(])(erase|purge|laydel|overkill)\b",
        r"\bentdel\b",
        r"\bvla-(delete|erase)\b",
        r"\.(Delete|Erase)\(",
    ],
    "rhino": [
        r"\bDelete\w*\(",
        r"\bPurge\w*\(",
        r"(^|[\s_\-!])(Delete|Purge|DeleteLayer)\b",
    ],
    "revit": [r"\.Delete\(", r"\bPurge\w*\b"],
    "adobe": [
        r"\.remove(All)?\s*\(",
        r"\.deleteAll\s*\(",
        r"DONOTSAVECHANGES",
        r"SaveOptions\.NO\b",
    ],
}


# Look only: Revit code that runs without a transaction can still save the file or start its own.
_REVIT_WRITES = (r"Transaction\w*\s*\(|\.\s*(Save|SaveAs|SaveAsCloudModel|SaveFamily|SynchronizeWithCentral|"
                 r"ReloadLatest|LoadFamily|Commit)\s*\(")


def guard(app: str, code: str, allow_delete: bool, writes: bool = True) -> None:
    """Block changes in read-only mode and block deletions unless explicitly allowed."""
    if read_only() and (writes or re.search(_REVIT_WRITES, code)):
        raise BridgeError(
            "Look only is switched on in Claude's settings for Architecture Apps, so nothing can be "
            "changed in the app. Reading and pictures still work."
        )
    if allow_delete:
        return
    for pat in _DESTRUCTIVE.get(app, []) + _COMMON:
        m = re.search(pat, code, flags=re.IGNORECASE | re.MULTILINE)
        if m:
            raise BridgeError(
                "Blocked: this looks like it deletes or discards something "
                f"(matched '{m.group(0).strip()}'). Tell the user exactly what would be removed, "
                "get an explicit yes, then call again with allow_delete=true."
            )


def log(app: str, action: str, body: str = "") -> None:
    """Append what was run to a plain-text log the user can read."""
    try:
        stamp = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(home("logs") / "activity.log", "a", encoding="utf-8") as f:
            f.write(f"\n=== {stamp} | {app} | {action}\n{body.strip()}\n")
    except OSError:
        pass


def backup_file(path: str) -> dict:
    src = Path(path).expanduser()
    if not src.is_file():
        raise BridgeError(f"File not found: {src}. If the document was never saved, save it first.")
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    dst = src.with_name(f"{src.stem}_backup-{stamp}{src.suffix}")
    shutil.copy2(src, dst)
    return {"backup": str(dst), "size_bytes": dst.stat().st_size}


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


def take_image(path: str, prefix_fallback: bool = True) -> bytes:
    """Read a picture an app just wrote, then delete it. Apps sometimes add a suffix
    (e.g. Illustrator's artboard name), so look for files that start with the same name."""
    p = Path(path)
    if not p.exists() and prefix_fallback and p.parent.is_dir():
        cands = sorted(p.parent.glob(p.stem + "*" + p.suffix), key=lambda x: x.stat().st_mtime)
        if cands:
            p = cands[-1]
    if not p.exists():
        raise BridgeError("The app didn't write the picture. It may be showing a dialog; ask the user to check.")
    data = p.read_bytes()
    try:
        p.unlink()
    except OSError:
        pass
    return data
