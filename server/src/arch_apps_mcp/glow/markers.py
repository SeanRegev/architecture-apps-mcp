"""The small files that say which app Claude is working in, and what they mean for the frame.

In ArchApps/glow: busy-<app>-<pid>-<id>.txt (a call is running), active-<app>.txt (the last call just
ended) and stop-<app>.txt (the user pressed Stop). AutoCAD on a Mac writes its own files in
ArchApps/autocad. Older helpers and AutoCAD's own script read these too: keep names and formats.
"""
from __future__ import annotations

import atexit
import contextlib
import os
import signal
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

from ..core import system
from . import apps, helper_process
from .files import FOLDER, age, folder, folder_path


def _linger() -> float:
    try:
        return max(1.0, min(float(os.environ.get("ARCH_APPS_GLOW_LINGER", "8")), 120.0))
    except ValueError:
        return 8.0


LINGER = _linger()              # seconds the frame stays after Claude's last call (bridges thinking)
MAC_CHECK_BUSY_PREFIX = "job-check-"  # AutoCAD on a Mac: busy files of health checks (see connectors/autocad/mac)
BUSY_MAX = 10 * 60.0            # a busy marker without an owner older than this is left over
JOB_MAX = 15 * 60.0             # AutoCAD on a Mac: a job busy file older than this is left over
STOP_HOLD = 20.0                # seconds Claude's calls are refused after the user presses Stop

_cleanup_installed = False


# ------------------------------------------------------------------ who wrote a marker
def _mark(path: Path) -> None:
    """Write a marker that says which server it belongs to (its PID comes first)."""
    with contextlib.suppress(OSError):  # no marker only means no frame
        path.write_text(f"{os.getpid()} {time.time()}", encoding="utf-8")


def _windows_pid_alive(pid: int) -> bool:
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ctypes.get_last_error() == 5  # access denied: it exists
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def pid_alive(pid: int) -> bool:
    """True while that process exists. No extra dependencies."""
    if pid <= 0:
        return False
    if system.is_windows():
        return _windows_pid_alive(pid)
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _owner(path: Path) -> int | None:
    """PID that wrote a marker: from busy-<app>-<pid>-<id>.txt, or the file's first word."""
    parts = path.stem.split("-")
    if parts[0] == "busy" and len(parts) >= 4 and parts[2].isdigit():
        return int(parts[2])
    try:
        first = path.read_text(encoding="utf-8").split()[0]
    except (OSError, IndexError):
        return None
    return int(first) if first.isdigit() else None


def _owned_by_live(path: Path) -> bool:
    """False when the server that wrote the marker is gone (old markers without a PID: True)."""
    pid = _owner(path)
    return pid is None or pid_alive(pid)


# ------------------------------------------------------------------ server side: Claude works
def stop_message(app: str) -> str:
    label = apps.APPS[app].label
    return (f"The user pressed Stop on the blue frame around {label}. Stop working in {label} now: "
            f"say in one line that you stopped, and wait for the user before using {label} again.")


def check_stop(app: str) -> None:
    """Refuse Claude's call for a short while after the user pressed Stop on the frame."""
    stop = folder_path() / f"stop-{app}.txt"
    if not stop.exists():
        return
    if age(stop, time.time()) < STOP_HOLD:
        from ..core.errors import BridgeError  # loads all of mcp, which the helper must start without
        raise BridgeError(stop_message(app))
    with contextlib.suppress(OSError):
        stop.unlink()


@contextlib.contextmanager
def working(app: str) -> Iterator[None]:
    """Wrap one call to an app: the frame shows while it runs and for a few seconds after.
    Raises BridgeError (before the call) if the user just pressed Stop for this app."""
    check_stop(app)
    if apps.platform() is None or not helper_process.enabled():
        yield
        return
    install_cleanup()
    busy = None
    try:
        busy = folder() / f"busy-{app}-{os.getpid()}-{uuid.uuid4().hex[:8]}.txt"
        _mark(busy)
        helper_process.ensure_running()
    except OSError:
        busy = None
    try:
        yield
    finally:
        if busy is not None:
            with contextlib.suppress(OSError):
                busy.unlink()
            _mark(busy.parent / f"active-{app}.txt")  # a short linger, then the frame fades


def mark_active(app: str = "autocad") -> None:
    """Windows AutoCAD: Claude is using AutoCAD now (called on every AutoCAD call).
    Raises BridgeError if the user just pressed Stop."""
    if apps.platform() != "win":
        return
    check_stop(app)
    if not helper_process.enabled():
        return
    install_cleanup()
    try:
        _mark(folder() / f"active-{app}.txt")
    except OSError:
        return
    helper_process.ensure_running()


# ------------------------------------------------------------------ server side: Claude is done
def end_all(include_busy: bool = True) -> None:
    """Claude is done (or the server is ending): drop this server's markers, so frames fade now.
    include_busy=False keeps the markers of calls still running (they clear when they end)."""
    glow_folder, me = folder_path(), os.getpid()
    busy = list(glow_folder.glob(f"busy-*-{me}-*.txt")) if include_busy else []
    for marker in busy + list(glow_folder.glob("active-*.txt")):
        if _owner(marker) in (me, None):
            with contextlib.suppress(OSError):
                marker.unlink()


def install_cleanup() -> None:
    """Clear this server's markers when it ends: at exit, and on SIGTERM/SIGBREAK/SIGHUP when
    called from the main thread. A server that is killed outright is caught by the helper's
    PID check instead."""
    global _cleanup_installed
    if _cleanup_installed:
        return
    _cleanup_installed = True
    atexit.register(end_all)
    for name in ("SIGTERM", "SIGBREAK", "SIGHUP"):
        sig = getattr(signal, name, None)  # not every computer has all three
        if sig is not None:
            _clean_up_on(sig)


def _clean_up_on(sig: signal.Signals) -> None:
    """Clear the markers on this signal, then do what would have happened without us."""
    previous = signal.getsignal(sig)
    if previous is signal.SIG_IGN:
        return  # the server ignores this signal (e.g. SIGHUP under nohup): keep it that way

    def handler(signum, frame):
        end_all()
        if not callable(previous):
            raise SystemExit(128 + signum)
        previous(signum, frame)

    with contextlib.suppress(ValueError, OSError):  # not the main thread: atexit + PID check remain
        signal.signal(sig, handler)


# ------------------------------------------------------------------ helper side: what to show
def job_over(job: Path, live: Path) -> bool:
    """AutoCAD on a Mac: is this busy file left over? AutoCAD does one thing at a time, so a
    heartbeat written after the job started means the job has ended, however it ended."""
    try:
        return live.stat().st_mtime > job.stat().st_mtime + 2.0
    except OSError:
        return not job.exists()


def should_show(home: Path, app: str, plat: apps.Platform, now: float | None = None) -> bool:
    """Should this app have a frame right now?"""
    now = time.time() if now is None else now
    live_folder = apps.live_folder(app, plat)
    if live_folder:
        return _live_app_works(home / live_folder, now)
    return _claude_works(home / FOLDER, app, now)


def _live_app_works(live_folder: Path, now: float) -> bool:
    """Only real work shows the frame: a real job running, or LINGER seconds after one ended.
    Live mode's heartbeat alone and health checks (job-check-*.busy) don't."""
    if age(live_folder / "last-job.txt", now) < LINGER:
        return True
    heartbeat = live_folder / "live.txt"
    real = [j for j in live_folder.glob("job-*.busy") if not j.name.startswith(MAC_CHECK_BUSY_PREFIX)]
    return heartbeat.exists() and any(age(j, now) < JOB_MAX and not job_over(j, heartbeat) for j in real)


def _claude_works(glow_folder: Path, app: str, now: float) -> bool:
    """A call to the app is running or just ended, and the user didn't press Stop."""
    if age(glow_folder / f"stop-{app}.txt", now) < STOP_HOLD:
        return False
    active = glow_folder / f"active-{app}.txt"
    if age(active, now) < LINGER and _owned_by_live(active):
        return True
    for busy in glow_folder.glob(f"busy-{app}-*.txt"):
        if not _owned_by_live(busy):
            with contextlib.suppress(OSError):
                busy.unlink()  # the server that wrote it is gone
        elif _owner(busy) is not None or age(busy, now) < BUSY_MAX:
            return True  # a running server's call shows however long it takes
    return False


def press_stop(home: Path, app: str, plat: apps.Platform) -> None:
    """What the Stop button does."""
    live_folder = apps.live_folder(app, plat)
    stop = home / live_folder / "stop.txt" if live_folder else home / FOLDER / f"stop-{app}.txt"
    stop.parent.mkdir(parents=True, exist_ok=True)
    stop.write_text("button\n", encoding="utf-8")
