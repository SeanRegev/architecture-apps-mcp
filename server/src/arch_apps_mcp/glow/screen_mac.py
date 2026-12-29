"""Draws the frames on a Mac: a see-through window and a button panel per app, with AppKit.

Imported by the helper on a Mac only. Checked by eye, so it is left out of the coverage number.
"""
from __future__ import annotations

import contextlib
import time
from pathlib import Path

import Quartz
from AppKit import (
    NSApplication,
    NSBezierPath,
    NSButton,
    NSColor,
    NSInsetRect,
    NSMakeRect,
    NSObject,
    NSPanel,
    NSRunLoop,
    NSRunLoopCommonModes,
    NSScreen,
    NSTimer,
    NSView,
    NSWindow,
)

from .animation import EXIT_AFTER, FRAME_MS, LOOK_EVERY, LOST_GRACE, Envelope, pulse
from .apps import apps_for, button_title, stopped_title
from .files import FOLDER, log
from .helper_process import AliveFile
from .layout import BUTTON_H, BUTTON_W, COLOR, MacWindow, button_rect, cocoa_frame, pick_mac_window
from .markers import press_stop, should_show

PAD = 10.0                      # room around the app's window for the halo
HALO = ((13.0, 0.06), (8.0, 0.13), (4.0, 0.30), (1.5, 0.85))  # line width and strength, soft to sharp
EVERYWHERE = (1 << 0) | (1 << 4) | (1 << 6) | (1 << 8)  # all spaces, stationary, full-screen aux
BORDERLESS, NO_FOCUS_PANEL = 0, 1 << 7
BUFFERED = 2
ACCESSORY_APP = 1               # no Dock icon, never takes focus
ROUNDED_BUTTON = 1
ORDER_ABOVE = 1


class GlowView(NSView):
    """The halo itself."""

    def isOpaque(self):
        return False

    def drawRect_(self, rect):
        NSColor.clearColor().set()
        NSBezierPath.fillRect_(rect)
        inner = NSInsetRect(self.bounds(), PAD / 2 + 2, PAD / 2 + 2)
        for width, alpha in HALO:
            NSColor.colorWithCalibratedRed_green_blue_alpha_(*COLOR, alpha).set()
            path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(inner, 10.0, 10.0)
            path.setLineWidth_(width)
            path.stroke()


class Controller(NSObject):
    """Receives the timer and the button clicks from macOS and passes them to its `screen`."""

    def tick_(self, timer):
        try:
            self.screen.tick()
        except Exception as e:  # keep the helper quiet; note what happened
            log(self.screen.home, f"tick: {e!r}")

    def stopClicked_(self, sender):
        app = self.screen.apps[int(sender.tag())]
        with contextlib.suppress(OSError):  # the title stays, so the user can press again
            press_stop(self.screen.home, app, "mac")
            sender.setTitle_(stopped_title(app))


class _Frame:
    """The blue frame and Stop button around one app."""

    def __init__(self, app: str, tag: int, controller: Controller):
        self.app = app
        self.glow, self.view = self._make_glow()
        self.panel = self._make_panel()
        self.button = self._make_button(tag, controller)
        self.panel.setContentView_(self.button)
        self.envelope = Envelope()
        self.window: MacWindow | None = None
        self.show = False
        self.seen = 0.0
        self.placed = -1.0

    @staticmethod
    def _make_glow() -> tuple[NSWindow, GlowView]:
        glow = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, 100, 100), BORDERLESS, BUFFERED, False)
        glow.setOpaque_(False)
        glow.setBackgroundColor_(NSColor.clearColor())
        glow.setHasShadow_(False)
        glow.setIgnoresMouseEvents_(True)
        glow.setReleasedWhenClosed_(False)
        glow.setCollectionBehavior_(EVERYWHERE)
        view = GlowView.alloc().initWithFrame_(NSMakeRect(0, 0, 100, 100))
        glow.setContentView_(view)
        return glow, view

    @staticmethod
    def _make_panel() -> NSPanel:
        panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, BUTTON_W, BUTTON_H), NO_FOCUS_PANEL, BUFFERED, False)
        panel.setOpaque_(False)
        panel.setBackgroundColor_(NSColor.clearColor())
        panel.setHasShadow_(True)
        panel.setHidesOnDeactivate_(False)
        panel.setBecomesKeyOnlyIfNeeded_(True)
        panel.setReleasedWhenClosed_(False)
        panel.setCollectionBehavior_(EVERYWHERE)
        return panel

    def _make_button(self, tag: int, controller: Controller) -> NSButton:
        button = NSButton.alloc().initWithFrame_(NSMakeRect(0, 0, BUTTON_W, BUTTON_H))
        button.setBezelStyle_(ROUNDED_BUTTON)
        button.setTitle_(button_title(self.app))
        button.setTag_(tag)
        button.setTarget_(controller)
        button.setAction_("stopClicked:")
        return button

    def follow(self, window: MacWindow | None, wanted: bool, now: float) -> None:
        """Note where the app is now. A window that is briefly gone keeps its frame for a moment."""
        if self.show and window is None:
            self.button.setTitle_(button_title(self.app))
        if window is not None:
            self.window, self.seen = window, now  # keep the last place while fading out
        self.show = window is not None or (wanted and now - self.seen < LOST_GRACE)
        self.envelope.set(self.show, now)

    def draw(self, breath: float, now: float, last_look: float, screen_height: float) -> None:
        level = self.envelope.level(now)
        if level <= 0.0:
            self._hide()
            return
        if self.window and (self.placed != last_look or not self.glow.isVisible()):
            self.placed = last_look  # follow the window a few times a second
            self._place(*self.window, screen_height)
        self.glow.setAlphaValue_(level * breath)  # the breathing is the window alpha: no redraw
        self.panel.setAlphaValue_(level)

    def _hide(self) -> None:
        if self.glow.isVisible():
            self.glow.orderOut_(None)
            self.panel.orderOut_(None)

    def _place(self, window_number: int, bounds: dict[str, float], screen_height: float) -> None:
        self.glow.setFrame_display_(NSMakeRect(*cocoa_frame(bounds, screen_height, PAD)), False)
        x, y, w, h = button_rect(bounds["X"], bounds["Y"], bounds["X"] + bounds["Width"])
        self.panel.setFrame_display_(NSMakeRect(x, screen_height - y - h, w, h), False)
        if not self.glow.isVisible():
            self.glow.orderFrontRegardless()
            self.panel.orderFrontRegardless()
        # just above the app, under other apps' windows
        self.glow.orderWindow_relativeTo_(ORDER_ABOVE, window_number)
        self.panel.orderWindow_relativeTo_(ORDER_ABOVE, self.glow.windowNumber())
        self.view.setNeedsDisplay_(True)


def _windows_on_screen() -> list[dict]:
    options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    return list(Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or [])


class _Screen:
    """All frames together: looks a few times a second, draws about 30 times a second."""

    def __init__(self, home: Path):
        self.home = home
        self.apps = apps_for("mac")
        self.frames: dict[str, _Frame] = {}
        self.alive = AliveFile(home / FOLDER)
        self.started = self.last_wanted = time.time()
        self.last_look = 0.0
        self.nsapp = NSApplication.sharedApplication()
        self.nsapp.setActivationPolicy_(ACCESSORY_APP)
        self.controller = Controller.alloc().init()  # kept here: a button doesn't keep its target
        self.controller.screen = self

    def run(self) -> None:
        timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            FRAME_MS / 1000, self.controller, "tick:", None, True)
        NSRunLoop.currentRunLoop().addTimer_forMode_(timer, NSRunLoopCommonModes)  # keeps going during drags
        self.nsapp.run()

    def tick(self) -> None:
        now = time.time()
        self.alive.touch(now)
        if now - self.last_look >= LOOK_EVERY:
            self.last_look = now
            if not self._look(now):
                self.nsapp.terminate_(None)
                return
        breath = pulse(now - self.started)
        screen_height = NSScreen.screens()[0].frame().size.height
        for frame in self.frames.values():
            frame.draw(breath, now, self.last_look, screen_height)

    def _look(self, now: float) -> bool:
        """See which apps need a frame and where they are. False: this helper is done."""
        wanted = [app for app in self.apps if should_show(self.home, app, "mac", now)]
        windows: list[dict] = []
        if wanted:
            self.last_wanted = now
            windows = _windows_on_screen()
        if self.alive.replaced() or (not wanted and now - self.last_wanted > EXIT_AFTER):
            return False
        for app in self.apps:
            window = pick_mac_window(windows, app) if app in wanted else None
            if window is not None and app not in self.frames:
                self.frames[app] = _Frame(app, self.apps.index(app), self.controller)
            if app in self.frames:
                self.frames[app].follow(window, app in wanted, now)
        return True


def run(home: Path) -> None:
    """Draw frames until this helper is replaced or has nothing to do."""
    _Screen(home).run()
