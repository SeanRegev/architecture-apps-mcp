"""AutoCAD on Windows: Claude works in the AutoCAD that is open, through its COM automation interface."""
from __future__ import annotations

import time
import uuid
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from ... import glow
from ...core import files, programs
from ...core.errors import BridgeError
from ...core.settings import home
from ..base import Document, Health, Reloaded, Saved, ToReload
from . import lisp, scripts
from .backend import UNITS, Backend
from .program import PROGRAM

T = TypeVar("T")

BUSY_CODES = (-2147418111, -2147417846)  # call rejected / app busy
PICTURE_SECONDS = 90
STEP_BUSY = "Press Esc or answer the dialog in AutoCAD."


# ------------------------------------------------------------------ reaching AutoCAD
def retry(call: Callable[[], T], tries: int = 20, wait: float = 0.5) -> T:
    """AutoCAD rejects calls while it is busy for a moment: try again."""
    for _ in range(tries - 1):
        try:
            return call()
        except Exception as e:  # noqa: BLE001 - pywin32's com_error; every other error goes on
            code = getattr(e, "hresult", None) or (e.args[0] if e.args else None)
            if code not in BUSY_CODES:
                raise
            time.sleep(wait)
    return call()


def attach() -> Any:
    """The AutoCAD that is open now."""
    try:
        import pythoncom
        import win32com.client
    except ImportError as e:
        raise BridgeError("The part Claude uses to reach AutoCAD (pywin32) is missing on this computer.") from e
    pythoncom.CoInitialize()
    try:
        return win32com.client.GetActiveObject("AutoCAD.Application")
    except Exception as e:
        raise BridgeError(
            "AutoCAD isn't open (or it's AutoCAD LT, which can't be automated). "
            "Ask the user to open AutoCAD with their drawing and try again."
        ) from e


def front_drawing() -> Any:
    """The drawing in front. BridgeError when there is none, or when the user just pressed Stop."""
    app = attach()
    glow.check_stop("autocad")
    try:
        if retry(lambda: app.Documents.Count) == 0:
            raise BridgeError("AutoCAD is open but no drawing is open.")
        return retry(lambda: app.ActiveDocument)
    except BridgeError:
        raise
    except Exception as e:
        raise BridgeError(
            f"AutoCAD didn't answer ({e}). It may be in the middle of a command; press Esc and retry.") from e


def _drawings(app: Any) -> list[Any]:
    docs = app.Documents
    count = int(retry(lambda: docs.Count))
    return [retry(lambda i=i: docs.Item(i)) for i in range(count)]


def _path(drawing: Any) -> str:
    """"" for a drawing that was never saved."""
    return str(drawing.FullName or "")


def _front_path(app: Any) -> str:
    try:
        return str(retry(lambda: app.ActiveDocument.FullName) or "")
    except Exception:  # noqa: BLE001 - COM's way of saying that no drawing is open
        return ""


def _counts(drawing: Any) -> dict:
    try:
        return {"modelspace_entities": int(drawing.ModelSpace.Count), "layers": int(drawing.Layers.Count)}
    except Exception:  # noqa: BLE001 - the counts are an extra: the step itself goes on without them
        return {}


class WindowsAutocad(Backend):
    """The AutoCAD that is open on this Windows computer."""

    # ---- is it there
    def status(self) -> dict:
        try:
            app = attach()
            return {"connected": True, "version": str(retry(lambda: app.Version))}
        except BridgeError as e:
            return {"connected": False, "note": str(e)}

    def health(self) -> Health:
        if self.status()["connected"]:
            return Health(True, True, self._front_name())
        running = self.is_running()
        return Health(False, running, step=STEP_BUSY if running else "")

    def reachable(self) -> bool:
        return self.status()["connected"]

    def is_running(self) -> bool:
        return programs.is_running(PROGRAM)

    def _front_name(self) -> str:
        try:
            return str(front_drawing().Name)
        except Exception:  # noqa: BLE001 - no drawing, or it can't be read now: the look goes on without
            return ""

    # ---- its documents
    def documents(self) -> list[Document]:
        app = attach()
        front = _front_path(app)
        return [Document(_path(d), unsaved=not d.Saved, active=_path(d) == front)
                for d in _drawings(app) if _path(d)]

    def active_document(self, seconds: float) -> str | None:
        return _path(front_drawing()) or None

    def save(self, paths: list[str]) -> list[Saved]:
        return [_save(d) for d in _drawings(attach()) if _path(d) in paths]

    def reload(self, items: list[ToReload]) -> list[Reloaded]:
        app = attach()
        front = _front_path(app)
        results = []
        for item in items:
            drawing = _find(app, item.path)
            if drawing is not None:
                results.append(_reload(app, drawing, item))
        if front:
            _bring_back(app, front)
        return results

    def open_file(self, file: Path) -> None:
        app = attach()
        retry(lambda: app.Documents.Open(str(file)))

    def picture(self) -> bytes:
        return self.capture(zoom_extents=False)

    # ---- working in the drawing
    def info(self) -> dict:
        d = front_drawing()
        units = int(retry(lambda: d.GetVariable("INSUNITS")))
        return {
            "name": d.Name,
            "path": d.FullName,
            "saved": bool(d.Saved),
            "units": UNITS.get(units, f"INSUNITS={units}"),
            "layer_count": d.Layers.Count,
            "layouts": [d.Layouts.Item(i).Name for i in range(d.Layouts.Count)],
            "modelspace_entities": d.ModelSpace.Count,
            "blocks": d.Blocks.Count,
        }

    def layers(self) -> list[dict]:
        found = front_drawing().Layers
        return [_layer(found.Item(i)) for i in range(found.Count)]

    def entities(self, layer: str, limit: int) -> dict:
        model = front_drawing().ModelSpace
        total = model.Count
        scanned = min(total, limit)
        by_type: Counter = Counter()
        by_layer: Counter = Counter()
        for i in range(scanned):
            entity = model.Item(i)
            its_layer = entity.Layer
            if layer and its_layer.lower() != layer.lower():
                continue
            by_type[entity.ObjectName.replace("AcDb", "")] += 1
            by_layer[its_layer] += 1
        return {
            "total_in_modelspace": total,
            "scanned": scanned,
            "truncated": total > scanned,
            "by_type": dict(by_type.most_common()),
            "by_layer": dict(by_layer.most_common()),
        }

    def run_commands(self, commands: list[str]) -> dict:
        d = front_drawing()
        before = _counts(d)
        for command in commands:
            line = command if command.endswith(("\n", " ")) else command + "\n"
            retry(lambda line=line: d.SendCommand(line))
        return {"sent": len(commands), "changes": lisp.changes(before, _counts(d))}

    def run_lisp(self, code: str, timeout: float) -> dict:
        job = home("autocad") / f"job-{uuid.uuid4().hex[:8]}"
        script, answer = job.with_suffix(".lsp"), job.with_suffix(".result.txt")
        # AutoCAD reads .lsp files in the system code page unless they carry a BOM.
        script.write_text(lisp.write_result_to(code, answer), encoding="utf-8-sig")
        d = front_drawing()
        before = _counts(d)
        load = '(load "{}") '.format(str(script).replace("\\", "/"))
        retry(lambda: d.SendCommand(load))
        text = _wait_for(answer, timeout)
        lisp.raise_error(text)
        return {"result": text, "changes": lisp.changes(before, _counts(d))}

    def capture(self, zoom_extents: bool) -> bytes:
        png = home("autocad") / f"view-{uuid.uuid4().hex[:8]}.png"
        self.run_lisp(scripts.write_picture(png, zoom_extents), PICTURE_SECONDS)
        return files.take_image(str(png), prefix_fallback=False)

    # ---- the connection
    def check_connection(self) -> dict:
        state = self.status()
        if not state["connected"]:
            return {"status": "Not connected.", "problem": state["note"],
                    "tell_user": "Open AutoCAD with your drawing, then tell me. (AutoCAD LT can't be connected.)"}
        try:
            front_drawing()
        except BridgeError as e:
            return {"status": "AutoCAD is open but not ready.", "problem": str(e),
                    "tell_user": "Open a drawing in AutoCAD (or press Esc once if a command is running), "
                                 "then tell me."}
        return {"status": "Connected: Claude can work in AutoCAD now.", "version": state["version"],
                "tell_user": None}

    def hand_back(self) -> dict:
        return {"live_mode": "not used on Windows; AutoCAD is always available to the user"}


# ------------------------------------------------------------------ one drawing, one layer, one answer
def _layer(layer: Any) -> dict:
    return {
        "name": layer.Name,
        "color": int(layer.color),
        "on": bool(layer.LayerOn),
        "frozen": bool(layer.Freeze),
        "locked": bool(layer.Lock),
        "linetype": layer.Linetype,
    }


def _wait_for(answer: Path, timeout: float) -> str:
    end = time.time() + timeout
    while time.time() < end:
        if answer.exists():
            time.sleep(0.1)  # AutoCAD may still be writing it
            return answer.read_text(encoding="utf-8", errors="replace")
        time.sleep(0.25)
    raise BridgeError(
        "AutoCAD didn't finish within the time limit. It may be waiting for input in its "
        "command line; ask the user to look at AutoCAD (Esc cancels)."
    )


def _find(app: Any, path: str) -> Any | None:
    return next((d for d in _drawings(app) if _path(d) == path), None)


def _save(drawing: Any) -> Saved:
    path = _path(drawing)
    try:
        if getattr(drawing, "ReadOnly", False):
            return Saved(path, False, "it is open read-only")
        retry(drawing.Save)
        saved = bool(drawing.Saved)
    except Exception as e:  # noqa: BLE001 - reported; the other drawings are still saved
        return Saved(path, False, str(e))
    return Saved(path, saved, "" if saved else "AutoCAD didn't save it")


def _reload(app: Any, drawing: Any, item: ToReload) -> Reloaded:
    if not drawing.Saved:
        return Reloaded(item.path, "failed", "unsaved")
    try:
        retry(lambda: drawing.Close(False))
        if not item.exists:
            return Reloaded(item.path, "closed")
        retry(lambda: app.Documents.Open(item.path))
        return Reloaded(item.path, "reloaded")
    except Exception as e:  # noqa: BLE001 - reported; the other drawings are still reloaded
        return Reloaded(item.path, "failed", error=str(e))


def _bring_back(app: Any, front: str) -> None:
    """Reopening puts a drawing in front: go back to the one the user was in."""
    try:
        drawing = _find(app, front)
        if drawing is not None and _front_path(app) != front:
            app.ActiveDocument = drawing
    except Exception:  # noqa: BLE001 - everything is reloaded; only another drawing is in front
        pass
