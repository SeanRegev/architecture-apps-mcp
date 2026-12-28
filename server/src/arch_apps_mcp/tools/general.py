"""Tools about all the apps together: which are open, opening one, setup, guides and backups."""
from __future__ import annotations

from pathlib import Path
from typing import Literal

from ..connectors import installing, registry
from ..connectors.base import AppConnector, Toolbox
from ..core import files, settings
from ..core.activity import log
from ..core.errors import BridgeError
from ..core.timing import wait_until
from .registration import GUIDES

# Literal of a tuple means one of its items, so a new app in the registry shows up here by itself.
AppName = Literal[registry.names()]
GuideTopic = Literal[("architect", *dict.fromkeys(c.guide for c in registry.CONNECTORS), "setup")]


def register(toolbox: Toolbox) -> None:
    """Offer these tools to Claude, in this order."""
    toolbox.tool(read_only=True)(apps_status)
    toolbox.tool(read_only=True)(app_guide)
    toolbox.tool(title="Open an app")(open_app)
    toolbox.tool(install_addons)
    toolbox.tool(backup_file)


def apps_status() -> dict:
    """Check which of the six apps are open and reachable right now. Call this first."""
    status = {connector.name: connector.status() for connector in registry.CONNECTORS}
    installing.install_missing()
    return {
        **status,
        "addons": installing.last_results(),
        "read_only_mode": settings.read_only(),
        "activity_log": str(settings.home("logs") / "activity.log"),
    }


def app_guide(topic: GuideTopic) -> str:
    """How to work like an architect, and how to work in one app. topic: architect (what a change to a
    building brings with it, drafting rules, what to check: read it before drawing, changing or checking
    a building); autocad, rhino, revit or adobe (Illustrator, InDesign, Photoshop): recipes for real
    elements, units, Hebrew text, traps, read before the first script for that app; setup (connecting
    and fixing connections)."""
    return (GUIDES / f"{topic}.md").read_text(encoding="utf-8")


def open_app(app: AppName, file: str = "", version: str = "", user_confirmed: bool = False) -> dict:
    """Open one of the apps on this computer, optionally with a file, and wait until Claude is
    connected to it. If the app is already open and a file is given, the file opens in it.
    version picks a specific copy (e.g. "2025" for Revit, "8" for Rhino); default the newest.
    Use this instead of asking the user to open the app. Never closes anything."""
    connector = registry.get(app)
    if settings.ask_before_opening() and not user_confirmed:
        raise BridgeError(
            "The user asked to be asked before Claude opens apps. Ask them in one short line "
            f"(e.g. \"Open {connector.label}?\") and call again with user_confirmed=true after a yes."
        )
    if file and not Path(file).expanduser().is_file():
        raise BridgeError(f"File not found: {file}")
    if connector.is_connected():
        return _open_in_running(connector, file)
    return _start(connector, file, version)


def _open_in_running(connector: AppConnector, file: str) -> dict:
    if not file:
        return {"app": connector.name, "status": "already open and connected"}
    connector.open_file(file)
    log(connector.name, "open_app (file in open app)", file)
    return {"app": connector.name, "status": "opened the file in the app that was already open", "file": file}


def _start(connector: AppConnector, file: str, version: str) -> dict:
    """Start the app and wait until Claude can work in it, or do the app's own steps after a start."""
    target = connector.start(file, version)
    log(connector.name, "open_app (started)", f"{target} {file}")
    started = {"app": connector.name, "started": target, "file": file or None}
    own_steps = connector.after_start()
    if own_steps is not None:
        return {**started, **own_steps}
    if wait_until(connector.is_connected, connector.program.start_seconds):
        return {**started, "status": "open and connected"}
    return {**started, "status": ("still starting; check again with apps_status in a moment. If it opens but "
                                  "doesn't connect, see app_guide('setup').")}


def install_addons() -> list[dict]:
    """Install or repair the Rhino plugin and Revit add-in that let those apps connect by
    themselves. This already runs automatically when the connection starts; call it after
    the user installed Rhino or Revit, or when apps_status shows an add-on problem."""
    return installing.install_all()


def backup_file(path: str) -> dict:
    """Copy a saved file next to itself with a timestamp (name_backup-YYYYMMDD-HHMMSS.ext).
    Use before the first change to a user's DWG, 3DM, RVT, AI, INDD or PSD."""
    return files.backup_file(path)
