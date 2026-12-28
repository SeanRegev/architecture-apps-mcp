"""An app that does what a test tells it to, for tests of the code that works with any app.

    draw = FakeConnector("draw", "Draw")
    install(monkeypatch, draw)              # now the only app there is
    plan = draw.add(root / "plan.dwg", unsaved=True)
    draw.fail["save"] = BridgeError("...")  # or draw.delay["save"] = 3, draw.answers["save"] = [...]
"""
from __future__ import annotations

import contextlib
import struct
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from arch_apps_mcp.connectors import registry
from arch_apps_mcp.connectors.base import AppConnector, Document, Reloaded, Saved, ToReload
from arch_apps_mcp.core.programs import Program


def png(width: int, height: int, shade: int = 0) -> bytes:
    """A valid grayscale picture, all one shade."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = (b"\x00" + bytes([shade]) * width) * height
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def install(monkeypatch, *connectors: AppConnector) -> None:
    """Make these the only apps the package knows, in this order."""
    monkeypatch.setattr(registry, "CONNECTORS", connectors)


@dataclass(eq=False)
class OpenDocument:
    """A document that is open in the fake app."""

    path: str
    unsaved: bool = False
    save_error: str = ""    # why it can't be saved
    reload_error: str = ""  # why it can't be reopened or closed
    by_hand: bool = False   # only the user can reopen or close it
    saves: int = field(default=0, init=False)


class FakeConnector(AppConnector):
    guide = "setup"
    program = Program(windows=(r"{pf}\Fake\Fake.exe",), mac=("/Applications/Fake.app",),
                      windows_exe="Fake.exe", mac_window_names=("fake",))

    def __init__(self, name: str = "fake", label: str = "", running: bool = True):
        self.name, self.label = name, label or name.capitalize()
        self.running = running
        self.docs: list[OpenDocument] = []
        self.front: OpenDocument | None = None
        self.shot = png(8, 6)                 # what picture() gives
        self.fail: dict[str, Exception] = {}  # method -> the error it raises
        self.delay: dict[str, float] = {}     # method -> seconds it takes
        self.answers: dict[str, Any] = {}     # method -> a fixed answer
        self.calls: list[tuple] = []          # (method, its argument if any)

    def add(self, path, unsaved: bool = False, active: bool = False, **kw) -> OpenDocument:
        """Open a document; the first one, or an `active` one, is in front. Path "": never saved."""
        doc = OpenDocument(str(path), unsaved, **kw)
        self.docs.append(doc)
        if active or self.front is None:
            self.front = doc
        return doc

    def asked(self, method: str) -> int:
        return sum(call[0] == method for call in self.calls)

    def _do(self, method: str, work: Callable[[], Any], *args) -> Any:
        self.calls.append((method, *args))
        time.sleep(self.delay.get(method, 0))
        if method in self.fail:
            raise self.fail[method]
        return self.answers[method] if method in self.answers else work()

    # ---- the contract
    def status(self):
        return {"connected": self.running}

    def reachable(self):
        return self._do("reachable", lambda: self.running)

    def documents(self):
        return self._do("documents", lambda: [Document(d.path, d.unsaved, d is self.front)
                                              for d in self.docs if d.path])

    def active_document(self, seconds=10):
        return self._do("active_document", lambda: (self.running and self.front and self.front.path) or None)

    def save(self, paths):
        return self._do("save", lambda: [self._save(d) for d in self.docs if d.path in paths], paths)

    def _save(self, doc: OpenDocument) -> Saved:
        if doc.save_error:
            return Saved(doc.path, False, doc.save_error)
        doc.saves += 1
        doc.unsaved = False
        return Saved(doc.path, True)

    def reload(self, items):
        open_now = {d.path: d for d in self.docs}
        return self._do("reload", lambda: [self._reload(open_now[item.path], item) for item in items
                                           if item.path in open_now], items)

    def _reload(self, doc: OpenDocument, item: ToReload) -> Reloaded:
        if doc.unsaved:
            return Reloaded(doc.path, "failed", "unsaved")
        if doc.by_hand:
            return Reloaded(doc.path, "failed", "reopen" if item.exists else "close")
        if doc.reload_error:
            return Reloaded(doc.path, "failed", error=doc.reload_error)
        if item.exists:
            return Reloaded(doc.path, "reloaded")
        self.docs.remove(doc)
        return Reloaded(doc.path, "closed")

    def open_file(self, path):
        self.add(path, active=True)
        return {"opened": path}

    def picture(self, size):
        return self._do("picture", lambda: self.shot, size)

    @contextlib.contextmanager
    def saving(self, files):
        self._do("saving", lambda: None, files)
        yield
        self._do("saved", lambda: None)
