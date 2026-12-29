"""RhinoConnector: everything the rest of the package needs from Rhino."""
from __future__ import annotations

from pathlib import Path

from ...app_windows import RHINO
from ...core import activity, files, settings
from ...core.errors import BridgeError
from ...core.programs import Program
from ..base import (
    ASK_SECONDS,
    WORK_SECONDS,
    AppConnector,
    CantAsk,
    Document,
    Reloaded,
    Saved,
    Toolbox,
    ToReload,
)
from . import client, scripts, setup, tools

STATUS_SECONDS = 5
CALL_SECONDS = 120
PICTURE_SECONDS = 60
NEVER_SAVED = "(not saved yet)"  # the bridge's path for a document without a file


class RhinoConnector(AppConnector):
    """Rhino 7 and 8 on Windows and Mac, through the plugin that starts with it."""

    name = "rhino"
    label = RHINO.label
    guide = "rhino"
    program = Program(
        windows=(r"{pf}\Rhino *\System\Rhino.exe",),
        mac=("/Applications/Rhino *.app", "/Applications/Rhinoceros.app"),
        start_seconds=90,
        windows_exe=RHINO.exe,
        mac_window_names=RHINO.mac,
    )
    destructive = (
        r"\bDelete\w*\(",
        r"\bPurge\w*\(",
        r"(^|[\s_\-!])(Delete|Purge|DeleteLayer)\b",
    )

    def call(self, op: str, timeout: float = CALL_SECONDS, **params) -> dict:
        """One operation of the plugin inside Rhino, with the blue frame around Rhino while it runs."""
        with self.working():
            return client.request(op, timeout, **params)

    # ---- is it there
    def status(self) -> dict:
        try:
            state = {"connected": True, **client.request("ping", STATUS_SECONDS)}
        except BridgeError as e:
            return {"connected": False, "note": str(e)}
        if state.get("busy"):
            state["note"] = client.BUSY
        return state

    def reachable(self) -> bool:
        state = self.status()
        if state["connected"]:
            return True
        if state["note"] == client.NOT_RUNNING:
            return False
        raise CantAsk(state["note"])

    # ---- its documents
    def documents(self) -> list[Document]:
        docs, _ = self._list()
        return [Document(d["path"], d["unsaved"], d["active"]) for d in docs]

    def active_document(self, seconds: float = ASK_SECONDS) -> str | None:
        path = self._patient_call("info", seconds).get("path")
        return path if path and path != NEVER_SAVED else None

    def save(self, paths: list[str]) -> list[Saved]:
        answer = self._patient_call("python", WORK_SECONDS, code=scripts.save_documents(paths))
        return [Saved(d["path"], d["ok"], d["error"]) for d in answer.get("result") or []]

    def reload(self, items: list[ToReload]) -> list[Reloaded]:
        docs, on_mac = self._list()
        before = {d["path"]: d for d in docs}
        return [self._reload(item, before[item.path], on_mac) for item in items if item.path in before]

    def open_file(self, path: str) -> dict:
        """Open a 3dm. Anything else is imported into the open model, which changes it: not in look-only mode."""
        if settings.read_only() and not path.lower().endswith(".3dm"):
            raise BridgeError(
                "Look only is switched on, and Rhino would add this file to the model that is "
                "open, which changes it. Only .3dm files can be opened in Rhino in this mode."
            )
        return self.call("open", path=_plain_path(str(Path(path).expanduser())))

    def picture(self, size: int) -> bytes:
        data = self.call("capture", timeout=PICTURE_SECONDS, width=size, height=size * 3 // 4, zoom_extents=False)
        return files.take_image(data["path"], prefix_fallback=False)

    # ---- its tools and plugin
    def register_tools(self, toolbox: Toolbox) -> None:
        tools.register(self, toolbox)

    def install_addon(self) -> list[dict]:
        return setup.install()

    # ---- helpers
    def _patient_call(self, op: str, seconds: float, **params) -> dict:
        """A call where the plugin, too, stops waiting for a busy Rhino after `seconds`."""
        return self.call(op, timeout=seconds, wait=seconds, **params) or {}

    def _list(self) -> tuple[list[dict], bool]:
        """(open documents as scripts.LIST_DOCUMENTS gives them, Rhino runs on a Mac)."""
        found = self._patient_call("python", ASK_SECONDS, code=scripts.LIST_DOCUMENTS).get("result") or {}
        return found.get("docs", []), found.get("mac", False)

    def _reload(self, item: ToReload, doc: dict, on_mac: bool) -> Reloaded:
        """Reopen or close one document. Rhino can only do that with the one in front, and on a Mac
        it can't close it."""
        by_hand = "reopen" if item.exists else "close"
        if doc["unsaved"]:
            return Reloaded(item.path, "failed", "unsaved")
        if not doc["active"] or (on_mac and not item.exists):
            return Reloaded(item.path, "failed", by_hand)
        try:
            if item.exists:
                self._patient_call("open", WORK_SECONDS, path=_plain_path(item.path))
            else:
                self._patient_call("command", WORK_SECONDS, command="_-New _None _Enter")
            now = {d["path"]: d for d in self._list()[0]}.get(item.path)
        except Exception as e:  # noqa: BLE001 - one document that fails must not stop the others
            return Reloaded(item.path, "failed", error=_reason(e))
        if not item.exists:
            return Reloaded(item.path, "closed") if now is None else Reloaded(item.path, "failed", by_hand)
        # A file that was really read again is a new document to Rhino, with a new serial number.
        if now is not None and now["serial"] != doc["serial"]:
            return Reloaded(item.path, "reloaded")
        return Reloaded(item.path, "failed", by_hand)


def _plain_path(path: str) -> str:
    """The plugin pastes the path into a Rhino command line, where a quote or a line break (possible in
    file names on a Mac) would end the path and start another command."""
    if '"' in path or any(ord(c) < 32 for c in path):
        raise BridgeError("Rhino can't open a file whose name has a quote mark or a line break in it. "
                          "Ask the user to rename the file or its folder.")
    return path


def _reason(problem: Exception) -> str:
    """Why Rhino didn't do it, in words for the user."""
    if not isinstance(problem, BridgeError):
        activity.error("rhino", "reload", problem)
    text = str(problem).strip() or type(problem).__name__
    return text if text.startswith("Rhino") else f"Rhino didn't answer: {text}"
