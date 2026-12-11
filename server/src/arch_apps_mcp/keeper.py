"""Keeper: the command interface the desktop app (Parti) calls directly, not through Claude.

    python -m arch_apps_mcp.keeper status
    python -m arch_apps_mcp.keeper connect <app> [--seconds 120]
    python -m arch_apps_mcp.keeper done
    python -m arch_apps_mcp.keeper wait-live [--seconds 120]
    python -m arch_apps_mcp.keeper tools

Every command prints one JSON object and exits 0. Exit 2 is only for a wrong command.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import subprocess
import sys
import time
from pathlib import Path

from . import adobe, autocad, autocad_mac, glow, installer, launcher, rhino, revit
from .util import BridgeError

LABELS = launcher.LABELS
APPS = launcher.APPS

STEP_CLOSED = "Press Connect to open {label}."
STEP_NOT_INSTALLED = "{label} doesn't seem to be installed on this computer."
STEP_SILENT = "Close {label} and open it again."
STEP_REVIT_SILENT = "Reopen Revit and click Always Load."
STEP_ACAD_BUSY = "Press Esc or answer the dialog in AutoCAD."
STEP_DIDNT_OPEN = "{label} didn't open. Open it by hand, then press Connect again."


def _app_state(state: str, step: str = "", document: str = "") -> dict:
    return {"state": state, "step": step, "document": document}


def _acad_doc_name() -> str:
    """Name of the open AutoCAD drawing (Windows), or "" when there is none or it can't be read."""
    try:
        return str(autocad._doc().Name)
    except Exception:
        return ""


def _process_open(app: str) -> bool:
    """Is the app's program running (even if it doesn't answer yet)?"""
    if app in adobe.APPS:
        return adobe.is_running(app)
    copies = launcher.find(app)
    if not copies:
        return False
    try:
        if launcher.IS_WIN:
            exe = Path(copies[0]).name
            out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {exe}", "/NH"],
                                 capture_output=True, text=True, timeout=10).stdout
            return exe.lower() in out.lower()
        pattern = re.escape(copies[0].rstrip("/") + "/Contents/MacOS/")
        return subprocess.run(["pgrep", "-f", pattern], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _connected(app: str) -> tuple[bool, str]:
    """(can Claude talk to the app right now, open document name)."""
    if app == "autocad":
        if not autocad.IS_WIN:
            return autocad_mac.is_live(), ""
        if not autocad.running().get("connected"):
            return False, ""
        return True, _acad_doc_name()
    if app == "rhino":
        st = rhino.running()
        return bool(st.get("connected")), st.get("document") or ""
    if app == "revit":
        st = revit.running()
        return bool(st.get("connected")), st.get("document") or ""
    return adobe.is_running(app), ""


def _state(app: str) -> dict:
    label = LABELS[app]
    try:
        connected, document = _connected(app)
    except Exception:  # a broken probe must not break status for the other apps
        connected, document = False, ""
    if connected:
        return _app_state("connected", "", document)
    if app not in adobe.APPS and _process_open(app):
        if app == "autocad" and not autocad.IS_WIN:
            return _app_state("needs_you", autocad_mac.ASK_USER)
        if app == "autocad":
            return _app_state("needs_you", STEP_ACAD_BUSY)
        if app == "revit":
            return _app_state("needs_you", STEP_REVIT_SILENT)
        return _app_state("needs_you", STEP_SILENT.format(label=label))
    if not launcher.find(app):
        return _app_state("not_installed", STEP_NOT_INSTALLED.format(label=label))
    return _app_state("closed", STEP_CLOSED.format(label=label))


def status() -> dict:
    return {"apps": {app: _state(app) for app in APPS}}


def connect(app: str, seconds: float = 120.0) -> dict:
    """Open the app if it is closed, repair its add-on, and wait until Claude can reach it."""
    try:
        installer.install_all()
    except Exception:  # setup problems must not block the connection itself
        pass
    st = _state(app)
    if st["state"] == "not_installed":
        return st
    if st["state"] == "closed":
        try:
            launcher.launch(app)
        except Exception:  # no copy is the not_installed case above, so this is a real failure to open
            return _app_state("needs_you", STEP_DIDNT_OPEN.format(label=LABELS[app]))
    end = time.time() + seconds
    while True:
        st = _state(app)
        remaining = end - time.time()
        if st["state"] == "connected" or remaining <= 0:
            return st
        time.sleep(min(2.0, remaining))


def done() -> dict:
    """Claude is finished: hand AutoCAD back (unless a real job is running) and drop the blue frames."""
    ended = False
    if autocad_mac.is_live() and not autocad_mac.job_running():
        autocad_mac.end_live()
        ended = True
    glow.end_all(include_busy=False)
    return {"ended_live": ended, "released": True}


def wait_live(seconds: float = 120.0) -> dict:
    end = time.time() + seconds
    while True:
        if autocad_mac.is_live():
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
    c.add_argument("app", choices=APPS)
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
