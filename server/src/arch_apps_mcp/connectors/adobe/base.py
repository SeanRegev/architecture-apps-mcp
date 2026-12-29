"""AdobeConnector: everything Illustrator, InDesign and Photoshop have in common."""
from __future__ import annotations

import subprocess
import tempfile
import time
from dataclasses import asdict
from pathlib import Path
from string import Template
from typing import Any, ClassVar

from ...core import files, system
from ...core.errors import BridgeError
from ...core.timing import run_with_limit
from ..base import (
    ASK_SECONDS,
    WORK_SECONDS,
    AppConnector,
    Document,
    Health,
    Reloaded,
    Saved,
    Toolbox,
    ToReload,
)
from . import client, scripts, tools

PROBE_SECONDS = 3.0  # health(): one real round-trip with the app at most


class AdobeConnector(AppConnector):
    """An app that runs ExtendScript. A subclass only says what is different about it."""

    guide = "adobe"
    destructive = (
        r"\.remove(All)?\s*\(",
        r"\.deleteAll\s*\(",
        r"DONOTSAVECHANGES",
        r"SaveOptions\.NO\b",
    )

    # ---- what every subclass sets
    progid: ClassVar[str]               # the app's COM name on Windows
    bundle: ClassVar[str]               # the app's id on a Mac
    dialect: ClassVar[scripts.Dialect]  # how it saves and reloads documents
    info_details: ClassVar[str]         # script: what info() tells besides name and path
    capture_script: ClassVar[Template]  # script: writes the picture ($path, $max, $which)

    mac_verb: ClassVar[str] = "do javascript js"  # AppleScript that runs the script in `js`

    def run_com(self, app: Any, script: str) -> str:
        """Run a script through the app's COM object (Windows)."""
        return app.DoJavaScript(script)

    # ---- running scripts
    def run_script(self, code: str, timeout: float = 120) -> Any:
        """Run ExtendScript, the body of a function, with the blue frame on. -> what it returned."""
        if not (system.is_windows() or system.is_mac()):
            raise BridgeError("Adobe apps only run on Windows and Mac.")
        if not self.is_running():
            raise BridgeError(f"{self.label} isn't open. Ask the user to open it (with their file) and try again.")
        try:
            with self.working():
                raw = self._send(client.wrap(code), timeout)
        except BridgeError:
            raise
        except subprocess.TimeoutExpired as e:
            raise BridgeError(
                f"{self.label} didn't finish in time. It may be showing a dialog; ask the user to check.") from e
        except Exception as e:
            raise BridgeError(f"{self.label} didn't accept the script: {e}") from e
        return client.read_answer(self.label, raw)

    def _send(self, script: str, timeout: float) -> str:
        if system.is_windows():
            return self.run_com(client.attach(self.progid), script)
        return client.run_on_mac(self.label, self.bundle, self.mac_verb, script, timeout)

    # ---- looking
    def is_running(self) -> bool:
        if system.is_mac():
            return client.is_running_on_mac(self.bundle)
        return super().is_running()

    def status(self) -> dict:
        return {"connected": self.is_running()}

    def reachable(self) -> bool:
        return self.is_running()

    def health(self) -> Health:
        """A process alone is not enough: the app has to answer a trivial script."""
        if not self.is_running():
            return Health(connected=False, running=False)
        if self._answers():
            return Health(connected=True, running=True)
        return Health(connected=False, running=True, step=f"Close {self.label} and open it again.")

    def _answers(self) -> bool:
        def ask() -> bool:
            client.read_answer(self.label, self._send(client.wrap("1"), PROBE_SECONDS))
            return True

        try:
            return run_with_limit(ask, PROBE_SECONDS)
        except Exception:  # noqa: BLE001 - any failure is the answer "no"; a status check writes no log
            return False

    # ---- documents
    def info(self) -> dict:
        """The active document: name, path, size, layers, artboards or pages."""
        return self.run_script(scripts.info(self.label, self.info_details), timeout=30)

    def documents(self) -> list[Document]:
        found = self.run_script(scripts.list_documents(self.dialect), ASK_SECONDS)
        return [Document(**d) for d in found or []]

    def active_document(self, seconds: float = ASK_SECONDS) -> str | None:
        if not self.is_running():
            return None
        return self.run_script(scripts.ACTIVE_PATH, seconds) or None

    def save(self, paths: list[str]) -> list[Saved]:
        results = self.run_script(scripts.save_documents(self.dialect, paths), WORK_SECONDS)
        return [Saved(**r) for r in results or []]

    def reload(self, items: list[ToReload]) -> list[Reloaded]:
        code = scripts.reload_documents(self.dialect, [asdict(item) for item in items])
        return [Reloaded(**r) for r in self.run_script(code, WORK_SECONDS) or []]

    def open_file(self, path: str) -> dict:
        file = Path(path).expanduser()
        if not file.is_file():
            raise BridgeError(f"File not found: {file}")
        return {"opened": self.run_script(scripts.open_file(str(file)))}

    def picture(self, size: int) -> bytes:
        return self.capture(max_size=size)

    def capture(self, which: str = "", max_size: int = 1600) -> bytes:
        """PNG of the Photoshop image, or of an Illustrator artboard or InDesign page (default: the active one)."""
        name = f"archapps-{self.name}-{int(time.time() * 1000)}.png"
        path = str(Path(tempfile.gettempdir()) / name).replace("\\", "/")
        self.run_script(scripts.capture(self.capture_script, path, int(max_size), str(which)))
        return files.take_image(path)

    # ---- tools
    def register_tools(self, toolbox: Toolbox) -> None:
        from .. import registry  # here, because registry imports this module

        # The adobe_* tools take the app as an argument, so one set serves all three apps: the first
        # Adobe connector in the registry (Illustrator) registers it, the others add nothing.
        family = [c for c in registry.CONNECTORS if isinstance(c, AdobeConnector)]
        if family and family[0] is self:
            tools.register(family, toolbox)
