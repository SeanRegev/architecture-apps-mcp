"""Keeper: the command interface the desktop app (Parti) calls directly, not through Claude.

    python -m arch_apps_mcp.keeper status
    python -m arch_apps_mcp.keeper connect <app> [--seconds 120]
    python -m arch_apps_mcp.keeper done
    python -m arch_apps_mcp.keeper wait-live [--seconds 120]
    python -m arch_apps_mcp.keeper tools

Every command prints one JSON object and exits 0. Exit 2 is only for a wrong command.
status and done never start the blue-frame helper (glow) and never create folders.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import threading
import time

from .connectors import installing, registry
from .connectors.base import AppConnector, Health
from .core import settings

STATUS_BUDGET = 4.0  # status answers within this many seconds, whatever the apps do

STEP_CLOSED = "Press Connect to open {label}."
STEP_NOT_INSTALLED = "{label} doesn't seem to be installed on this computer."
STEP_DIDNT_OPEN = "{label} didn't open. Open it by hand, then press Connect again."
STEP_NO_ANSWER = ("It isn't answering right now. Check its window for a message, "
                  "or close it and open it again.")


def _app_state(state: str, step: str = "", document: str = "") -> dict:
    return {"state": state, "step": step, "document": document}


def _state(connector: AppConnector) -> dict:
    """One app as the desktop app shows it."""
    try:
        health = connector.health()
    except Exception:  # a broken probe must not break status for the other apps
        health = Health(connected=False, running=False)
    if health.connected:
        return _app_state("connected", "", health.document)
    if health.running:
        return _app_state("needs_you", health.step)
    if not connector.installed():
        return _app_state("not_installed", STEP_NOT_INSTALLED.format(label=connector.label))
    return _app_state("closed", STEP_CLOSED.format(label=connector.label))


def status() -> dict:
    """All the apps at once, within STATUS_BUDGET seconds. An app that has not answered by then
    is reported as needs_you (its probe keeps running in the background and is then dropped)."""
    results: dict[str, dict] = {}
    threads = []
    for connector in registry.CONNECTORS:
        t = threading.Thread(target=lambda c=connector: results.__setitem__(c.name, _state(c)), daemon=True)
        threads.append(t)
        t.start()
    deadline = time.monotonic() + STATUS_BUDGET
    for t in threads:
        t.join(max(0.0, deadline - time.monotonic()))
    return {"apps": {name: results.get(name) or _app_state("needs_you", STEP_NO_ANSWER)
                     for name in registry.names()}}


def connect(app: str, seconds: float = 120.0) -> dict:
    """Open the app if it is closed, repair its add-on, and wait until Claude can reach it."""
    installing.install_all()  # a setup that fails is logged there and does not block the connection
    connector = registry.get(app)
    st = _state(connector)
    if st["state"] == "not_installed":
        return st
    if st["state"] == "closed":
        try:
            connector.start()
        except Exception:  # no copy is the not_installed case above, so this is a real failure to open
            return _app_state("needs_you", STEP_DIDNT_OPEN.format(label=connector.label))
    if st["state"] == "needs_you":
        try:
            connector.connect()  # connects by itself; if it can't, the state says what to do
        except Exception:  # noqa: BLE001 - the answer below already tells the user the next step
            pass
    end = time.time() + seconds
    while True:
        st = _state(connector)
        remaining = end - time.time()
        if st["state"] == "connected" or remaining <= 0:
            return st
        time.sleep(min(2.0, remaining))


def _release_frames() -> None:
    """Remove every linger marker (active-*.txt) whatever PID wrote it, so the frames fade now.
    busy-*.txt markers belong to calls still running and are kept."""
    for f in (settings.HOME / "glow").glob("active-*.txt"):
        try:
            f.unlink()
        except OSError:
            pass


def done() -> dict:
    """Claude is finished: hand the apps back (unless a real job is running) and drop the blue frames."""
    given_back = [connector.finished() for connector in registry.CONNECTORS]  # a list: ask every app
    _release_frames()
    return {"ended_live": any(given_back), "released": True}


def wait_live(seconds: float = 120.0) -> dict:
    """Wait until the user has let Claude in (AutoCAD on a Mac)."""
    end = time.time() + seconds
    while True:
        if any(connector.is_let_in() for connector in registry.CONNECTORS):
            return {"live": True}
        remaining = end - time.time()
        if remaining <= 0:
            return {"live": False}
        time.sleep(min(1.0, remaining))


def tools() -> dict:
    from . import server  # imported here so the other commands stay fast

    listed = asyncio.run(server.mcp.list_tools())
    return {"tools": [{"name": t.name,
                       "read_only": bool(t.annotations and t.annotations.read_only_hint)} for t in listed]}


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m arch_apps_mcp.keeper")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    c = sub.add_parser("connect")
    c.add_argument("app", choices=registry.names())
    c.add_argument("--seconds", type=float, default=120.0)
    sub.add_parser("done")
    w = sub.add_parser("wait-live")
    w.add_argument("--seconds", type=float, default=120.0)
    sub.add_parser("tools")
    return p


def main(argv: list[str]) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as e:  # argparse exits 2 on a wrong command
        return int(e.code or 0)
    if args.command == "status":
        out = status()
    elif args.command == "connect":
        out = connect(args.app, args.seconds)
    elif args.command == "done":
        out = done()
    elif args.command == "wait-live":
        out = wait_live(args.seconds)
    else:
        out = tools()
    print(json.dumps(out))  # ASCII only: Hebrew names come out as \u escapes, safe on any console
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
