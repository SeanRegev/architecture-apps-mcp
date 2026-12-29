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

The parts:
    apps.py             which apps get a frame here (their facts are in ../app_windows.py)
    markers.py          the small files that say who is working, and what they mean
    helper_process.py   starting, replacing and recognising the helper
    __main__.py         the helper itself; draws with screen_mac.py or screen_windows.py
    animation.py, layout.py   how the frame breathes and where it goes (no drawing, testable)
"""
from __future__ import annotations

from .helper_process import ensure_running, retire_other
from .markers import check_stop, end_all, install_cleanup, job_over, working

__all__ = ["check_stop", "end_all", "ensure_running", "install_cleanup", "job_over", "retire_other", "working"]
