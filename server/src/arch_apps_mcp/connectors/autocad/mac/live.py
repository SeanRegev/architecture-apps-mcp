"""Live mode: is AutoCAD listening, giving it jobs, and handing it back to the user."""
from __future__ import annotations

import contextlib
import os
import threading
import time
import uuid
from pathlib import Path

from .... import glow
from ....core.errors import BridgeError
from .. import lisp
from . import folder, limits
from .messages import LIVE_HINT, NO_ANSWER, TAKEN

HEARTBEAT_SECONDS = 10.0        # live mode writes every half second; this leaves room for slow moments
LIVE_VERSION = "2"              # what live.txt starts with when the current archapps_live.lsp is loaded
KEEPALIVE_EVERY = 30.0          # seconds between health checks while live mode is on
CHECK_PREFIX = "check-"         # job id of a health check: the blue frame skips job-check-<id>.busy
WORKED_RECENTLY = 15 * 60       # seconds: after this, saving no longer comes into AutoCAD by itself
USER_STOPS = ("key pressed", "the Stop button", "the Stop Claude app")
COUNTS = ("modelspace_entities", "layers")  # what AutoCAD counts before and after every job


# ------------------------------------------------------------------ what AutoCAD's files say (only looking)
def heartbeat_age() -> float | None:
    """Seconds since live mode last said it was alive, or None if it never did."""
    try:
        return time.time() - folder.path("live.txt").stat().st_mtime
    except OSError:
        return None


def job_running() -> bool:
    heartbeat = folder.path("live.txt")
    return any(not glow.job_over(busy, heartbeat) for busy in folder.path().glob("job-*.busy"))


def is_live() -> bool:
    """Is Claude in a drawing now? A long job writes no heartbeat meanwhile."""
    age = heartbeat_age()
    return (age is not None and age < HEARTBEAT_SECONDS) or job_running()


def has_current_script() -> bool:
    """False when the drawing Claude is in was opened before Claude's part was updated."""
    return folder.read("live.txt").split(" ", 1)[0] == LIVE_VERSION


def last_stop_reason() -> str | None:
    return folder.read("stopped.txt").strip() or None


def log_tail(lines: int = 8) -> list[str]:
    return folder.read("live.log").splitlines()[-lines:]


# ------------------------------------------------------------------ one job
class _Job:
    """AutoLISP for AutoCAD to run, and the files that go with it."""

    def __init__(self, check: bool):
        self.id = (CHECK_PREFIX if check else "") + uuid.uuid4().hex[:10]
        here = folder.create()
        self.source = here / f"job-{self.id}.lsp"
        self.busy = here / f"job-{self.id}.busy"
        self.result = here / f"job-{self.id}.result.txt"

    def hand_over(self, code: str) -> None:
        self.source.write_text(lisp.strip_comments(code), encoding="utf-8")
        note = folder.create() / "pending.tmp"
        note.write_text(self.id + "\n", encoding="utf-8")
        _replace_patiently(note, folder.create() / "pending.txt")

    def wait(self, timeout: float) -> None:
        """Until the result is there. BridgeError when it doesn't come."""
        end = time.time() + timeout
        while time.time() < end:
            if self.result.exists():
                return
            if self._was_dropped():
                raise BridgeError(_dropped_message())
            time.sleep(0.1)
        _remove(self.source, self.busy)  # a leftover busy file would keep the blue frame up
        raise BridgeError(NO_ANSWER)

    def take_result(self) -> str:
        text = self.result.read_text(encoding="utf-8", errors="replace")
        _remove(self.source, self.result, self.busy)
        return text

    def _was_dropped(self) -> bool:
        """Live mode ended before the job started. Looks twice: the files change one after the other."""
        if self.busy.exists() or is_live():
            return False
        time.sleep(0.5)
        return not (self.result.exists() or self.busy.exists() or is_live())


def _replace_patiently(source: Path, target: Path) -> None:
    """The target can be busy for a moment while AutoCAD reads it."""
    for _ in range(19):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            time.sleep(0.05)
    os.replace(source, target)


def _remove(*files: Path) -> None:
    for file in files:
        with contextlib.suppress(OSError):  # already gone, or AutoCAD still has it open
            file.unlink()


def _dropped_message() -> str:
    reason = last_stop_reason() or "live mode ended"
    return (f"AutoCAD was handed back to the user before this step ran ({reason}). "
            + (TAKEN if reason in USER_STOPS else "Call the tool again to go on."))


def _read_answer(text: str) -> dict:
    """"(result (entities layers) (entities layers))" as {"result", "changes"}."""
    lisp.raise_error(text)
    value = lisp.parse(text)
    if not isinstance(value, list):
        return {"result": value, "changes": {}}
    result, before, after = (value + [None, None, None])[:3]
    changes = {}
    if isinstance(before, list) and isinstance(after, list) and len(before) == len(after) == len(COUNTS):
        changes = lisp.changes(dict(zip(COUNTS, before, strict=True)), dict(zip(COUNTS, after, strict=True)))
    return {"result": result, "changes": changes}


# ------------------------------------------------------------------ working in the drawing
class LiveMode:
    """Claude's work in the drawing it is in. Getting into the drawing is connecting.py's job."""

    def __init__(self) -> None:
        self._lock = threading.Lock()  # one job at a time: AutoCAD reads one pending job
        self._keepalive: threading.Thread | None = None
        self._last_step = 0.0
        self._last_check: float | None = None
        self._worked_at = 0.0  # like _last_step, but handing AutoCAD back doesn't clear it

    def run(self, code: str, timeout: float = 60) -> dict:
        """Run AutoLISP in the drawing. -> {"result", "changes"}. Every step resets live mode's wait,
        and starts the health checks that keep it on."""
        with self._lock:
            answer = self._do_job(code, timeout)
        self._last_step = time.time()
        self._start_keepalive()
        return answer

    def worked_here(self) -> bool:
        """AutoCAD answered a real job of Claude's (not a health check) a short while ago, and the
        user didn't take AutoCAD back since."""
        return time.time() - self._worked_at < WORKED_RECENTLY and last_stop_reason() not in USER_STOPS

    def hand_back(self, wait: float = 5.0) -> dict:
        """Ask AutoCAD to leave live mode, so the user has AutoCAD back."""
        self._last_step = 0.0  # no more health checks
        if not is_live():
            return {"live_mode": "already off"}
        (folder.create() / "stop.txt").write_text("claude\n", encoding="utf-8")
        end = time.time() + wait
        while time.time() < end:
            if not folder.path("live.txt").exists():
                return {"live_mode": "off; AutoCAD is the user's again"}
            time.sleep(0.2)
        return {"live_mode": "stopping; it ends within a few seconds"}

    def release(self) -> bool:
        """hand_back(), but only when live mode is on and idle: a job that runs is left to finish."""
        age = heartbeat_age()
        if age is None or age >= HEARTBEAT_SECONDS or job_running():
            return False
        self.hand_back()
        return True

    def _do_job(self, code: str, timeout: float, check: bool = False) -> dict:
        limits.write_for_autocad()
        if not is_live():
            raise BridgeError(LIVE_HINT)
        glow.ensure_running()
        job = _Job(check)
        job.hand_over(code)
        job.wait(timeout)
        text = job.take_result()
        if not check:
            self._note_real_work()
        return _read_answer(text)

    def _note_real_work(self) -> None:
        self._worked_at = time.time()
        with contextlib.suppress(OSError):  # only the blue frame needs it, to stay a few seconds longer
            (folder.create() / "last-job.txt").write_text(f"{time.time()}\n", encoding="utf-8")

    # ---- health checks
    def health_check(self, timeout: float = 20) -> bool:
        """A tiny job: tells whether AutoCAD answers, and resets live mode's wait."""
        if not self._lock.acquire(blocking=False):
            return True  # a real step is running right now, which says the same
        try:
            self._do_job("T", timeout, check=True)
            self._last_check = time.time()
            return True
        except BridgeError:
            return False
        finally:
            self._lock.release()

    def keepalive_state(self) -> dict:
        last = self._last_check
        return {"health_checks": "on, every 30 s" if self._keepalive_on() else "off",
                "last_health_check_seconds_ago": None if last is None else round(time.time() - last)}

    def _keepalive_on(self) -> bool:
        return self._keepalive is not None and self._keepalive.is_alive()

    def _start_keepalive(self) -> None:
        if not self._keepalive_on():
            self._keepalive = threading.Thread(target=self._keep_alive, name="autocad-keepalive", daemon=True)
            self._keepalive.start()

    def _keep_alive(self) -> None:
        """Until Claude finished long ago, or AutoCAD is the user's again."""
        while True:
            time.sleep(KEEPALIVE_EVERY)
            if time.time() - self._last_step > limits.keepalive_max() or not is_live():
                return
            self.health_check()  # a failed check (a dialog open, say) is tried again next time
