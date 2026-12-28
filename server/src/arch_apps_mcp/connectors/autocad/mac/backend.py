"""AutoCAD on a Mac: Claude works in the drawing through live mode, connecting by itself when needed."""
from __future__ import annotations

import contextlib
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

from ....core import activity
from ....core.errors import BridgeError
from ....core.files import take_image
from ...base import ASK_SECONDS, WORK_SECONDS, CantAsk, Document, Health, Reloaded, Saved, ToReload
from .. import lisp, scripts, setup
from ..backend import UNITS, Backend
from . import app, checkup, connecting, folder, live
from .messages import ASK_USER, CANT_SEE_DRAWING, NO_PICTURE, STARTED

READ_SECONDS = 30
COUNT_SECONDS = 120
COMMAND_SECONDS = 60
SETUP_TRIES, SETUP_PAUSE = 20, 3  # AutoCAD gets a minute to make its settings folder
DRAWING = ".dwg"

NO_SCREEN_PICTURE = (
    "macOS didn't allow the screen picture. Ask the user to allow Claude in System Settings > "
    "Privacy & Security > Screen & System Audio Recording, then try again."
)


class MacAutocad(Backend):
    """The AutoCAD that is open on this Mac."""

    def __init__(self) -> None:
        self._live = live.LiveMode()
        self._connection = connecting.Connection()

    # ---- is it there
    def status(self) -> dict:
        return self._connection.status()

    def health(self) -> Health:
        if live.is_live():
            return Health(True, True)
        running = self.is_running()
        return Health(False, running, step=ASK_USER if running else "")

    def reachable(self) -> bool:
        if live.is_live():
            return True
        copy, sure = app.look()
        if copy is None and sure:
            return False
        raise CantAsk(CANT_SEE_DRAWING)

    def is_running(self) -> bool:
        return app.is_running()

    # ---- its documents: Claude only sees the drawing it is in
    def documents(self) -> list[Document]:
        drawing = self._drawing()
        return [drawing] if drawing else []

    def active_document(self, seconds: float) -> str | None:
        if not live.is_live():
            return None
        drawing = self._drawing(seconds)
        return drawing.path if drawing else None

    def save(self, paths: list[str]) -> list[Saved]:
        return [self._save(path) for path in paths]

    def reload(self, items: list[ToReload]) -> list[Reloaded]:
        """Reopening can't be done safely from inside the drawing itself: the user has to."""
        opened = {d.path: d for d in self.documents()}
        return [Reloaded(i.path, "failed", _by_hand(opened[i.path], i)) for i in items if i.path in opened]

    def open_file(self, file: Path) -> None:
        app.open_file(file)

    def picture(self) -> bytes:
        if not live.is_live():  # saving a version must not bring AutoCAD to the front
            raise BridgeError(NO_PICTURE)
        return self.capture(zoom_extents=False)

    def _drawing(self, seconds: float = ASK_SECONDS) -> Document | None:
        """The drawing Claude is in; None when it was never saved to a file."""
        answer = self.run_lisp(scripts.STATE, seconds)["result"]
        prefix, name, unsaved, has_file = _fields(answer, 4)
        if not name or has_file == 0:
            return None
        return Document(f"{prefix or ''}{name}", unsaved=unsaved not in (0, None), active=True)

    def _save(self, path: str) -> Saved:
        unsaved = self.run_lisp(scripts.save_drawing(path), WORK_SECONDS)["result"]
        if unsaved == 0:
            return Saved(path, True)
        if unsaved == -1:
            return Saved(path, False, "it is no longer the drawing in front in AutoCAD")
        return Saved(path, False, "AutoCAD didn't save it (a message may be open)")

    # ---- working in the drawing
    def info(self) -> dict:
        answer = self.run_lisp(scripts.INFO, READ_SECONDS)["result"]
        name, prefix, units, layout, layers, entities, unsaved, layouts = _fields(answer, 8)
        return {
            "name": name, "path": f"{prefix or ''}{name or ''}", "saved": unsaved == 0,
            "units": UNITS.get(units, f"INSUNITS={units}"), "current_layout": layout,
            "layer_count": layers, "modelspace_entities": entities, "layouts": layouts,
        }

    def layers(self) -> list[dict]:
        rows = self.run_lisp(scripts.LAYERS, READ_SECONDS)["result"] or []
        return [{"name": name, "color": color, "on": bool(on), "frozen": bool(frozen),
                 "locked": bool(locked), "linetype": linetype}
                for name, color, on, frozen, locked, linetype in rows]

    def entities(self, layer: str, limit: int) -> dict:
        answer = self.run_lisp(scripts.count_entities(layer, limit), COUNT_SECONDS)["result"]
        total, scanned, by_type, by_layer = answer
        return {"total_in_modelspace": total, "scanned": scanned, "truncated": total > scanned,
                "by_type": lisp.pairs_to_dict(by_type), "by_layer": lisp.pairs_to_dict(by_layer)}

    def run_commands(self, commands: list[str]) -> dict:
        answer = self.run_lisp("\n".join(lisp.command_call(c) for c in commands), COMMAND_SECONDS)
        return {"sent": len(commands), "changes": answer["changes"]}

    def run_lisp(self, code: str, timeout: float) -> dict:
        self._connection.ensure_live()
        return self._live.run(code, timeout)

    def capture(self, zoom_extents: bool) -> bytes:
        self._connection.ensure_live()
        if zoom_extents:
            self.run_lisp(scripts.ZOOM_EXTENTS, READ_SECONDS)
        png = folder.create() / f"view-{uuid.uuid4().hex[:8]}.png"
        allowed = app.photograph(png)
        if zoom_extents:
            with contextlib.suppress(BridgeError):  # the picture is there; only the view stays zoomed out
                self.run_lisp(scripts.ZOOM_BACK, READ_SECONDS)
        if not allowed:
            raise BridgeError(NO_SCREEN_PICTURE)
        return take_image(str(png), prefix_fallback=False)

    # ---- the connection
    def check_connection(self) -> dict:
        return checkup.check(self._live, self._connection)

    def connect(self) -> None:
        self._connection.ensure_live()

    def hand_back(self) -> dict:
        return self._live.hand_back()

    def finished(self) -> bool:
        return self._live.release()

    def is_let_in(self) -> bool:
        return live.is_live()

    def running_copy(self) -> str | None:
        return app.running_copy()

    def one_call(self) -> contextlib.AbstractContextManager[None]:
        return connecting.one_call()

    def after_start(self) -> dict:
        """AutoCAD makes its settings folder on its first start: finish the setup now, so Claude
        doesn't have to be restarted."""
        for _ in range(SETUP_TRIES):
            results = setup.install()
            if setup.was_found(results):
                break
            time.sleep(SETUP_PAUSE)
        return {"setup": results, "status": STARTED}

    # ---- saving the project
    @contextlib.contextmanager
    def saving(self, files: list[str] | None) -> Iterator[None]:
        came_in = self._come_in_to_save(files)
        try:
            yield
        finally:
            if came_in:  # Claude only came in to save: AutoCAD is the user's again at once
                self._leave_after_saving()

    def _come_in_to_save(self, files: list[str] | None) -> bool:
        """Let Claude into the open drawing, so unsaved work there is kept too. Connecting brings
        AutoCAD to the front, so only when the save is about AutoCAD: a .dwg is named, or Claude worked
        there a short while ago. Otherwise AutoCAD is reported as skipped. True if this connected it."""
        endings = {Path(str(f)).suffix.lower() for f in files or []}
        if files is not None and not endings & {"", DRAWING}:  # "": a folder, which may hold drawings
            return False
        if DRAWING not in endings and not self._live.worked_here():
            return False
        try:
            if live.is_live() or not self._connection.can_knock():
                return False
            self._connection.ensure_live()
            return True
        except BridgeError:  # then AutoCAD is reported as skipped, with the reason
            return False
        except Exception as e:  # noqa: BLE001 - AutoCAD must not stop the other apps from being saved
            activity.error("autocad", "connect to save", e)
            return False

    def _leave_after_saving(self) -> None:
        try:
            self._live.hand_back()
        except Exception as e:  # noqa: BLE001 - everything is saved, and live mode also ends by itself
            activity.error("autocad", "hand back after saving", e)


def _fields(answer: object, count: int) -> list:
    """The values of an AutoLISP list, with None for the ones that are missing."""
    values = answer if isinstance(answer, list) else []
    return (values + [None] * count)[:count]


def _by_hand(drawing: Document, item: ToReload) -> str:
    """What the user has to do about a drawing whose file changed on disk."""
    if drawing.unsaved:
        return "unsaved"
    return "reopen" if item.exists else "close"
