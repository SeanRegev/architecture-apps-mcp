"""AutocadConnector: everything the rest of the package needs from AutoCAD.

AutoCAD is reached completely differently on the two systems, so the work is done by a backend:
windows.py (COM) or mac/ (live mode). Everything else in this folder is shared by both."""
from __future__ import annotations

import contextlib
from pathlib import Path

from ... import glow
from ...app_windows import AUTOCAD
from ...core import system
from ...core.errors import BridgeError
from ..base import ASK_SECONDS, AppConnector, Document, Health, Reloaded, Saved, Toolbox, ToReload
from . import setup, tools
from .backend import Backend
from .mac.backend import MacAutocad
from .program import PROGRAM
from .windows import WindowsAutocad

DRAWINGS = (".dwg", ".dxf", ".dwt", ".dws")  # AutoCAD would run other files, such as scripts


class AutocadConnector(AppConnector):
    """AutoCAD (not LT) on Windows and Mac."""

    name = "autocad"
    label = AUTOCAD.label
    guide = "autocad"
    program = PROGRAM
    destructive = (
        r"(^|[\s_.\-(\"'])(erase|purge|laydel|overkill)\b",
        r"\b(command(-s)?|vl-cmdf)\s+\"[_.]*e\"",       # E is AutoCAD's short name for ERASE
        # Only at the start of a line: further on, E mostly means "extents" (ZOOM E).
        r"^\s*[_.]*e\s+[_.]*(all|last|previous|window|crossing|fence|[wc]polygon|l|p|w|c|f|wp|cp)\b",
        r"\bentdel\b",
        r"\bvla-(delete|erase)\b",
        r"\.(Delete|Erase)\(",
    )

    def __init__(self) -> None:
        self._windows = WindowsAutocad()
        self._mac = MacAutocad()

    @property
    def _app(self) -> Backend:
        """AutoCAD as it works on this computer."""
        return self._windows if system.is_windows() else self._mac

    def working(self) -> contextlib.AbstractContextManager:
        """On a Mac AutoCAD itself says when it works for Claude (its job files), and Stop ends live mode."""
        return super().working() if system.is_windows() else contextlib.nullcontext()

    # ---- is it there
    def status(self) -> dict:
        return self._app.status()

    def health(self) -> Health:
        return self._app.health()

    def reachable(self) -> bool:
        return self._app.reachable()

    def start(self, file: str = "", version: str = "") -> str:
        if file:
            _only_drawings(Path(file))
        return super().start(file, version)

    def is_running(self) -> bool:
        return self._app.is_running()

    def running_copy(self) -> str | None:
        return self._app.running_copy()

    def check_connection(self) -> dict:
        """Plain-words diagnosis of the connection, with the line to tell the user."""
        return self._app.check_connection()

    # ---- its documents
    def documents(self) -> list[Document]:
        return self._app.documents()

    def active_document(self, seconds: float = ASK_SECONDS) -> str | None:
        return self._app.active_document(seconds)

    def save(self, paths: list[str]) -> list[Saved]:
        return self._app.save(paths)

    def reload(self, items: list[ToReload]) -> list[Reloaded]:
        return self._app.reload(items)

    def open_file(self, path: str) -> dict:
        with self.working():
            file = Path(path).expanduser()
            if not file.is_file():
                raise BridgeError(f"File not found: {file}")
            _only_drawings(file)
            self._app.open_file(file)
            return {"opened": str(file)}

    def picture(self, size: int) -> bytes:
        """AutoCAD gives its own size."""
        with self.working():
            return self._app.picture()

    # ---- working in the drawing
    def info(self) -> dict:
        with self.working():
            return self._app.info()

    def layers(self) -> list[dict]:
        with self.working():
            return self._app.layers()

    def entities(self, layer: str = "", limit: int = 20000) -> dict:
        with self.working():
            return self._app.entities(layer, limit)

    def run_commands(self, commands: list[str]) -> dict:
        with self.working():
            return self._app.run_commands(commands)

    def run_lisp(self, code: str, timeout: float = 60) -> dict:
        with self.working():
            return self._app.run_lisp(code, timeout)

    def capture(self, zoom_extents: bool = False) -> bytes:
        with self.working():
            return self._app.capture(zoom_extents)

    # ---- letting Claude in and out (only a Mac needs it)
    def connect(self) -> None:
        self._app.connect()

    def before_change(self) -> None:
        self._app.connect()  # the drawing's name is only known from inside AutoCAD

    def after_start(self) -> dict | None:
        return self._app.after_start()

    def saving(self, files: list[str] | None) -> contextlib.AbstractContextManager[None]:
        return self._app.saving(files)

    def one_call(self) -> contextlib.AbstractContextManager[None]:
        """Connecting brings AutoCAD forward at most once in one tool call."""
        return self._app.one_call()

    def hand_back(self) -> dict:
        glow.end_all(include_busy=False)  # the blue frame goes away now instead of after its short linger
        return self._app.hand_back()

    def finished(self) -> bool:
        return self._app.finished()

    def is_let_in(self) -> bool:
        return self._app.is_let_in()

    # ---- its tools and setup
    def register_tools(self, toolbox: Toolbox) -> None:
        tools.register(self, toolbox)

    def install_addon(self) -> list[dict]:
        return setup.install()


def _only_drawings(file: Path) -> None:
    if file.suffix.lower() not in DRAWINGS:
        raise BridgeError(f"AutoCAD can only open drawings here ({', '.join(DRAWINGS)}), not {file.name}.")
