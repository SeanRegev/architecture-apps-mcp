"""The list of apps. Adding an app to the package is one line in CONNECTORS."""
from __future__ import annotations

from ..core.errors import BridgeError
from .adobe import IllustratorConnector, InDesignConnector, PhotoshopConnector
from .autocad import AutocadConnector
from .base import AppConnector
from .revit import RevitConnector
from .rhino import RhinoConnector

CONNECTORS: tuple[AppConnector, ...] = (
    AutocadConnector(),
    RhinoConnector(),
    RevitConnector(),
    IllustratorConnector(),
    InDesignConnector(),
    PhotoshopConnector(),
)


def names() -> tuple[str, ...]:
    return tuple(c.name for c in CONNECTORS)


def get(name: str) -> AppConnector:
    """The connector with this name; BridgeError with the possible names when there is none."""
    key = str(name).strip().lower()
    for connector in CONNECTORS:
        if connector.name == key:
            return connector
    raise BridgeError(f"app must be one of: {', '.join(names())}")
