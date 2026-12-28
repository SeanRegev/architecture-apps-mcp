"""What the frame looks like and where its parts go. Nothing here draws."""
from __future__ import annotations

from .apps import APPS

Rect = tuple[int, int, int, int]
MacWindow = tuple[int, dict[str, float]]   # window number and its bounds (X, Y, Width, Height)

COLOR = (0.36, 0.78, 1.0)       # light blue, as RGB 0..1
COLOR_HEX = "#5CC7FF"
BUTTON_W, BUTTON_H = 300, 28


def edge_rects(left: int, top: int, right: int, bottom: int, t: int) -> list[Rect]:
    """Four bars (x, y, width, height) just inside a window's edges, t pixels thick."""
    w, h = right - left, bottom - top
    return [(left, top, w, t), (left, bottom - t, w, t), (left, top, t, h), (right - t, top, t, h)]


def button_rect(left: float, top: float, right: float) -> Rect:
    """The Stop button: centred near the top of the window (x, y, width, height, top-left origin)."""
    return (int((left + right) / 2 - BUTTON_W / 2), int(top + 6), BUTTON_W, BUTTON_H)


def cocoa_frame(bounds: dict, screen_height: float, pad: float) -> tuple[float, float, float, float]:
    """Window bounds from the window list (top-left origin) as a Cocoa frame (bottom-left
    origin), grown by pad on every side for the glow."""
    x, y, w, h = bounds["X"], bounds["Y"], bounds["Width"], bounds["Height"]
    return (x - pad, screen_height - (y + h) - pad, w + 2 * pad, h + 2 * pad)


def _is_app_window(window: dict, app: str) -> bool:
    """A normal window of this app: not a panel or menu (other layers), not a side program."""
    spec = APPS[app]
    owner = str(window.get("kCGWindowOwnerName", "")).lower()
    return (owner.startswith(spec.mac) and not any(word in owner for word in spec.mac_skip)
            and int(window.get("kCGWindowLayer", 1)) == 0)


def pick_mac_window(windows: list[dict], app: str) -> MacWindow | None:
    """The app's main window (largest normal window) in a Quartz window list."""
    best, best_area = None, 0.0
    for window in windows:
        if not _is_app_window(window, app):
            continue
        shown = window.get("kCGWindowBounds", {})
        bounds = {side: float(shown.get(side, 0)) for side in ("X", "Y", "Width", "Height")}
        area = bounds["Width"] * bounds["Height"]
        if area > best_area:
            best, best_area = (int(window.get("kCGWindowNumber")), bounds), area
    return best
