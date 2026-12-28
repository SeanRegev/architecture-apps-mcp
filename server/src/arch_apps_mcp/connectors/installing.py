"""Puts Claude's parts into all the apps when the server starts, and remembers how that went."""
from __future__ import annotations

import os
import threading

from ..core import activity
from . import registry
from .base import AppConnector

NOT_FOUND = "wasn't found"  # in a status: the app made no settings folder yet, so try again later

_lock = threading.Lock()
_last: dict[str, list[dict]] = {}  # connector name -> its last results


def last_results() -> list[dict]:
    """What the last installation said, for all apps. -> [{"app", "status", ...}]"""
    return [result for results in list(_last.values()) for result in results]


def install_all() -> list[dict]:
    """Install or repair every app's part."""
    with _lock:
        for connector in registry.CONNECTORS:
            _install(connector)
        return last_results()


def install_missing() -> None:
    """Try again for the apps whose settings folder wasn't found last time. Doesn't wait for an
    installation that is still running when nothing is known to be missing."""
    missing = [connector for connector in registry.CONNECTORS
               if any(NOT_FOUND in result.get("status", "") for result in _last.get(connector.name, []))]
    if missing:
        with _lock:
            for connector in missing:
                _install(connector)


def install_in_background() -> None:
    """At the start of the server, so Claude doesn't have to wait for it."""
    if os.environ.get("ARCH_APPS_NO_AUTO_INSTALL", "").strip().lower() in ("1", "true", "yes"):
        return
    threading.Thread(target=install_all, daemon=True, name="archapps-install").start()


def _install(connector: AppConnector) -> None:
    try:
        _last[connector.name] = connector.install_addon()
    except Exception as e:  # noqa: BLE001 - one app's setup must not break the connection to the others
        activity.error(connector.name, "install", e)
        _last[connector.name] = [{"app": connector.name, "status": f"setup failed: {e}"}]
