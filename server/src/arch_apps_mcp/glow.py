"""The blue glow around the app Claude is working in, on Mac and Windows.

A small helper process (python -m arch_apps_mcp.glow) draws a pulsing light-blue frame around
the window of each app Claude is using right now (AutoCAD, Rhino, Revit, Illustrator, InDesign,
Photoshop), follows the window when it moves, and fades out when Claude is done with that app.
The frame lets every click through. It never touches the drawing.

Every frame has a small button at the top, "Claude is working in Rhino · Stop":
- AutoCAD on a Mac: it ends live mode at once (writes autocad/stop.txt, read by AutoCAD).
- Every other app: Claude's next call to that app is refused for a short while with a message
  telling Claude the user pressed Stop (stop-<app>.txt, checked by check_stop).

When the frame shows:
- AutoCAD on a Mac: while Claude runs a real step there, and a few seconds after. Never just
  because AutoCAD is connected.
- Everything else: while a call to the app is running (busy-<app>-*.txt, see working()) and for
  a few seconds after the last one (active-<app>.txt), so it bridges Claude's steps.

The server starts the helper when needed (ensure_running); it ends itself after two minutes
without work. A helper left over from another version is replaced, so an update takes effect at once.
Switch it off with ARCH_APPS_GLOW=false ("Blue frame while Claude works" setting).
"""
from __future__ import annotations

import atexit
import contextlib
import hashlib
import math
import os
import re
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

COLOR = (0.36, 0.78, 1.0)       # light blue, as RGB 0..1
COLOR_HEX = "#5CC7FF"
def _linger() -> float:
    try:
        return max(1.0, min(float(os.environ.get("ARCH_APPS_GLOW_LINGER", "8")), 120.0))
    except ValueError:
        return 8.0


LINGER = _linger()              # seconds the frame stays after Claude's last call (bridges thinking)
MAC_CHECK_BUSY_PREFIX = "job-check-"  # AutoCAD on a Mac: busy files of health checks (see autocad_mac)
BUSY_MAX = 10 * 60.0            # a busy marker without an owner older than this is left over
JOB_MAX = 15 * 60.0             # AutoCAD on a Mac: a job busy file older than this is left over
STOP_HOLD = 20.0                # seconds Claude's calls are refused after the user presses Stop
EXIT_AFTER = 120.0              # the helper ends after this long with nothing to show
ALIVE_FILE = "glow.alive"
WANT_FILE = "glow.want"         # which version of the helper should run; another one ends itself
BUILD = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]
BUTTON_W, BUTTON_H = 300, 28
_last_spawn = 0.0

# How to find each app's main window. Mac: the start of the app's name in the window list.
# Windows: the program file. Revit has no Mac version.
APPS: dict[str, dict] = {
    "autocad": {"label": "AutoCAD", "mac": ("autocad",), "mac_skip": ("plot style",), "win": ("acad.exe",)},
    "rhino": {"label": "Rhino", "mac": ("rhinoceros", "rhino "), "win": ("rhino.exe",)},
    "revit": {"label": "Revit", "mac": (), "win": ("revit.exe",)},
    "illustrator": {"label": "Illustrator", "mac": ("adobe illustrator",), "win": ("illustrator.exe",)},
    "indesign": {"label": "InDesign", "mac": ("adobe indesign",), "win": ("indesign.exe",)},
    "photoshop": {"label": "Photoshop", "mac": ("adobe photoshop",), "win": ("photoshop.exe",)},
}


def enabled() -> bool:
    return os.environ.get("ARCH_APPS_GLOW", "").strip().lower() not in ("0", "false", "no")


def platform() -> str | None:
    if sys.platform == "darwin":
        return "mac"
    if os.name == "nt":
        return "win"
    return None


def apps_for(plat: str) -> list[str]:
    return [k for k, v in APPS.items() if v[plat]]


def button_title(app: str) -> str:
    return f"Claude is working in {APPS[app]['label']}  ·  Stop"


def _folder() -> Path:
    from .core import settings
    return settings.home("glow")


def _age(path: Path, now: float) -> float:
    try:
        return now - path.stat().st_mtime
    except OSError:
        return float("inf")


def _touch(path: Path) -> None:
    try:
        path.write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass


def _mark(path: Path) -> None:
    """Like _touch, but records which server wrote the marker (its PID comes first)."""
    try:
        path.write_text(f"{os.getpid()} {time.time()}", encoding="utf-8")
    except OSError:
        pass


def pid_alive(pid: int) -> bool:
    """True while that process exists. No extra dependencies."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = wintypes.HANDLE
        k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ctypes.get_last_error() == 5  # access denied: it exists
        try:
            code = wintypes.DWORD()
            if not k.GetExitCodeProcess(h, ctypes.byref(code)):
                return True
            return code.value == 259  # STILL_ACTIVE
        finally:
            k.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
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


# ------------------------------------------------------------------ server side
def stop_message(app: str) -> str:
    label = APPS[app]["label"]
    return (f"The user pressed Stop on the blue frame around {label}. Stop working in {label} now: "
            f"say in one line that you stopped, and wait for the user before using {label} again.")


def check_stop(app: str) -> None:
    """Refuse Claude's call for a short while after the user pressed Stop on the frame."""
    from .core import errors, settings
    f = settings.HOME / "glow" / f"stop-{app}.txt"  # don't create the folder just to look
    if not f.exists():
        return
    if _age(f, time.time()) < STOP_HOLD:
        raise errors.BridgeError(stop_message(app))
    with contextlib.suppress(OSError):
        f.unlink()


@contextlib.contextmanager
def working(app: str):
    """Wrap one call to an app: the frame shows while it runs and for a few seconds after.
    Raises BridgeError (before the call) if the user just pressed Stop for this app."""
    check_stop(app)
    if platform() is None or not enabled():
        yield
        return
    install_cleanup()
    busy = None
    try:
        busy = _folder() / f"busy-{app}-{os.getpid()}-{uuid.uuid4().hex[:8]}.txt"
        _mark(busy)
        ensure_running()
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
    if platform() != "win":
        return
    check_stop(app)
    if not enabled():
        return
    install_cleanup()
    try:
        _mark(_folder() / f"active-{app}.txt")
    except OSError:
        return
    ensure_running()


_cleanup_installed = False


def end_all(include_busy: bool = True) -> None:
    """Claude is done (or the server is ending): drop this server's markers, so frames fade now.
    include_busy=False keeps the markers of calls still running (they clear when they end)."""
    from .core import settings
    g, me = settings.HOME / "glow", os.getpid()
    busy = list(g.glob(f"busy-*-{me}-*.txt")) if include_busy else []
    for f in busy + list(g.glob("active-*.txt")):
        if _owner(f) in (me, None):
            with contextlib.suppress(OSError):
                f.unlink()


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
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        prev = signal.getsignal(sig)

        if prev is signal.SIG_IGN:
            continue  # the server ignores this signal (e.g. SIGHUP under nohup): keep it that way

        def handler(s, fr, prev=prev):
            end_all()
            if callable(prev):
                prev(s, fr)
            else:
                raise SystemExit(128 + s)
        with contextlib.suppress(ValueError, OSError):  # not the main thread: atexit + PID check remain
            signal.signal(sig, handler)


def _helper_build(alive: Path) -> str:
    """The version that wrote glow.alive ("" for helpers from before versions were noted)."""
    try:
        return (alive.read_text(encoding="utf-8").split() + ["", ""])[1]
    except OSError:
        return ""


def retire_other() -> bool:
    """End a helper that another version of this extension left running: it follows that version's
    rules (up to 0.7.5 it showed the frame whenever AutoCAD was connected). True if there was one."""
    from .core import settings
    d = settings.HOME / "glow"
    alive = d / ALIVE_FILE
    if _age(alive, time.time()) >= 3.0:
        return False
    build = _helper_build(alive)
    if build == BUILD and enabled():
        return False
    try:
        (d / WANT_FILE).write_text(BUILD if enabled() else "none", encoding="utf-8")  # it ends by itself
        if not build:  # an old helper doesn't know this file
            if platform() != "mac":
                return False  # Windows: its rules are the same, and it ends after two quiet minutes
            subprocess.run(["pkill", "-f", "arch_apps_mcp[.]glow --home " + re.escape(str(settings.HOME)) + "$"],
                           capture_output=True, timeout=5)
        alive.unlink(missing_ok=True)
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def ensure_running() -> bool:
    """Start the helper if it isn't running. Never raises: the glow must not block any work."""
    global _last_spawn
    plat = platform()
    if plat is None or not enabled():
        return False
    try:
        d = _folder()
        retired = retire_other()
        now = time.time()
        if _age(d / ALIVE_FILE, now) < 3.0:
            return True
        if not retired and now - _last_spawn < 10.0:  # it is starting, or it failed recently: don't pile up
            return False
        _last_spawn = now
        (d / WANT_FILE).write_text(BUILD, encoding="utf-8")
        from .core import settings
        cmd = [sys.executable, "-m", "arch_apps_mcp.glow", "--home", str(settings.HOME)]
        kw: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                    "stderr": subprocess.DEVNULL, "close_fds": True}
        if plat == "win":
            kw["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # detached, own group, no console
        else:
            kw["start_new_session"] = True
        subprocess.Popen(cmd, **kw)
        return True
    except Exception:
        return False


# ------------------------------------------------------------------ helper: what to show
def job_over(job: Path, live: Path) -> bool:
    """AutoCAD on a Mac: is this busy file left over? AutoCAD does one thing at a time, so a
    heartbeat written after the job started means the job has ended, however it ended."""
    try:
        return live.stat().st_mtime > job.stat().st_mtime + 2.0
    except OSError:
        return not job.exists()


def should_show(home: Path, app: str, plat: str, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    if app == "autocad" and plat == "mac":
        # Only real work shows the frame: a real job running, or LINGER seconds after one ended.
        # Live mode's heartbeat alone and health checks (job-check-*.busy) don't.
        a = home / "autocad"
        if _age(a / "last-job.txt", now) < LINGER:
            return True
        real = [j for j in a.glob("job-*.busy") if not j.name.startswith(MAC_CHECK_BUSY_PREFIX)]
        return (a / "live.txt").exists() and any(
            _age(j, now) < JOB_MAX and not job_over(j, a / "live.txt") for j in real)
    g = home / "glow"
    if _age(g / f"stop-{app}.txt", now) < STOP_HOLD:
        return False
    act = g / f"active-{app}.txt"
    if _age(act, now) < LINGER and _owned_by_live(act):
        return True
    for f in g.glob(f"busy-{app}-*.txt"):
        if not _owned_by_live(f):
            with contextlib.suppress(OSError):
                f.unlink()  # the server that wrote it is gone
        elif _owner(f) is not None or _age(f, now) < BUSY_MAX:
            return True  # a running server's call shows however long it takes
    return False


def press_stop(home: Path, app: str, plat: str) -> None:
    """What the Stop button does."""
    d = home / ("autocad" if app == "autocad" and plat == "mac" else "glow")
    d.mkdir(parents=True, exist_ok=True)
    (d / ("stop.txt" if d.name == "autocad" else f"stop-{app}.txt")).write_text("button\n", encoding="utf-8")


BREATH_PERIOD = 5.0             # one calm breath every 5 s (a resting breath rate)
BREATH_LOW, BREATH_HIGH = 0.60, 1.0
FADE_IN, FADE_OUT = 0.6, 1.2    # seconds
LOST_GRACE = 1.5                # seconds a briefly missing window keeps its frame
FRAME_MS = 33


def _smoothstep(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return x * x * (3 - 2 * x)


def pulse(t: float) -> float:
    """Breathing brightness BREATH_LOW..BREATH_HIGH, one breath every BREATH_PERIOD s.
    Raised cosine shaped by smoothstep: starts low at t=0, lingers softly at the top and
    bottom, no sharp turn anywhere (like ambient light, never a flash)."""
    s = 0.5 - 0.5 * math.cos(2 * math.pi * (t % BREATH_PERIOD) / BREATH_PERIOD)
    return BREATH_LOW + (BREATH_HIGH - BREATH_LOW) * _smoothstep(s)


def fade(start: float, target: float, elapsed: float) -> float:
    """Frame visibility 0..1, `elapsed` s after it was sent from `start` toward `target`.
    In: ease-out cubic over FADE_IN. Out: smoothstep over FADE_OUT. The duration scales with
    the distance left, so a fade reversed halfway never jumps. Ends exactly on target."""
    dist = abs(target - start)
    if dist == 0:
        return target
    rising = target > start
    x = min(1.0, max(0.0, elapsed / ((FADE_IN if rising else FADE_OUT) * dist)))
    e = 1 - (1 - x) ** 3 if rising else _smoothstep(x)
    return start + (target - start) * e


class Envelope:
    """Show/hide state of one frame as a smooth level, driven by time (no GUI; testable)."""

    def __init__(self):
        self.start = self.target = self.since = 0.0

    def set(self, show: bool, now: float) -> None:
        tgt = 1.0 if show else 0.0
        if tgt != self.target:
            self.start, self.target, self.since = self.level(now), tgt, now

    def level(self, now: float) -> float:
        return fade(self.start, self.target, now - self.since)


def cocoa_frame(bounds: dict, screen_height: float, pad: float) -> tuple[float, float, float, float]:
    """Window bounds from the window list (top-left origin) as a Cocoa frame (bottom-left
    origin), grown by pad on every side for the glow."""
    x, y, w, h = bounds["X"], bounds["Y"], bounds["Width"], bounds["Height"]
    return (x - pad, screen_height - (y + h) - pad, w + 2 * pad, h + 2 * pad)


def edge_rects(left: int, top: int, right: int, bottom: int, t: int) -> list[tuple[int, int, int, int]]:
    """Four bars (x, y, width, height) just inside a window's edges, t pixels thick."""
    w, h = right - left, bottom - top
    return [(left, top, w, t), (left, bottom - t, w, t), (left, top, t, h), (right - t, top, t, h)]


def button_rect(left: int, top: int, right: int) -> tuple[int, int, int, int]:
    """The Stop button: centred near the top of the window (x, y, width, height, top-left origin)."""
    return (int((left + right) / 2 - BUTTON_W / 2), int(top + 6), BUTTON_W, BUTTON_H)


def pick_mac_window(windows: list[dict], app: str) -> tuple[int, dict] | None:
    """The app's main window (largest normal window) in a Quartz window list."""
    spec = APPS[app]
    best, area = None, 0.0
    for w in windows:
        owner = str(w.get("kCGWindowOwnerName", "")).lower()
        if not spec["mac"] or not owner.startswith(spec["mac"]):
            continue
        if any(s in owner for s in spec.get("mac_skip", ())) or int(w.get("kCGWindowLayer", 1)) != 0:
            continue
        b = w.get("kCGWindowBounds", {})
        a = float(b.get("Width", 0)) * float(b.get("Height", 0))
        if a > area:
            best, area = (int(w.get("kCGWindowNumber")), {k: float(b.get(k, 0)) for k in ("X", "Y", "Width", "Height")}), a
    return best


def app_for_exe(exe_path: str) -> str | None:
    name = os.path.basename(exe_path.replace("\\", "/")).lower()
    for k, v in APPS.items():
        if name in v["win"]:
            return k
    return None


class _Alive:
    """Tells the server the helper is running (glow.alive, touched every second)."""

    def __init__(self, d: Path):
        self.path, self.last = d / ALIVE_FILE, 0.0

    def touch(self, now: float) -> None:
        if now - self.last >= 1.0:
            self.last = now
            try:
                self.path.write_text(f"{now} {BUILD}", encoding="utf-8")
            except OSError:
                pass

    def replaced(self) -> bool:
        """Another version was started, or the frame was switched off: this helper should end."""
        try:
            return self.path.with_name(WANT_FILE).read_text(encoding="utf-8").strip() not in ("", BUILD)
        except OSError:
            return False


# ------------------------------------------------------------------ helper: Mac
def run_mac(home: Path) -> None:  # pragma: no cover  (draws on screen: checked by eye on a Mac)
    import objc  # noqa: F401  (pyobjc, installed on Mac)
    import Quartz
    from AppKit import (NSApplication, NSBezierPath, NSButton, NSColor, NSInsetRect, NSMakeRect,
                        NSObject, NSPanel, NSRunLoop, NSRunLoopCommonModes, NSScreen, NSTimer,
                        NSView, NSWindow)

    d = home / "glow"
    pad = 10.0
    apps = apps_for("mac")
    state = {"level": 1.0, "last_seen": time.time(), "refresh": 0.0, "t0": time.time()}
    frames: dict[str, dict] = {}
    alive = _Alive(d)
    behaviour = (1 << 0) | (1 << 4) | (1 << 6) | (1 << 8)  # all spaces, stationary, full-screen aux

    class GlowView(NSView):
        def isOpaque(self):
            return False

        def drawRect_(self, rect):
            NSColor.clearColor().set()
            NSBezierPath.fillRect_(rect)
            inner = NSInsetRect(self.bounds(), pad / 2 + 2, pad / 2 + 2)
            for width, alpha in ((13.0, 0.06), (8.0, 0.13), (4.0, 0.30), (1.5, 0.85)):  # soft halo
                NSColor.colorWithCalibratedRed_green_blue_alpha_(COLOR[0], COLOR[1], COLOR[2], alpha).set()
                path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(inner, 10.0, 10.0)
                path.setLineWidth_(width)
                path.stroke()

    class Controller(NSObject):
        def tick_(self, timer):
            try:
                tick()
            except Exception as e:  # keep the helper quiet; note what happened
                _log(home, f"tick: {e!r}")

        def stopClicked_(self, sender):
            app = apps[int(sender.tag())]
            try:
                press_stop(home, app, "mac")
                sender.setTitle_(f"Giving {APPS[app]['label']} back…")
            except OSError:
                pass

    nsapp = NSApplication.sharedApplication()
    nsapp.setActivationPolicy_(1)  # accessory: no Dock icon, never takes focus
    ctrl = Controller.alloc().init()

    def make_frame(app: str) -> dict:
        glow = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(NSMakeRect(0, 0, 100, 100), 0, 2, False)
        glow.setOpaque_(False)
        glow.setBackgroundColor_(NSColor.clearColor())
        glow.setHasShadow_(False)
        glow.setIgnoresMouseEvents_(True)
        glow.setReleasedWhenClosed_(False)
        glow.setCollectionBehavior_(behaviour)
        view = GlowView.alloc().initWithFrame_(NSMakeRect(0, 0, 100, 100))
        glow.setContentView_(view)
        panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, BUTTON_W, BUTTON_H), 1 << 7, 2, False)
        panel.setOpaque_(False)
        panel.setBackgroundColor_(NSColor.clearColor())
        panel.setHasShadow_(True)
        panel.setHidesOnDeactivate_(False)
        panel.setBecomesKeyOnlyIfNeeded_(True)
        panel.setReleasedWhenClosed_(False)
        panel.setCollectionBehavior_(behaviour)
        button = NSButton.alloc().initWithFrame_(NSMakeRect(0, 0, BUTTON_W, BUTTON_H))
        button.setBezelStyle_(1)
        button.setTitle_(button_title(app))
        button.setTag_(apps.index(app))
        button.setTarget_(ctrl)
        button.setAction_("stopClicked:")
        panel.setContentView_(button)
        return {"glow": glow, "view": view, "panel": panel, "button": button,
                "alpha": 0.0, "show": False, "win": None, "placed": -1.0, "env": Envelope(), "seen": 0.0}

    def tick():
        now = time.time()
        alive.touch(now)
        if now - state["refresh"] >= 0.25:
            state["refresh"] = now
            wanted = [a for a in apps if should_show(home, a, "mac", now)]
            if wanted:
                state["last_seen"] = now
                opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
                windows = list(Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or [])
            if alive.replaced() or (not wanted and now - state["last_seen"] > EXIT_AFTER):
                nsapp.terminate_(None)
                return
            for a in apps:
                f = frames.get(a)
                win = pick_mac_window(windows, a) if a in wanted else None
                if win is None and f is None:
                    continue
                f = f or frames.setdefault(a, make_frame(a))
                if f["show"] and win is None:
                    f["button"].setTitle_(button_title(a))
                if win is not None:
                    f["win"], f["seen"] = win, now  # keep the last place while fading out
                f["show"] = win is not None or (a in wanted and now - f["seen"] < LOST_GRACE)
                f["env"].set(f["show"], now)
        breath = pulse(now - state["t0"])
        screen_h = NSScreen.screens()[0].frame().size.height
        for f in frames.values():
            glow, panel = f["glow"], f["panel"]
            f["alpha"] = f["env"].level(now)
            if f["alpha"] <= 0.0:
                if glow.isVisible():
                    glow.orderOut_(None)
                    panel.orderOut_(None)
                continue
            if f["win"] and (f["placed"] != state["refresh"] or not glow.isVisible()):
                f["placed"] = state["refresh"]  # follow the window a few times a second
                wid, bounds = f["win"]
                x, y, w, h = cocoa_frame(bounds, screen_h, pad)
                glow.setFrame_display_(NSMakeRect(x, y, w, h), False)
                bx, by, bw, bh = button_rect(bounds["X"], bounds["Y"], bounds["X"] + bounds["Width"])
                panel.setFrame_display_(NSMakeRect(bx, screen_h - by - bh, bw, bh), False)
                if not glow.isVisible():
                    glow.orderFrontRegardless()
                    panel.orderFrontRegardless()
                glow.orderWindow_relativeTo_(1, wid)   # just above the app, under other apps' windows
                panel.orderWindow_relativeTo_(1, glow.windowNumber())
                f["view"].setNeedsDisplay_(True)
            glow.setAlphaValue_(f["alpha"] * breath)  # the breathing is the window alpha: no redraw
            panel.setAlphaValue_(f["alpha"])

    timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
        FRAME_MS / 1000, ctrl, "tick:", None, True)
    NSRunLoop.currentRunLoop().addTimer_forMode_(timer, NSRunLoopCommonModes)  # keeps going during drags
    nsapp.run()


# ------------------------------------------------------------------ helper: Windows
def run_win(home: Path) -> None:  # pragma: no cover  (draws on screen: checked by eye on Windows)
    import ctypes
    import tkinter as tk
    from ctypes import wintypes

    import win32gui
    import win32process

    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # real pixels, like the apps' windows
    except Exception:
        user32.SetProcessDPIAware()

    d = home / "glow"
    apps = apps_for("win")
    thickness = 6
    root = tk.Tk()
    root.withdraw()
    exe_of: dict[int, str] = {}
    frames: dict[str, dict] = {}
    ours: set[int] = set()

    def hwnd_of(w) -> int:
        w.update_idletasks()
        return user32.GetParent(w.winfo_id()) or w.winfo_id()

    def set_style(hwnd: int, extra: int) -> None:
        ex = user32.GetWindowLongW(hwnd, -20)
        user32.SetWindowLongW(hwnd, -20, ex | extra)

    def make_frame(app: str) -> dict:
        edges = []
        for _ in range(4):
            e = tk.Toplevel(root)
            e.overrideredirect(True)
            e.configure(bg=COLOR_HEX)
            e.withdraw()
            hwnd = hwnd_of(e)
            set_style(hwnd, 0x80000 | 0x20 | 0x80 | 0x08000000)  # layered, click-through, no taskbar, no focus
            edges.append((e, hwnd))
        b = tk.Toplevel(root)
        b.overrideredirect(True)
        b.withdraw()
        btn = tk.Button(b, text=button_title(app), bg="white", fg="#0B5C8A", activebackground=COLOR_HEX,
                        relief="flat", bd=0, highlightthickness=1, highlightbackground=COLOR_HEX,
                        font=("Segoe UI", 9), cursor="hand2")
        btn.pack(fill="both", expand=True)

        def clicked():
            try:
                press_stop(home, app, "win")
                btn.configure(text=f"Giving {APPS[app]['label']} back…")
            except OSError:
                pass
        btn.configure(command=clicked)
        bh = hwnd_of(b)
        set_style(bh, 0x80 | 0x08000000)  # no taskbar button, never takes focus (clicks still work)
        ours.update([h for _, h in edges] + [bh])
        return {"edges": edges, "bwin": b, "bhwnd": bh, "btn": btn, "win": None, "shown": False,
                "env": Envelope(), "seen": 0.0, "placed": None, "alpha": -1.0}

    def above_app(app_h: int) -> int:
        """The first window above the app that isn't one of ours (0: top of the order)."""
        w = user32.GetWindow(app_h, 3)  # GW_HWNDPREV
        while w and w in ours:
            w = user32.GetWindow(w, 3)
        return w or 0

    def place(f, rects) -> None:
        """Move our windows only when the app moved or something got between it and us:
        re-stacking every frame is what made the frame flicker."""
        h, _ = f["win"]
        mine = [hw for _, hw in f["edges"]] + [f["bhwnd"]]
        w, stacked = h, set()
        for _ in mine:
            w = user32.GetWindow(w, 3)
            if not w:
                break
            stacked.add(w)
        if f["placed"] == rects and stacked == set(mine):
            return
        prev = above_app(h)
        for hw, (x, y, w2, h2) in zip(mine, rects):
            user32.SetWindowPos(hw, prev, x, y, w2, h2, 0x0010)  # SWP_NOACTIVATE
        f["placed"] = rects

    def exe_name(pid: int) -> str:
        if pid not in exe_of:
            name = ""
            h = kernel32.OpenProcess(0x1000, False, pid)  # query limited information
            if h:
                try:
                    buf = ctypes.create_unicode_buffer(1024)
                    size = wintypes.DWORD(1024)
                    if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                        name = buf.value
                finally:
                    kernel32.CloseHandle(h)
            exe_of[pid] = name
        return exe_of[pid]

    def app_windows(wanted: list[str]) -> dict[str, tuple[int, tuple[int, int, int, int]]]:
        best: dict[str, tuple[int, tuple[int, int, int, int]]] = {}
        area: dict[str, int] = {}

        def cb(h, _):
            if not (win32gui.IsWindowVisible(h) and not win32gui.IsIconic(h) and not win32gui.GetParent(h)):
                return True
            if not win32gui.GetWindowText(h):
                return True
            app = app_for_exe(exe_name(win32process.GetWindowThreadProcessId(h)[1]))
            if app not in wanted:
                return True
            r = wintypes.RECT()
            if ctypes.windll.dwmapi.DwmGetWindowAttribute(h, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
                r.left, r.top, r.right, r.bottom = win32gui.GetWindowRect(h)
            a = (r.right - r.left) * (r.bottom - r.top)
            if a > area.get(app, 0):
                best[app], area[app] = (h, (r.left, r.top, r.right, r.bottom)), a
            return True
        win32gui.EnumWindows(cb, None)
        return best

    state = {"last_seen": time.time(), "refresh": 0.0, "t0": time.time()}
    alive = _Alive(d)

    def tick():
        now = time.time()
        alive.touch(now)
        try:
            if now - state["refresh"] >= 0.25:
                state["refresh"] = now
                wanted = [a for a in apps if should_show(home, a, "win", now)]
                found = app_windows(wanted) if wanted else {}
                if wanted:
                    state["last_seen"] = now
                if alive.replaced() or (not wanted and now - state["last_seen"] > EXIT_AFTER):
                    root.destroy()
                    return
                for a in apps:
                    if a in found and a not in frames:
                        frames[a] = make_frame(a)
                    f = frames.get(a)
                    if f is None:
                        continue
                    if a in found:
                        if f["env"].target == 0.0:
                            f["btn"].configure(text=button_title(a))
                        f["win"], f["seen"] = found[a], now  # keep the last place while fading out
                    f["env"].set(a in found or (a in wanted and now - f["seen"] < LOST_GRACE), now)
            breath = pulse(now - state["t0"])
            for f in frames.values():
                env = f["env"].level(now)
                if env <= 0.0 or not f["win"]:
                    hide(f)
                    continue
                _, (l, t, r, b) = f["win"]
                rects = edge_rects(l, t, r, b, thickness) + [button_rect(l, t, r)]
                place(f, rects)
                alpha = round(min(env * breath, 0.98), 3)  # Tk drops the layered style at exactly 1.0
                if alpha != f["alpha"]:
                    for e, _ in f["edges"]:
                        e.attributes("-alpha", alpha)
                    f["bwin"].attributes("-alpha", round(min(env, 0.98), 3))  # the button doesn't breathe
                    f["alpha"] = alpha
                if not f["shown"]:
                    for e, _ in f["edges"]:
                        e.deiconify()
                    f["bwin"].deiconify()
                    f["shown"], f["placed"] = True, None  # place again: deiconify restores Tk's geometry
                    place(f, rects)
        except Exception as ex:
            _log(home, f"tick: {ex!r}")
            for f in frames.values():  # fail closed: never leave a stale frame up
                f["win"] = None
                f["env"].set(False, now)
                with contextlib.suppress(Exception):
                    hide(f)
        root.after(FRAME_MS, tick)

    def hide(f) -> None:
        if f["shown"]:
            for e, _ in f["edges"]:
                e.withdraw()
            f["bwin"].withdraw()
            f["shown"], f["placed"], f["alpha"] = False, None, -1.0

    root.after(FRAME_MS, tick)
    root.mainloop()


# ------------------------------------------------------------------ helper entry point
def _log(home: Path, msg: str) -> None:
    try:
        with open(home / "logs" / "glow.log", "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    home = Path(argv[argv.index("--home") + 1]) if "--home" in argv else Path.home() / "ArchApps"
    for sub in ("glow", "autocad", "logs"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    plat = platform()
    try:
        if plat == "mac":
            run_mac(home)
        elif plat == "win":
            run_win(home)
    except Exception as e:
        _log(home, f"glow stopped: {e!r}")
        return 1
    finally:
        try:
            (home / "glow" / ALIVE_FILE).unlink()
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
