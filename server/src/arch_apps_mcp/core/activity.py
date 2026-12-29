"""The activity log: a plain-text file the user can read, and where problems are looked up."""
from __future__ import annotations

import datetime as _dt
import traceback

from .settings import home


def log(app: str, action: str, body: str = "") -> None:
    """Append what was run. Logging must never stop the work, so a full disk is ignored."""
    try:
        stamp = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(home("logs") / "activity.log", "a", encoding="utf-8") as f:
            f.write(f"\n=== {stamp} | {app} | {action}\n{body.strip()}\n")
    except OSError:
        pass


def error(app: str, action: str, problem: BaseException) -> None:
    """Write down an error the user doesn't see because the work goes on without that step."""
    log(app, f"{action} FAILED", "".join(traceback.format_exception(problem)))
