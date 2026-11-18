"""The blue glow around AutoCAD while Claude works in it, on Mac and Windows.

A small helper process (python -m arch_apps_mcp.glow) draws a pulsing light-blue frame around
the AutoCAD window, follows it when it moves, and fades out when Claude hands AutoCAD back.
The frame lets every click through. It never touches the drawing.

- Mac: shows while live mode is on (live.txt heartbeat, or a job running). A small button
  at the top of the window, "Claude is working · Stop", gives AutoCAD back at once
  (it writes stop.txt), so there is always a way out, whatever Esc does.
- Windows: Claude controls AutoCAD directly, so the frame shows while Claude has used
  AutoCAD in the last few seconds (active.txt, touched on every AutoCAD call).

The server starts the helper when needed (ensure_running); it ends itself after two minutes
without work. Switch it off with ARCH_APPS_GLOW=false ("Blue frame around AutoCAD" setting).
"""
from __future__ import annotations

import math
import os
import subprocess
import sys
import time
from pathlib import Path

COLOR = (0.36, 0.78, 1.0)       # light blue, as RGB 0..1
COLOR_HEX = "#5CC7FF"
SHOW_FOR = {"mac": 3.0, "win": 8.0}  # seconds after the last sign of Claude's work
EXIT_AFTER = 120.0                   # the helper ends after this long with nothing to show
ALIVE_FILE = "glow.alive"
_last_spawn = 0.0


def enabled() -> bool:
    return os.environ.get("ARCH_APPS_GLOW", "").strip().lower() not in ("0", "false", "no")


def platform() -> str | None:
    if sys.platform == "darwin":
        return "mac"
    if os.name == "nt":
        return "win"
    return None


def _folder() -> Path:
    from . import util
    return util.home("autocad")


def _age(path: Path, now: float) -> float:
    try:
        return now - path.stat().st_mtime
    except OSError:
        return float("inf")


# ------------------------------------------------------------------ server side
def mark_active() -> None:
    """Windows: Claude is using AutoCAD now (called on every AutoCAD call)."""
    if platform() != "win" or not enabled():
        return
    try:
        (_folder() / "active.txt").write_text(str(time.time()), encoding="utf-8")
    except OSError:
        return
    ensure_running()


def ensure_running() -> bool:
    """Start the helper if it isn't running. Never raises: the glow must not block any work."""
    global _last_spawn
    plat = platform()
    if plat is None or not enabled():
        return False
    try:
        d = _folder()
        now = time.time()
        if _age(d / ALIVE_FILE, now) < 3.0:
            return True
        if now - _last_spawn < 10.0:  # it is starting, or it failed recently: don't pile up
            return False
        _last_spawn = now
        from . import util
        cmd = [sys.executable, "-m", "arch_apps_mcp.glow", "--home", str(util.HOME)]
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
def should_show(d: Path, plat: str, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    if plat == "mac":
        return _age(d / "live.txt", now) < SHOW_FOR["mac"] or any(d.glob("job-*.busy"))
    return _age(d / "active.txt", now) < SHOW_FOR["win"]


def pulse(t: float) -> float:
    """Brightness 0.35..1.0, one slow breath every 1.4 s."""
    return 0.35 + 0.65 * (0.5 + 0.5 * math.sin(t * 2 * math.pi / 1.4))


def cocoa_frame(bounds: dict, screen_height: float, pad: float) -> tuple[float, float, float, float]:
    """Window bounds from the window list (top-left origin) as a Cocoa frame (bottom-left
    origin), grown by pad on every side for the glow."""
    x, y, w, h = bounds["X"], bounds["Y"], bounds["Width"], bounds["Height"]
    return (x - pad, screen_height - (y + h) - pad, w + 2 * pad, h + 2 * pad)


def edge_rects(left: int, top: int, right: int, bottom: int, t: int) -> list[tuple[int, int, int, int]]:
    """Four bars (x, y, width, height) just inside a window's edges, t pixels thick."""
    w, h = right - left, bottom - top
    return [(left, top, w, t), (left, bottom - t, w, t), (left, top, t, h), (right - t, top, t, h)]


class _Alive:
    """Tells the server the helper is running (glow.alive, touched every second)."""

    def __init__(self, d: Path):
        self.path, self.last = d / ALIVE_FILE, 0.0

    def touch(self, now: float) -> None:
        if now - self.last >= 1.0:
            self.last = now
            try:
                self.path.write_text(str(now), encoding="utf-8")
            except OSError:
                pass


# ------------------------------------------------------------------ helper: Mac
def run_mac(d: Path) -> None:
    import objc  # noqa: F401  (pyobjc, installed on Mac)
    from AppKit import (NSApplication, NSBezierPath, NSButton, NSColor, NSInsetRect, NSMakeRect,
                        NSObject, NSPanel, NSScreen, NSTimer, NSView, NSWindow)

    from . import autocad_mac

    pad = 10.0
    state = {"level": 1.0, "alpha": 0.0, "last_seen": time.time(), "refresh": 0.0,
             "show": False, "win": None, "t0": time.time(), "placed": -1.0}
    alive = _Alive(d)

    class GlowView(NSView):
        def isOpaque(self):
            return False

        def drawRect_(self, rect):
            NSColor.clearColor().set()
            NSBezierPath.fillRect_(rect)
            inner = NSInsetRect(self.bounds(), pad / 2 + 2, pad / 2 + 2)
            for width, alpha in ((12.0, 0.10), (7.0, 0.22), (3.0, 0.95)):
                NSColor.colorWithCalibratedRed_green_blue_alpha_(
                    COLOR[0], COLOR[1], COLOR[2], alpha * state["level"]).set()
                path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(inner, 10.0, 10.0)
                path.setLineWidth_(width)
                path.stroke()

    class Controller(NSObject):
        def tick_(self, timer):
            try:
                tick()
            except Exception as e:  # keep the helper quiet; note what happened
                _log(d, f"tick: {e!r}")

        def stopClicked_(self, sender):
            try:
                (d / "stop.txt").write_text("button\n", encoding="utf-8")
                sender.setTitle_("Giving AutoCAD back…")
            except OSError:
                pass

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(1)  # accessory: no Dock icon, never takes focus

    glow = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(NSMakeRect(0, 0, 100, 100), 0, 2, False)
    glow.setOpaque_(False)
    glow.setBackgroundColor_(NSColor.clearColor())
    glow.setHasShadow_(False)
    glow.setIgnoresMouseEvents_(True)
    glow.setReleasedWhenClosed_(False)
    glow.setCollectionBehavior_((1 << 0) | (1 << 4) | (1 << 6) | (1 << 8))
    view = GlowView.alloc().initWithFrame_(NSMakeRect(0, 0, 100, 100))
    glow.setContentView_(view)

    ctrl = Controller.alloc().init()
    panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(NSMakeRect(0, 0, 290, 28), 1 << 7, 2, False)
    panel.setOpaque_(False)
    panel.setBackgroundColor_(NSColor.clearColor())
    panel.setHasShadow_(True)
    panel.setHidesOnDeactivate_(False)
    panel.setBecomesKeyOnlyIfNeeded_(True)
    panel.setReleasedWhenClosed_(False)
    panel.setCollectionBehavior_((1 << 0) | (1 << 4) | (1 << 6) | (1 << 8))
    button = NSButton.alloc().initWithFrame_(NSMakeRect(0, 0, 290, 28))
    button.setBezelStyle_(1)
    button.setTitle_("Claude is working in AutoCAD  ·  Stop")
    button.setTarget_(ctrl)
    button.setAction_("stopClicked:")
    panel.setContentView_(button)

    def tick():
        now = time.time()
        alive.touch(now)
        if now - state["refresh"] >= 0.25:
            state["refresh"] = now
            show = should_show(d, "mac", now)
            state["win"] = autocad_mac.autocad_window() if show else None
            if show:
                state["last_seen"] = now
            elif state["show"]:
                button.setTitle_("Claude is working in AutoCAD  ·  Stop")
            state["show"] = show and state["win"] is not None
            if not show and now - state["last_seen"] > EXIT_AFTER:
                app.terminate_(None)
                return
        target = 1.0 if state["show"] else 0.0
        step = (1 / 30) / 0.4  # fade in or out over 0.4 s
        state["alpha"] = max(0.0, min(1.0, state["alpha"] + (step if target > state["alpha"] else -step)))
        if state["alpha"] <= 0.0:
            if glow.isVisible():
                glow.orderOut_(None)
                panel.orderOut_(None)
            return
        if state["win"] and (state["placed"] != state["refresh"] or not glow.isVisible()):
            state["placed"] = state["refresh"]  # follow the window a few times a second
            wid, bounds = state["win"]
            screen_h = NSScreen.screens()[0].frame().size.height
            x, y, w, h = cocoa_frame(bounds, screen_h, pad)
            glow.setFrame_display_(NSMakeRect(x, y, w, h), False)
            px = bounds["X"] + bounds["Width"] / 2 - 145
            py = screen_h - bounds["Y"] - 6 - 28
            panel.setFrame_display_(NSMakeRect(px, py, 290, 28), False)
            if not glow.isVisible():
                glow.orderFrontRegardless()
                panel.orderFrontRegardless()
            glow.orderWindow_relativeTo_(1, wid)   # just above AutoCAD, under other apps' windows
            panel.orderWindow_relativeTo_(1, glow.windowNumber())
        state["level"] = pulse(now - state["t0"])
        glow.setAlphaValue_(state["alpha"])
        panel.setAlphaValue_(state["alpha"])
        view.setNeedsDisplay_(True)

    NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(1 / 30, ctrl, "tick:", None, True)
    app.run()


# ------------------------------------------------------------------ helper: Windows
def run_win(d: Path) -> None:
    import ctypes
    import tkinter as tk
    from ctypes import wintypes

    import win32gui

    user32 = ctypes.windll.user32
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # real pixels, like AutoCAD's window
    except Exception:
        user32.SetProcessDPIAware()

    thickness = 6
    root = tk.Tk()
    root.withdraw()
    edges = []
    for _ in range(4):
        e = tk.Toplevel(root)
        e.overrideredirect(True)
        e.configure(bg=COLOR_HEX)
        e.withdraw()
        e.update_idletasks()
        hwnd = user32.GetParent(e.winfo_id()) or e.winfo_id()
        ex = user32.GetWindowLongW(hwnd, -20)
        # layered + click-through + no taskbar button + never takes focus
        user32.SetWindowLongW(hwnd, -20, ex | 0x80000 | 0x20 | 0x80 | 0x08000000)
        edges.append((e, hwnd))

    def acad_window():
        found = []

        def cb(h, _):
            if win32gui.IsWindowVisible(h) and not win32gui.IsIconic(h) and not win32gui.GetParent(h):
                if "autodesk autocad" in win32gui.GetWindowText(h).lower():
                    found.append(h)
            return True
        win32gui.EnumWindows(cb, None)
        best, area = None, 0
        for h in found:
            r = wintypes.RECT()
            if ctypes.windll.dwmapi.DwmGetWindowAttribute(h, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
                r.left, r.top, r.right, r.bottom = win32gui.GetWindowRect(h)
            a = (r.right - r.left) * (r.bottom - r.top)
            if a > area:
                best, area = (h, (r.left, r.top, r.right, r.bottom)), a
        return best

    state = {"last_seen": time.time(), "refresh": 0.0, "win": None, "shown": False, "t0": time.time()}
    alive = _Alive(d)

    def tick():
        now = time.time()
        alive.touch(now)
        try:
            if now - state["refresh"] >= 0.25:
                state["refresh"] = now
                show = should_show(d, "win", now)
                state["win"] = acad_window() if show else None
                if show:
                    state["last_seen"] = now
                elif now - state["last_seen"] > EXIT_AFTER:
                    root.destroy()
                    return
            if state["win"]:
                h, (l, t, r, b) = state["win"]
                prev = user32.GetWindow(h, 3)  # the window just above AutoCAD
                for (e, hwnd), (x, y, w, hh) in zip(edges, edge_rects(l, t, r, b, thickness)):
                    if not state["shown"]:
                        e.deiconify()
                    user32.SetWindowPos(hwnd, prev or 0, x, y, w, hh, 0x0010 | 0x0040)
                    e.attributes("-alpha", 0.25 + 0.7 * pulse(now - state["t0"]))
                state["shown"] = True
            elif state["shown"]:
                for e, _ in edges:
                    e.withdraw()
                state["shown"] = False
        except Exception as ex:
            _log(d, f"tick: {ex!r}")
        root.after(33, tick)

    root.after(33, tick)
    root.mainloop()


# ------------------------------------------------------------------ helper entry point
def _log(d: Path, msg: str) -> None:
    try:
        with open(d.parent / "logs" / "glow.log", "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    home = Path(argv[argv.index("--home") + 1]) if "--home" in argv else Path.home() / "ArchApps"
    d = home / "autocad"
    d.mkdir(parents=True, exist_ok=True)
    (home / "logs").mkdir(parents=True, exist_ok=True)
    plat = platform()
    try:
        if plat == "mac":
            run_mac(d)
        elif plat == "win":
            run_win(d)
    except Exception as e:
        _log(d, f"glow stopped: {e!r}")
        return 1
    finally:
        try:
            (d / ALIVE_FILE).unlink()
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
