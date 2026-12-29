"""Draws the frames on Windows: four thin click-through bars and a button per app, with Tk.

Imported by the helper on Windows only. Checked by eye, so it is left out of the coverage number.
"""
from __future__ import annotations

import contextlib
import ctypes
import time
import tkinter as tk
from ctypes import wintypes
from pathlib import Path

import win32gui
import win32process

from .animation import EXIT_AFTER, FRAME_MS, LOOK_EVERY, LOST_GRACE, Envelope, pulse
from .apps import app_for_exe, apps_for, button_title, stopped_title
from .files import FOLDER, log
from .helper_process import AliveFile
from .layout import COLOR_HEX, Rect, button_rect, edge_rects
from .markers import press_stop, should_show

user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32

THICKNESS = 6
MOST_VISIBLE = 0.98             # Tk drops the layered style at exactly 1.0

GWL_EXSTYLE = -20
WS_EX_LAYERED, WS_EX_TRANSPARENT = 0x80000, 0x20
WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x80, 0x08000000
GW_HWNDPREV = 3
SWP_NOACTIVATE = 0x0010
DWMWA_EXTENDED_FRAME_BOUNDS = 9
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

AppPlace = tuple[int, Rect]     # an app's window and its left, top, right, bottom


# ------------------------------------------------------------------ our own windows
def _handle(window: tk.Toplevel) -> int:
    window.update_idletasks()
    return user32.GetParent(window.winfo_id()) or window.winfo_id()


def _add_style(hwnd: int, extra: int) -> None:
    style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | extra)


def _above_app(app_window: int, ours: set[int]) -> int:
    """The first window above the app that isn't one of ours (0: top of the order)."""
    w = user32.GetWindow(app_window, GW_HWNDPREV)
    while w and w in ours:
        w = user32.GetWindow(w, GW_HWNDPREV)
    return w or 0


def _directly_above(app_window: int, count: int) -> set[int]:
    """The windows right above the app, at most `count`."""
    w, above = app_window, set()
    for _ in range(count):
        w = user32.GetWindow(w, GW_HWNDPREV)
        if not w:
            break
        above.add(w)
    return above


class _Frame:
    """The blue frame and Stop button around one app."""

    def __init__(self, root: tk.Tk, app: str, home: Path):
        self.app, self.home = app, home
        self.edges = [self._make_edge(root) for _ in range(4)]
        self.button_window, self.button = self._make_button(root)
        self.handles = [_handle(w) for w in (*self.edges, self.button_window)]
        for hwnd in self.handles[:4]:  # layered, click-through, no taskbar, no focus
            _add_style(hwnd, WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
        # no taskbar button, never takes focus (clicks still work)
        _add_style(self.handles[4], WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
        self.envelope = Envelope()
        self.window: AppPlace | None = None
        self.seen = 0.0
        self.shown = False
        self.placed: list[Rect] | None = None
        self.alpha = -1.0

    @staticmethod
    def _make_edge(root: tk.Tk) -> tk.Toplevel:
        edge = tk.Toplevel(root)
        edge.overrideredirect(True)
        edge.configure(bg=COLOR_HEX)
        edge.withdraw()
        return edge

    def _make_button(self, root: tk.Tk) -> tuple[tk.Toplevel, tk.Button]:
        window = tk.Toplevel(root)
        window.overrideredirect(True)
        window.withdraw()
        button = tk.Button(window, text=button_title(self.app), bg="white", fg="#0B5C8A",
                           activebackground=COLOR_HEX, relief="flat", bd=0, highlightthickness=1,
                           highlightbackground=COLOR_HEX, font=("Segoe UI", 9), cursor="hand2",
                           command=self._stop_clicked)
        button.pack(fill="both", expand=True)
        return window, button

    def _stop_clicked(self) -> None:
        with contextlib.suppress(OSError):  # the title stays, so the user can press again
            press_stop(self.home, self.app, "win")
            self.button.configure(text=stopped_title(self.app))

    def follow(self, window: AppPlace | None, wanted: bool, now: float) -> None:
        """Note where the app is now. A window that is briefly gone keeps its frame for a moment."""
        if window is not None:
            if self.envelope.target == 0.0:
                self.button.configure(text=button_title(self.app))
            self.window, self.seen = window, now  # keep the last place while fading out
        self.envelope.set(window is not None or (wanted and now - self.seen < LOST_GRACE), now)

    def draw(self, breath: float, now: float, ours: set[int]) -> None:
        level = self.envelope.level(now)
        if level <= 0.0 or not self.window:
            self.hide()
            return
        app_window, (left, top, right, bottom) = self.window
        rects = [*edge_rects(left, top, right, bottom, THICKNESS), button_rect(left, top, right)]
        self._place(app_window, rects, ours)
        self._set_alpha(level, breath)
        if not self.shown:
            for w in (*self.edges, self.button_window):
                w.deiconify()
            self.shown, self.placed = True, None  # place again: deiconify restores Tk's geometry
            self._place(app_window, rects, ours)

    def _place(self, app_window: int, rects: list[Rect], ours: set[int]) -> None:
        """Move our windows only when the app moved or something got between it and us:
        re-stacking every frame is what made the frame flicker."""
        if self.placed == rects and _directly_above(app_window, len(self.handles)) == set(self.handles):
            return
        above = _above_app(app_window, ours)
        for hwnd, (x, y, w, h) in zip(self.handles, rects, strict=True):
            user32.SetWindowPos(hwnd, above, x, y, w, h, SWP_NOACTIVATE)
        self.placed = rects

    def _set_alpha(self, level: float, breath: float) -> None:
        alpha = round(min(level * breath, MOST_VISIBLE), 3)
        if alpha == self.alpha:
            return
        for edge in self.edges:
            edge.attributes("-alpha", alpha)
        self.button_window.attributes("-alpha", round(min(level, MOST_VISIBLE), 3))  # doesn't breathe
        self.alpha = alpha

    def hide(self) -> None:
        if self.shown:
            for w in (*self.edges, self.button_window):
                w.withdraw()
            self.shown, self.placed, self.alpha = False, None, -1.0

    def drop(self, now: float) -> None:
        """Something went wrong: never leave a stale frame up."""
        self.window = None
        self.envelope.set(False, now)
        with contextlib.suppress(Exception):  # the problem itself is already in the log
            self.hide()


# ------------------------------------------------------------------ the apps' windows
class _AppFinder:
    """Finds the main window of each app, remembering which program each process is."""

    def __init__(self) -> None:
        self._exe_of: dict[int, str] = {}

    def find(self, wanted: list[str]) -> dict[str, AppPlace]:
        """The largest normal window of every wanted app that has one."""
        best: dict[str, AppPlace] = {}
        best_area: dict[str, int] = {}

        def look(hwnd: int, _) -> bool:
            app = self._app_of(hwnd)
            if app in wanted:
                left, top, right, bottom = self._bounds(hwnd)
                area = (right - left) * (bottom - top)
                if area > best_area.get(app, 0):
                    best[app], best_area[app] = (hwnd, (left, top, right, bottom)), area
            return True  # go on to the next window

        win32gui.EnumWindows(look, None)
        return best

    def _app_of(self, hwnd: int) -> str | None:
        """The app a visible main window belongs to."""
        if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd) or win32gui.GetParent(hwnd):
            return None
        if not win32gui.GetWindowText(hwnd):
            return None
        return app_for_exe(self._exe(win32process.GetWindowThreadProcessId(hwnd)[1]))

    @staticmethod
    def _bounds(hwnd: int) -> Rect:
        """What the user sees of the window: without the invisible border Windows adds."""
        r = wintypes.RECT()
        if ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(r),
                                                      ctypes.sizeof(r)) != 0:
            return win32gui.GetWindowRect(hwnd)
        return (r.left, r.top, r.right, r.bottom)

    def _exe(self, pid: int) -> str:
        if pid not in self._exe_of:
            self._exe_of[pid] = self._ask_exe(pid)
        return self._exe_of[pid]

    @staticmethod
    def _ask_exe(pid: int) -> str:
        process = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not process:
            return ""
        try:
            path = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            found = kernel32.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size))
            return path.value if found else ""
        finally:
            kernel32.CloseHandle(process)


# ------------------------------------------------------------------ the loop
class _Screen:
    """All frames together: looks a few times a second, draws about 30 times a second."""

    def __init__(self, home: Path):
        self.home = home
        self.apps = apps_for("win")
        self.root = tk.Tk()
        self.root.withdraw()
        self.finder = _AppFinder()
        self.frames: dict[str, _Frame] = {}
        self.ours: set[int] = set()
        self.alive = AliveFile(home / FOLDER)
        self.started = self.last_wanted = time.time()
        self.last_look = 0.0

    def run(self) -> None:
        self.root.after(FRAME_MS, self._tick)
        self.root.mainloop()

    def _tick(self) -> None:
        now = time.time()
        self.alive.touch(now)
        try:
            if now - self.last_look >= LOOK_EVERY:
                self.last_look = now
                if not self._look(now):
                    self.root.destroy()
                    return
            breath = pulse(now - self.started)
            for frame in self.frames.values():
                frame.draw(breath, now, self.ours)
        except Exception as e:  # keep the helper quiet; note what happened
            log(self.home, f"tick: {e!r}")
            for frame in self.frames.values():
                frame.drop(now)
        self.root.after(FRAME_MS, self._tick)

    def _look(self, now: float) -> bool:
        """See which apps need a frame and where they are. False: this helper is done."""
        wanted = [app for app in self.apps if should_show(self.home, app, "win", now)]
        found = self.finder.find(wanted) if wanted else {}
        if wanted:
            self.last_wanted = now
        if self.alive.replaced() or (not wanted and now - self.last_wanted > EXIT_AFTER):
            return False
        for app in self.apps:
            if app in found and app not in self.frames:
                self.frames[app] = _Frame(self.root, app, self.home)
                self.ours.update(self.frames[app].handles)
            if app in self.frames:
                self.frames[app].follow(found.get(app), app in wanted, now)
        return True


def _use_real_pixels() -> None:
    """Measure in real pixels, like the apps' windows. Must come before the first window."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):  # Windows without this call
        user32.SetProcessDPIAware()


def run(home: Path) -> None:
    """Draw frames until this helper is replaced or has nothing to do."""
    _use_real_pixels()
    _Screen(home).run()
