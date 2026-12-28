"""The safety guard: look-only mode, and an explicit yes before a script deletes something."""
from __future__ import annotations

import re
from collections.abc import Iterable

from .errors import BridgeError
from .settings import read_only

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


def guard(app: str, code: str, allow_delete: bool) -> None:
    check_script(_DESTRUCTIVE.get(app, ()), code, allow_delete)


def check_script(destructive: Iterable[str], code: str, allow_delete: bool) -> None:
    """Block every script in look-only mode (a script can always change something, so reading goes
    through the info and picture tools) and block deletions unless explicitly allowed."""
    if read_only():
        raise BridgeError(
            "Look only is switched on in Claude's settings for Architecture Apps, so nothing can be "
            "changed in the app. Reading and pictures still work."
        )
    if allow_delete:
        return
    for pat in (*destructive, *_COMMON):
        m = re.search(pat, code, flags=re.IGNORECASE | re.MULTILINE)
        if m:
            raise BridgeError(
                "Blocked: this looks like it deletes or discards something "
                f"(matched '{m.group(0).strip()}'). Tell the user exactly what would be removed, "
                "get an explicit yes, then call again with allow_delete=true."
            )
