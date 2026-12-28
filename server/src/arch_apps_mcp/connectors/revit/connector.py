"""RevitConnector: everything the rest of the package needs from Revit."""
from __future__ import annotations

import json
from pathlib import Path

from ...core import files
from ...core.errors import BridgeError
from ...core.programs import Program
from ..base import (
    ASK_SECONDS,
    WORK_SECONDS,
    AppConnector,
    CantAsk,
    Document,
    Health,
    Reloaded,
    Saved,
    Toolbox,
    ToReload,
)
from . import client, scripts, setup, tools

STATUS_SECONDS = 5
CALL_SECONDS = 180
OPEN_SECONDS = 600  # opening a big or workshared model takes minutes
STEP_SILENT = "Reopen Revit and click Always Load."


# shared with rhino: the lead merges this
def _py_json(value: object) -> str:
    """Python source that evaluates (inside the app) to `value`."""
    return "json.loads(" + json.dumps(json.dumps(value)) + ")"


class RevitConnector(AppConnector):
    """Revit 2023-2026 on Windows, through the add-in that starts with it."""

    name = "revit"
    label = "Revit"
    guide = "revit"
    program = Program(windows=(r"{pf}\Autodesk\Revit *\Revit.exe",), start_seconds=240,
                      windows_exe="Revit.exe")
    destructive = (r"\.Delete\(", r"\bPurge\w*\b")

    def call(self, op: str, payload: dict | None = None, timeout: float = CALL_SECONDS) -> dict:
        """One add-in operation; the blue frame shows for work, never for a connection check."""
        if op == "status":
            return client.send(op, payload, timeout)
        with self.working():
            return client.send(op, payload, timeout)

    def status(self) -> dict:
        try:
            return {"connected": True, **self.call("status", timeout=STATUS_SECONDS)}
        except BridgeError as e:
            return {"connected": False, "note": str(e)}

    def reachable(self) -> bool:
        state = self.status()
        if state.get("connected"):
            return True
        note = str(state.get("note") or "")
        if not note or note.strip() == client.NOT_RUNNING.strip():
            return False
        raise CantAsk(note)

    def health(self) -> Health:
        state = self.status()
        if state.get("connected"):
            return Health(True, True, str(state.get("document") or ""))
        running = self.is_running()
        return Health(False, running, step=STEP_SILENT if running else "")

    def documents(self) -> list[Document]:
        found = self._run(scripts.LIST_DOCUMENTS, ASK_SECONDS) or []
        return [Document(d["path"], bool(d.get("unsaved")), bool(d.get("active")))
                for d in found if isinstance(d, dict) and d.get("path")]

    def active_document(self) -> str | None:
        return self._run(scripts.ACTIVE_PATH, ASK_SECONDS) or None

    def save(self, paths: list[str]) -> list[Saved]:
        answers = self._run(scripts.SAVE.replace("PATHS", _py_json(paths)), WORK_SECONDS) or []
        return [Saved(a.get("path"), bool(a.get("ok")), str(a.get("error") or ""))
                for a in answers if isinstance(a, dict)]

    def reload(self, items: list[ToReload]) -> list[Reloaded]:
        wanted = [{"path": item.path, "exists": item.exists} for item in items]
        answers = self._run(scripts.RELOAD.replace("ITEMS", _py_json(wanted)), WORK_SECONDS) or []
        return [_reloaded(a) for a in answers if isinstance(a, dict)]

    def open_file(self, path: str) -> dict:
        return self.call("open", {"path": str(Path(path).expanduser())}, timeout=OPEN_SECONDS)

    def picture(self, size: int) -> bytes:
        return self.view_picture("", size)

    def view_picture(self, view: str, size: int) -> bytes:
        """PNG of a view or sheet by name or number; "" is the view the user has open."""
        data = self.call("capture", {"view": view, "size": size})
        return files.take_image(data["path"])

    def register_tools(self, toolbox: Toolbox) -> None:
        tools.register(self, toolbox)

    def install_addon(self) -> list[dict]:
        return setup.install()

    def _run(self, code: str, seconds: float) -> object:
        """Run a read or maintenance script (no transaction) and return its `result`."""
        data = self.call("run", {"code": code, "transaction": ""}, timeout=seconds)
        return (data or {}).get("result")


def _reloaded(answer: dict) -> Reloaded:
    """The script's answer for one document, as the contract's value."""
    status = answer.get("status")
    if status not in ("reloaded", "closed"):
        status = "failed"
    return Reloaded(answer.get("path"), status, answer.get("why") or "", str(answer.get("error") or ""))
