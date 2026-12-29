"""knock.log: the steps of connecting. Claude writes its steps here and archapps_live.lsp its own, so
Claude can say in plain words where connecting stopped. Never drawing names or folders."""
from __future__ import annotations

import contextlib
import time

from . import folder

NAME = "knock.log"
MAX_LINES = 200

# Claude's steps
ASKED = "asked AutoCAD to open the helper"
OPEN_FAILED = "couldn't open the helper"
CONNECTED = "connected"
WAS_BUSY = "busy"
NO_ANSWER = "no answer after"
CANT_TELL = "couldn't tell whether AutoCAD is open"

# AutoCAD's last step -> where connecting stopped.
STOPPED_AFTER = {
    "helper opened": "Claude's small helper drawing opened, but its work didn't start.",
    "closing helper": ("Claude's small helper drawing was closing, but Claude didn't get into the user's drawing "
                       "after it. Maybe no drawing is open."),
    "helper still open": "Claude's small helper drawing didn't close.",
    "script loaded in drawing": ("Claude's part was loaded in the user's drawing, but connecting didn't "
                                 "start there."),
    "connecting": "Claude reached the user's drawing, but AutoCAD didn't answer after that.",
    "user in a command": "The user was in the middle of a command in AutoCAD.",
    "part of the setup is missing": "The helper drawing opened, but part of Claude's setup is missing.",
}
COULDNT_SEE = "Claude couldn't see whether AutoCAD is open."
COULDNT_ASK = "AutoCAD couldn't be asked to open Claude's small helper drawing."
WAS_SLOW = "AutoCAD was slow: it opened Claude's small helper drawing after Claude had stopped waiting."
NEVER_OPENED = ("AutoCAD didn't open Claude's small helper drawing, or didn't load Claude's part with it. "
                "If a drawing called Claude is connecting is open, the user can close it.")


def tail(lines: int = 12) -> list[str]:
    return folder.read(NAME).splitlines()[-lines:]


def add(step: str) -> None:
    """One line in the same form AutoCAD writes. Without the log connecting works just as well."""
    with contextlib.suppress(OSError), open(folder.create() / NAME, "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y%m%d.%H%M%S')} {step}\n")


def trim() -> None:
    lines = folder.read(NAME).splitlines()
    if len(lines) > MAX_LINES:
        with contextlib.suppress(OSError):
            folder.path(NAME).write_text("\n".join(lines[-MAX_LINES:]) + "\n", encoding="utf-8")


def stopped_at() -> str | None:
    """At which step the last try to connect stopped, in plain words. None: it worked, or never tried."""
    steps = [line.partition(" ")[2] for line in tail(MAX_LINES)]
    if steps and steps[-1] == CANT_TELL:
        return COULDNT_SEE
    if ASKED not in steps:
        return None
    last_try = steps[len(steps) - steps[::-1].index(ASKED):]
    if CONNECTED in last_try:
        return None
    if OPEN_FAILED in last_try:
        return COULDNT_ASK
    if _answered_too_late(last_try):
        return WAS_SLOW
    last = next((step for step in reversed(last_try) if step in STOPPED_AFTER), None)
    return STOPPED_AFTER[last] if last else NEVER_OPENED


def _answered_too_late(steps: list[str]) -> bool:
    gave_up = next((i for i, step in enumerate(steps) if step.startswith(NO_ANSWER)), len(steps))
    return any(step in STOPPED_AFTER for step in steps[gave_up:])
