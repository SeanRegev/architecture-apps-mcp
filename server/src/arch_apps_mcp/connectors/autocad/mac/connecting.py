"""Getting into the user's drawing without the user: Claude knocks by opening a tiny helper drawing.

This brings AutoCAD to the front, so only a step that works in AutoCAD may do it, never a look."""
from __future__ import annotations

import contextlib
import subprocess
import threading
import time
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from ....core.errors import BridgeError
from ..program import installed
from . import app, folder, knock_log, live
from .messages import AGAIN, BUSY, LIVE_HINT, NOT_OPEN, READY, TAKEN

KNOCK_WAIT = 25.0       # seconds AutoCAD gets to open the helper drawing and let Claude in
KNOCK_TRIES = 2         # after this many failures in a row, ask the user instead for a while
KNOCK_PAUSE = 60.0      # how long (seconds) before Claude tries by itself again
TAKEN_HOLD = 20.0       # seconds Claude stays out after the user takes AutoCAD back


@dataclass
class _Call:
    """What connecting did during one tool call."""

    knocked: bool = False
    connected: bool = False


_this_call: ContextVar[_Call | None] = ContextVar("autocad_tool_call", default=None)


@contextlib.contextmanager
def one_call() -> Iterator[None]:
    """Around one tool call: Claude opens the helper drawing at most once in it."""
    token = _this_call.set(_Call())
    try:
        yield
    finally:
        _this_call.reset(token)


def _current_call() -> _Call:
    return _this_call.get() or _Call()


def user_took_over() -> bool:
    """The user pressed Esc or Stop a moment ago: AutoCAD is theirs."""
    try:
        age = time.time() - folder.path("stopped.txt").stat().st_mtime
    except OSError:
        return False
    return age < TAKEN_HOLD and live.last_stop_reason() in live.USER_STOPS


class Connection:
    """Remembers how connecting went, so Claude doesn't keep bringing AutoCAD forward for nothing."""

    def __init__(self) -> None:
        self._lock = threading.Lock()  # calls at the same time open one helper
        self._failures = 0             # in a row
        self._last_failure = 0.0       # monotonic

    def status(self) -> dict:
        """Can Claude work in AutoCAD, as far as can be seen without connecting?"""
        if live.is_live():
            return {"connected": True, "mode": "live mode (Mac)"}
        if installed():
            copy, sure = app.look()
            if copy is None and sure:
                return {"connected": False, "mode": "Mac", "note": NOT_OPEN}
            if copy and self.can_knock():
                return {"connected": folder.knock_works(), "mode": "Mac: ready", "note": READY}
        return {"connected": False, "mode": "Mac: live mode is off", "note": LIVE_HINT}

    def can_knock(self) -> bool:
        if _current_call().knocked:
            return False
        paused = (self._failures >= KNOCK_TRIES
                  and time.monotonic() - self._last_failure < KNOCK_PAUSE)
        return not paused and folder.path(folder.HELPER).exists()

    def ensure_live(self) -> None:
        """Make sure Claude is in the user's drawing, connecting by itself when needed."""
        if live.is_live():
            return
        if user_took_over():
            raise BridgeError(TAKEN)
        if not installed():
            raise BridgeError(LIVE_HINT)
        with self._lock:
            if live.is_live():
                return
            copy, sure = app.look()
            if copy is None and sure:
                raise BridgeError(NOT_OPEN)
            if copy is None:
                knock_log.add(knock_log.CANT_TELL)  # and don't knock: that would open AutoCAD if it is closed
            elif self.can_knock() and self._knock(copy):
                return
        raise BridgeError(AGAIN if _current_call().connected else LIVE_HINT)

    def try_again(self, copy: str | None) -> bool:
        """The user wants the connection checked: knock even when it failed before. copy: the AutoCAD
        that is open, None when macOS can't tell."""
        self._failures = 0
        with self._lock:
            return live.is_live() or (copy is not None and self.can_knock() and self._knock(copy))

    def _knock(self, copy: str) -> bool:
        """Open the helper drawing, and wait until AutoCAD lets Claude into the user's drawing."""
        call = _current_call()
        call.knocked = True
        here = folder.create()
        worked, busy, knocking = here / folder.KNOCK_WORKED, here / "knock-busy.txt", here / "knock.txt"
        knock_log.trim()
        knock_log.add(knock_log.ASKED)
        busy.unlink(missing_ok=True)
        knocking.write_text(f"{time.time()}\n", encoding="utf-8")
        try:
            subprocess.run(["open", "-a", copy, str(here / folder.HELPER)],
                           capture_output=True, timeout=15, check=True)
            if _let_in(busy):
                worked.write_text("yes\n", encoding="utf-8")
                self._failures = 0
                call.connected = True
                return True
        except (OSError, subprocess.SubprocessError):
            knock_log.add(knock_log.OPEN_FAILED)
        finally:
            busy.unlink(missing_ok=True)
            knocking.unlink(missing_ok=True)  # a late helper must not connect any more
        self._failures += 1
        self._last_failure = time.monotonic()
        worked.unlink(missing_ok=True)
        return False


def _let_in(busy: Path) -> bool:
    """Wait for live mode to start. BridgeError when the user is in the middle of a command."""
    end = time.time() + KNOCK_WAIT
    while time.time() < end:
        if live.is_live():
            knock_log.add(knock_log.CONNECTED)
            return True
        if busy.exists():
            knock_log.add(knock_log.WAS_BUSY)
            raise BridgeError(BUSY)
        time.sleep(0.2)
    knock_log.add(f"{knock_log.NO_ANSWER} {KNOCK_WAIT:g} s")
    return False
