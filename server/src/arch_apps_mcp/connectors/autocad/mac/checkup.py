"""Why Claude can or can't work in AutoCAD for Mac right now, in plain words, with the one line to tell
the user. Repairs Claude's part in AutoCAD when it is missing or outdated."""
from __future__ import annotations

from ....core.errors import BridgeError
from .. import setup
from ..program import installed
from . import app, folder, knock_log, limits, live
from .connecting import Connection, user_took_over
from .messages import ASK_USER, NOT_OPEN, TAKEN

CONNECTED = "Connected: Claude can work in AutoCAD now."
REOPEN = "Close the drawing in AutoCAD and open it again, then ask me once more."


def check(mode: live.LiveMode, connection: Connection) -> dict:
    """tell_user: the line for the user, None when all is well."""
    limits.write_for_autocad()
    out = _what_is_known(mode)
    _diagnose(connection, out)
    # Kept when connected too: after the user typed "claude" it still tells why Claude couldn't come in by itself.
    return {**out, "connecting_stopped_at": knock_log.stopped_at(), "connecting_steps": knock_log.tail()}


def _what_is_known(mode: live.LiveMode) -> dict:
    age = live.heartbeat_age()
    return {
        "live_mode": "on" if live.is_live() else "off",
        "last_heard_from_autocad": None if age is None else f"{age:.0f} s ago",
        "last_stop": live.last_stop_reason(),
        **mode.keepalive_state(),
        "recent_events": live.log_tail(),
        "folder": str(folder.create()),
        "setup": setup.state(),
    }


def _diagnose(connection: Connection, out: dict) -> None:
    """Add what is wrong and what to do about it to `out`."""
    if not out["setup"]:
        _never_set_up(out)
        return
    if not all(s["installed"] and s["same_folder"] and s["current"] for s in out["setup"]):
        _repair(out)
    if out["live_mode"] == "on":
        _already_in(out)
    elif user_took_over():
        out.update(status="The user took AutoCAD back a moment ago.", tell_user=None, next=TAKEN)
    elif not (installed() and _try_to_connect(connection, out)):
        _ask_the_user(out)


def _never_set_up(out: dict) -> None:
    out["problem"] = "AutoCAD's settings folder wasn't found, so Claude's part isn't installed yet."
    out["tell_user"] = "Open AutoCAD with a drawing, then tell me and I'll finish the setup."
    out["repair"] = setup.install()


def _repair(out: dict) -> None:
    out["repair"] = setup.install()
    out["problem"] = ("Claude's part in AutoCAD was missing, outdated or pointed at another folder. "
                      "It has been repaired.")
    out["tell_user"] = REOPEN  # only if Claude can't get into the open drawing after this


def _already_in(out: dict) -> None:
    if live.has_current_script() or live.job_running():
        _connected(out)
    else:
        out["problem"] = "This drawing was opened before Claude's part was updated."
        out["tell_user"] = REOPEN


def _connected(out: dict) -> None:
    out.update(live_mode="on", status=CONNECTED, tell_user=None)
    out.pop("problem", None)  # repaired, and loaded in the drawing that is open


def _try_to_connect(connection: Connection, out: dict) -> bool:
    """True when that settles it, connected or not."""
    copy, sure = app.look()
    if copy is None and sure:
        out.update(problem="AutoCAD isn't open.", tell_user=None, next=NOT_OPEN)
        return True
    try:
        connected = connection.try_again(copy)
    except BridgeError as e:
        out.update(status="Not connected yet.", next=str(e),
                   tell_user="Finish the command in AutoCAD or press Esc, then I'll go on.")
        return True
    if connected:
        _connected(out)
        return True
    if copy is None:
        knock_log.add(knock_log.CANT_TELL)
    out["recent_events"] = live.log_tail()
    return False


def _ask_the_user(out: dict) -> None:
    out["status"] = "Not connected: AutoCAD has live mode off, and Claude couldn't connect by itself."
    if out["last_stop"]:
        out["why_it_stopped"] = out["last_stop"]
    if "repair" in out:
        return  # the drawing that is open still has the old part: tell_user says to reopen it
    out["tell_user"] = ASK_USER
    out["if_typing_claude_does_nothing"] = (
        "If AutoCAD says the command is unknown, ask them to close and reopen the drawing (and click "
        "Always Load if AutoCAD asks about loading a file). Nothing else: no APPLOAD, no terminal.")
