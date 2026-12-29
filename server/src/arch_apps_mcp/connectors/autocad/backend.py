"""What AutoCAD must be able to do on each kind of computer. AutocadConnector picks one."""
from __future__ import annotations

import contextlib
from abc import ABC, abstractmethod
from collections.abc import Iterator
from pathlib import Path

from ..base import Document, Health, Reloaded, Saved, ToReload

UNITS = {0: "unitless", 1: "inches", 2: "feet", 4: "mm", 5: "cm", 6: "m"}


class Backend(ABC):
    """AutoCAD on one operating system. The methods called like the ones in AppConnector do the same."""

    # ---- is it there (these only look)
    @abstractmethod
    def status(self) -> dict: ...

    @abstractmethod
    def health(self) -> Health: ...

    @abstractmethod
    def reachable(self) -> bool: ...

    @abstractmethod
    def is_running(self) -> bool: ...

    # ---- its documents
    @abstractmethod
    def documents(self) -> list[Document]: ...

    @abstractmethod
    def active_document(self, seconds: float) -> str | None: ...

    @abstractmethod
    def save(self, paths: list[str]) -> list[Saved]: ...

    @abstractmethod
    def reload(self, items: list[ToReload]) -> list[Reloaded]: ...

    @abstractmethod
    def open_file(self, file: Path) -> None: ...

    @abstractmethod
    def picture(self) -> bytes:
        """PNG of the drawing for a saved version, without changing the user's view."""

    # ---- working in the drawing
    @abstractmethod
    def info(self) -> dict: ...

    @abstractmethod
    def layers(self) -> list[dict]: ...

    @abstractmethod
    def entities(self, layer: str, limit: int) -> dict:
        """Model-space entities counted by type and by layer (layer "": all layers)."""

    @abstractmethod
    def run_commands(self, commands: list[str]) -> dict:
        """Type command lines as a .scr script would. -> {"sent", "changes"}"""

    @abstractmethod
    def run_lisp(self, code: str, timeout: float) -> dict:
        """Run AutoLISP. -> {"result": the last value, "changes": what the counts say}"""

    @abstractmethod
    def capture(self, zoom_extents: bool) -> bytes:
        """PNG of AutoCAD's drawing area. After zoom_extents the user's view is put back."""

    # ---- the connection
    @abstractmethod
    def check_connection(self) -> dict: ...

    @abstractmethod
    def hand_back(self) -> dict: ...

    # ---- only needed where Claude has to be let in
    def connect(self) -> None:  # noqa: B027 - on Windows there is nothing to do
        """Let Claude into the AutoCAD that is open."""

    def finished(self) -> bool:
        return False

    def is_let_in(self) -> bool:
        return False

    def after_start(self) -> dict | None:
        return None

    def running_copy(self) -> str | None:
        return None

    @contextlib.contextmanager
    def saving(self, files: list[str] | None) -> Iterator[None]:
        yield

    @contextlib.contextmanager
    def one_call(self) -> Iterator[None]:
        yield
