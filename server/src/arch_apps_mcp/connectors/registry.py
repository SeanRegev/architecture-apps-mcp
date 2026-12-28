"""The list of apps. Adding an app to the package is one line in CONNECTORS."""
from __future__ import annotations

from ..core.errors import BridgeError
from .adobe import IllustratorConnector, InDesignConnector, PhotoshopConnector
from .base import AppConnector

CONNECTORS: tuple[AppConnector, ...] = (
    IllustratorConnector(),
    InDesignConnector(),
    PhotoshopConnector(),
)


def names() -> tuple[str, ...]:
    return tuple(c.name for c in CONNECTORS)


def get(name: str) -> AppConnector:
    key = str(name).strip().lower()
    for connector in CONNECTORS:
        if connector.name == key:
            return connector
    raise BridgeError(f"app must be one of: {', '.join(names())}")
