"""The list of apps. Adding an app to the package is one line in CONNECTORS."""
from __future__ import annotations

from ..core.errors import BridgeError
from .base import AppConnector
from .rhino import RhinoConnector

CONNECTORS: tuple[AppConnector, ...] = (
    RhinoConnector(),
)


def names() -> tuple[str, ...]:
    return tuple(c.name for c in CONNECTORS)


def get(name: str) -> AppConnector:
    key = str(name).strip().lower()
    for connector in CONNECTORS:
        if connector.name == key:
            return connector
    raise BridgeError(f"app must be one of: {', '.join(names())}")
