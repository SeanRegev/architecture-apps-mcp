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
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import adobe, autocad, autocad_mac, glow, installer, launcher, revit, rhino
from .core import bridge, settings
from .core.errors import BridgeError

LABELS = launcher.LABELS
APPS = launcher.APPS

STATUS_BUDGET = 4.0  # status answers within this many seconds, whatever the apps do
PROBE_SECONDS = 3.0  # one real round-trip with an Adobe app at most

STEP_CLOSED = "Press Connect to open {label}."
STEP_NOT_INSTALLED = "{label} doesn't seem to be installed on this computer."
STEP_SILENT = "Close {label} and open it again."
STEP_REVIT_SILENT = "Reopen Revit and click Always Load."
STEP_ACAD_BUSY = "Press Esc or answer the dialog in AutoCAD."
STEP_DIDNT_OPEN = "{label} didn't open. Open it by hand, then press Connect again."
STEP_NO_ANSWER = ("It isn't answering right now. Check its window for a message, "
                  "or close it and open it again.")


def _app_state(state: str, step: str = "", document: str = "") -> dict:
    return {"state": state, "step": step, "document": document}


def _bounded(fn, seconds: float):
    """Run fn in a daemon thread; raise TimeoutError if it has not returned in time."""
    box: dict = {}

    def run():
        try:
            box["value"] = fn()
        except BaseException as e:  # passed back to the caller below
            box["error"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(seconds)
    if t.is_alive():
        raise TimeoutError(f"no answer in {seconds:g} seconds")
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _mac_dir() -> Path:
    """AutoCAD's live-mode folder on Mac. Looking at it never creates it (settings.home() would)."""
    return settings.HOME / "autocad"


def _mac_live() -> bool:
    """Same rule as autocad_mac.is_live(), without its side effect (starting the glow helper)."""
    d = _mac_dir()
    try:
        age = time.time() - (d / "live.txt").stat().st_mtime
    except OSError:
        age = None
    if age is not None and age < autocad_mac.HEARTBEAT_SECONDS:
        return True
    return any(not glow.job_over(j, d / "live.txt") for j in d.glob("job-*.busy"))


def _acad_doc_name() -> str:
    """Name of the open AutoCAD drawing (Windows), or "" when there is none or it can't be read."""
    try:
        return str(autocad._doc().Name)
    except Exception:
        return ""


def _revit_running() -> dict:
    """Revit's own status call, sent directly so no blue frame is started by a status check."""
    try:
        return {"connected": True,
                **bridge.socket_call(revit.PORT, {"op": "status"}, 5, revit.NOT_RUNNING, "Revit")}
    except BridgeError as e:
        return {"connected": False, "note": str(e)}


def _adobe_answers(app: str) -> bool:
    """A real round-trip: the app runs a trivial script and answers. A process alone is not enough."""
    if not (adobe.IS_WIN or adobe.IS_MAC):
        return False
    spec = adobe._spec(app)
    script = adobe.wrap("1")

    def ask():
        raw = adobe._run_windows(spec, script) if adobe.IS_WIN else adobe._run_mac(spec, script, PROBE_SECONDS)
        return json.loads(raw).get("ok") is True

    try:
        return bool(_bounded(ask, PROBE_SECONDS))
    except Exception:
        return False


def _process_open(app: str) -> bool:
    """Is the app's program running (even if it doesn't answer yet)?"""
    if app in adobe.APPS:
        return adobe.is_running(app)
    copies = launcher.find(app)
    if not copies:
        return False
    if app == "autocad" and not launcher.IS_WIN:
        found, sure = autocad_mac.look_for_app()
        return found is not None or not sure  # can't tell: don't call it closed, that would open AutoCAD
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


def _probe(app: str) -> tuple[bool, str, bool]:
    """(Claude can reach the app now, open document name, the program is open)."""
    if app == "autocad":
        if not autocad.IS_WIN:
            if _mac_live():
                return True, "", True
            return False, "", _process_open(app)
        if autocad.running().get("connected"):
            return True, _acad_doc_name(), True
        return False, "", _process_open(app)
    if app == "rhino":
        st = rhino.running()
        if st.get("connected"):
            return True, st.get("document") or "", True
        return False, "", _process_open(app)
    if app == "revit":
        st = _revit_running()
        if st.get("connected"):
            return True, st.get("document") or "", True
        return False, "", _process_open(app)
    if not adobe.is_running(app):
        return False, "", False
    return _adobe_answers(app), "", True


def _state(app: str) -> dict:
    label = LABELS[app]
    try:
        answers, document, running = _probe(app)
    except Exception:  # a broken probe must not break status for the other apps
        answers, document, running = False, "", False
    if answers:
        return _app_state("connected", "", document)
    if running:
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
    """All six apps at once, within STATUS_BUDGET seconds. An app that has not answered by then
    is reported as needs_you (its probe keeps running in the background and is then dropped)."""
    results: dict[str, dict] = {}
    threads = {}
    for app in APPS:
        t = threading.Thread(target=lambda a=app: results.__setitem__(a, _state(a)), daemon=True)
        threads[app] = t
        t.start()
    deadline = time.monotonic() + STATUS_BUDGET
    for t in threads.values():
        t.join(max(0.0, deadline - time.monotonic()))
    return {"apps": {app: results.get(app) or _app_state("needs_you", STEP_NO_ANSWER) for app in APPS}}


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
    if app == "autocad" and not autocad.IS_WIN and st["state"] == "needs_you":
        try:
            autocad_mac.ensure_live()  # connects by itself; if it can't, the state says what to do
        except Exception:
            pass
    end = time.time() + seconds
    while True:
        st = _state(app)
        remaining = end - time.time()
        if st["state"] == "connected" or remaining <= 0:
            return st
        time.sleep(min(2.0, remaining))


def _ask_autocad_to_stop(wait: float = 5.0) -> None:
    """Ask AutoCAD (Mac live mode) to hand itself back. Same protocol as autocad_mac.end_live,
    written here because end_live also starts the glow helper."""
    d = autocad_mac.folder()
    (d / "stop.txt").write_text("claude\n", encoding="utf-8")
    end = time.time() + wait
    while time.time() < end:
        if not (d / "live.txt").exists():
            return
        time.sleep(0.2)


def _release_frames() -> None:
    """Remove every linger marker (active-*.txt) whatever PID wrote it, so the frames fade now.
    busy-*.txt markers belong to calls still running and are kept."""
    for f in (settings.HOME / "glow").glob("active-*.txt"):
        try:
            f.unlink()
        except OSError:
            pass


def done() -> dict:
    """Claude is finished: hand AutoCAD back (unless a real job is running) and drop the blue frames."""
    hb = autocad_mac.heartbeat_age()
    ended = False
    if hb is not None and hb < autocad_mac.HEARTBEAT_SECONDS and not autocad_mac.job_running():
        _ask_autocad_to_stop()
        ended = True
    _release_frames()
    return {"ended_live": ended, "released": True}


def wait_live(seconds: float = 120.0) -> dict:
    end = time.time() + seconds
    while True:
        if _mac_live():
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
