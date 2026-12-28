"""Which computer this is. The only place that asks, so a test can stand in for the other one."""
from __future__ import annotations

import sys


def name() -> str:
    """"win", "mac" or "other"."""
    return {"win32": "win", "darwin": "mac"}.get(sys.platform, "other")


def is_windows() -> bool:
    return name() == "win"


def is_mac() -> bool:
    return name() == "mac"
