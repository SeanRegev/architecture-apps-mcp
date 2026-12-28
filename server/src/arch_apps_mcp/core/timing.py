"""Time limits: an app that is open but stuck must never hang a tool."""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")


class TimeLimit(Exception):
    """The call didn't finish in time (it is left behind in its own thread)."""

    def __init__(self, seconds: float):
        super().__init__(f"no answer in {seconds:g} seconds")
        self.seconds = seconds


def run_with_limit(fn: Callable[[], T], seconds: float) -> T:
    """fn()'s value or its error; TimeLimit when it takes longer than `seconds`."""
    outcome: dict = {}

    def run() -> None:
        try:
            outcome["value"] = fn()
        except BaseException as e:  # noqa: BLE001 - handed to the caller below
            outcome["error"] = e

    thread = threading.Thread(target=run, name="time-limit", daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        raise TimeLimit(seconds)
    if "error" in outcome:
        raise outcome["error"]
    return outcome["value"]


def wait_until(check: Callable[[], object], seconds: float, interval: float = 2.0) -> bool:
    """True as soon as check() is; False after `seconds`. An error in check() counts as "not yet"."""
    end = time.time() + seconds
    while time.time() < end:
        try:
            if check():
                return True
        except Exception:  # noqa: BLE001 - the app may still be starting
            pass
        time.sleep(interval)
    return False
