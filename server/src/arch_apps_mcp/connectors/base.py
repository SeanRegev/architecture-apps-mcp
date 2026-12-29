"""AppConnector: what every app must be able to do, and what it gets for free.

To add an app, follow docs/adding-a-connector.md: a class like this in its own folder, a line in
registry.py, its window in app_windows.py, and its guide. tests/test_connector_contract.py then checks
it together with all the others.

    class SketchUpConnector(AppConnector):
        name = "sketchup"
        label = "SketchUp"
        guide = "sketchup"
        program = Program(windows=(...), mac=(...))
        destructive = (r"\\berase!",)

        def status(self): ...
        def open_file(self, path): ...
        ...

The rest of the package only uses the methods below, so no other file has to know the app.
"""
from __future__ import annotations

import contextlib
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, ClassVar, Literal

from .. import glow
from ..core import programs, safety, system
from ..core.errors import BridgeError
from ..core.programs import Program

# An app that is open gets this long to say which documents it has, and this long to save or reopen
# them (big drawings take a while).
ASK_SECONDS = 10.0
WORK_SECONDS = 120.0


class CantAsk(BridgeError):
    """The app is open but can't be asked right now. The message is the plain reason."""


@dataclass(frozen=True)
class Document:
    """A document that is open in an app and has a file."""

    path: str
    unsaved: bool = False
    active: bool = False


@dataclass(frozen=True)
class Saved:
    """What happened to one document that had to be saved. error: why it wasn't."""

    path: str
    ok: bool
    error: str = ""


@dataclass(frozen=True)
class ToReload:
    """A document whose file changed on disk. exists=False: the file is gone, so close it."""

    path: str
    exists: bool


@dataclass(frozen=True)
class Reloaded:
    """What happened to one ToReload.

    why (when failed): "unsaved" = it has unsaved changes, so it was left alone; "reopen" or
    "close" = the app can't do that itself, the user has to; "" = see error."""

    path: str
    status: Literal["reloaded", "closed", "failed"]
    why: Literal["", "unsaved", "reopen", "close"] = ""
    error: str = ""


@dataclass(frozen=True)
class Health:
    """A quick look for the desktop app (keeper.py).

    connected: Claude can reach it now. running: the program is open. document: the open document's
    name. step: what the user should do when it is running but not connected."""

    connected: bool
    running: bool
    document: str = ""
    step: str = ""


@dataclass(frozen=True)
class Toolbox:
    """What a connector needs to offer its tools to Claude. tools/registration.py makes the real one.

    tool:   decorator, `@toolbox.tool` or `@toolbox.tool(read_only=True, title="...")`. Claude reads
            the function's docstring, without its indentation.
    change: `toolbox.change(connector, run)` for a tool that changes the document: keeps a version
            of the document first when it is in a project, calls run(), and adds "auto_version" to
            its answer."""

    tool: Callable[..., Any]
    change: Callable[[AppConnector, Callable[[], Any]], Any]


class AppConnector(ABC):
    """One app Claude can work in."""

    # ---- who it is (every connector sets these)
    name: ClassVar[str]                  # the id used in tools and files: "rhino"
    label: ClassVar[str]                 # the name people know: "Rhino"
    guide: ClassVar[str]                 # guides/<guide>.md
    program: ClassVar[Program]
    destructive: ClassVar[tuple[str, ...]] = ()  # patterns of scripts that delete the user's work

    # ---- what every connector must do
    @abstractmethod
    def status(self) -> dict:
        """Is the app reachable? -> {"connected": bool, "note": plain words when not, ...}.
        Only looks: never opens, fronts or connects the app, and never shows the blue frame."""

    @abstractmethod
    def reachable(self) -> bool:
        """Can its documents be listed now? False: it isn't running. CantAsk: it runs, but can't be
        asked, with the reason in plain words. Only looks, like status()."""

    @abstractmethod
    def documents(self) -> list[Document]:
        """The open documents that have a file."""

    @abstractmethod
    def active_document(self, seconds: float = ASK_SECONDS) -> str | None:
        """File path of the document in front; None when there is none or it was never saved.
        seconds: how long the app gets to answer."""

    @abstractmethod
    def save(self, paths: list[str]) -> list[Saved]:
        """Save these open documents (paths as documents() gave them)."""

    @abstractmethod
    def reload(self, items: list[ToReload]) -> list[Reloaded]:
        """Show the new content of files that changed on disk, or close them. A document with
        unsaved changes is never closed or reopened: that would lose the user's work."""

    @abstractmethod
    def open_file(self, path: str) -> dict:
        """Open a file in the app, which is already running."""

    @abstractmethod
    def picture(self, size: int) -> bytes:
        """PNG of the active document, about `size` pixels wide. Doesn't change the document or
        the user's view."""

    # ---- what a connector may add
    def register_tools(self, toolbox: Toolbox) -> None:
        """Offer this app's own tools to Claude (usually in the connector's tools.py)."""

    def install_addon(self) -> list[dict]:
        """Put Claude's part into the app, or repair it. -> [{"app", "status", ...}]"""
        return []

    def after_start(self) -> dict | None:
        """Extra steps after the app was started. None: wait until it is connected (usual).
        A dict goes into open_app's answer and ends the waiting."""
        return None

    def before_change(self) -> None:
        """Called before Claude's first look at the active document ahead of a change."""

    @contextlib.contextmanager
    def saving(self, files: list[str] | None) -> Iterator[None]:
        """Wraps "save the project's open documents" (files=None: all of them)."""
        yield

    @contextlib.contextmanager
    def one_call(self) -> Iterator[None]:
        """Wraps every tool call Claude makes, for this app or another, for apps that keep count."""
        yield

    def connect(self) -> None:
        """Let Claude into the app that is already open, for apps that need it. BridgeError if not."""

    def hand_back(self) -> dict:
        """Claude is done: give the app back to the user. -> what happened, in plain words."""
        return {}

    def finished(self) -> bool:
        """Claude is done with everything: give the app back unless it is working right now. True if it
        was given back. Never opens or fronts the app and never shows the blue frame."""
        return False

    def is_let_in(self) -> bool:
        """For apps the user has to let Claude into: is Claude in now? Only looks, like status()."""
        return False

    def health(self) -> Health:
        """Quick look for the desktop app. Only looks, like status()."""
        state = self.status()
        if state.get("connected"):
            return Health(True, True, str(state.get("document") or ""))
        return Health(False, self.is_running(), step=f"Close {self.label} and open it again.")

    def running_copy(self) -> str | None:
        """The installed copy that is open now, when that matters for starting it (several versions)."""
        return None

    # ---- what every connector gets for free
    @property
    def exists_here(self) -> bool:
        """Does this app exist for this kind of computer at all?"""
        return bool(self.program.windows if system.is_windows() else self.program.mac if system.is_mac() else ())

    def is_connected(self) -> bool:
        return bool(self.status().get("connected"))

    def is_running(self) -> bool:
        """Is the program open, even if it doesn't answer?"""
        return programs.is_running(self.program)

    def installed(self, version: str = "") -> list[str]:
        """Installed copies, newest first."""
        return programs.find_installed(self.program, version)

    def start(self, file: str = "", version: str = "") -> str:
        """Start the app, optionally with a file. -> the copy that was started."""
        copies = self.installed(version)
        if not copies:
            if system.is_mac() and not self.program.mac:
                raise BridgeError(f"{self.label} only exists on Windows.")
            wanted = f" {version}" if version else ""
            raise BridgeError(f"{self.label}{wanted} doesn't seem to be installed on this computer.")
        target = copies[0] if version else self.running_copy() or copies[0]
        programs.start(target, file)
        return target

    def check_script(self, code: str, allow_delete: bool) -> None:
        """Refuse a script in look-only mode, or one that deletes without the user's yes."""
        safety.check_script(self.destructive, code, allow_delete)

    def working(self) -> contextlib.AbstractContextManager:
        """`with self.working():` shows the blue frame around the app, and stops if the user pressed Stop."""
        return glow.working(self.name)
