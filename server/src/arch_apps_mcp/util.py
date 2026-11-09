"""Shared helpers: errors, the safety guard, the activity log and file backups."""
from __future__ import annotations

import datetime as _dt
import os
import re
import shutil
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


def read_only() -> bool:
    return os.environ.get("ARCH_APPS_READ_ONLY", "").strip().lower() in ("1", "true", "yes")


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


def guard(app: str, code: str, allow_delete: bool, writes: bool = True) -> None:
    """Block changes in read-only mode and block deletions unless explicitly allowed."""
    if read_only() and (writes or "Transaction(" in code):
        raise BridgeError(
            "This connection is in read-only mode (ARCH_APPS_READ_ONLY is set), so nothing "
            "can be changed in the app. Use the info/query tools instead."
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
