"""Two stand-ins for Rhino.

FakeRhino   replaces the connection (client.request): documents that the connector's real in-app
            scripts run against.
BridgeHost  runs the real bridge file from addons/ on fake Rhino modules, behind a real socket.
"""
import builtins
import importlib
import socket
import sys
import threading
import time
import types
from pathlib import Path

ADDON = Path(__file__).resolve().parents[2] / "server/src/arch_apps_mcp/addons/rhino/net48"


def free_port() -> int:
    """A port nobody uses: several test runs can share a computer."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ------------------------------------------------------------------ documents, no socket
class RhinoDoc:
    serials = iter(range(100, 10_000))

    def __init__(self, path, modified=False, save_ok=True):
        self.Path, self.Modified, self.save_ok = path, modified, save_ok
        self.RuntimeSerialNumber = next(RhinoDoc.serials)
        self.saves = 0

    def Save(self):
        self.saves += 1
        if self.save_ok:
            self.Modified = False
        return self.save_ok


class OldRhinoDoc(RhinoDoc):
    """Rhino 7 without RhinoDoc.Save(): the script writes the file instead."""

    def __getattribute__(self, name):
        if name == "Save":
            raise AttributeError(name)
        return object.__getattribute__(self, name)

    def WriteFile(self, path, options):
        self.saves += 1
        return True


class FakeRhino:
    """request() behaves like client.request(). calls: (op, timeout, params) of each one."""

    def __init__(self):
        self.docs: list[RhinoDoc] = []
        self.active: RhinoDoc | None = None
        self.on_mac = False
        self.calls: list[tuple] = []
        self.answers: dict = {}             # op -> a fixed answer
        self.fail: dict[str, Exception] = {}  # op -> the error it gives
        self.open_works = True
        self.new_works = True
        self.has_open_documents = True

    def add(self, path, modified=False, active=True, cls=RhinoDoc, **kw):
        doc = cls(str(path), modified, **kw)
        self.docs.append(doc)
        if active:
            self.active = doc
        return doc

    def ops(self) -> list[str]:
        return [op for op, _, _ in self.calls]

    def request(self, op, timeout, **params):
        self.calls.append((op, timeout, params))
        if op in self.fail:
            raise self.fail[op]
        if op in self.answers:
            return self.answers[op]
        return getattr(self, f"_{op}")(**params)

    def _ping(self):
        return {"rhino_version": "8.0", "document": Path(self.active.Path).name if self.active else None}

    def _info(self, wait=None):
        return {"path": self.active.Path or "(not saved yet)"}

    def _python(self, code, wait=None):
        rhino = self._module()

        def imp(name, *a, **k):  # `import Rhino` gets the fake; sys.modules is left alone
            return rhino if name == "Rhino" else builtins.__import__(name, *a, **k)

        names = {"result": None, "__builtins__": {**builtins.__dict__, "__import__": imp}}
        exec(compile(code, "<claude>", "exec"), names)
        return {"result": names["result"], "output": "", "changes": {}}

    def _open(self, path, wait=None):
        if self.open_works:
            self.docs = [d for d in self.docs if d.Path != path]
            self.add(path)
        return {"ok": True, "path": path}

    def _command(self, command, wait=None):
        if self.new_works and self.active in self.docs:
            self.docs.remove(self.active)
            self.add("")
        return {"ran": True, "history": ""}

    def _module(self):
        fake = self

        class RhinoDocApi:
            @property
            def ActiveDoc(self):
                return fake.active

            def OpenDocuments(self):
                if not fake.has_open_documents:
                    raise AttributeError("OpenDocuments")
                return list(fake.docs)

        module = types.ModuleType("Rhino")
        module.RhinoDoc = RhinoDocApi()
        module.Runtime = types.SimpleNamespace(HostUtils=types.SimpleNamespace(RunningOnOSX=fake.on_mac))
        module.FileIO = types.SimpleNamespace(FileWriteOptions=object)
        return module


# ------------------------------------------------------------------ the real bridge file
class _Event(list):
    def __iadd__(self, handler):
        self.append(handler)
        return self

    def __isub__(self, handler):
        self.remove(handler)
        return self


class _Layer:
    IsDeleted, IsVisible, IsLocked = False, True, False
    Color = types.SimpleNamespace(R=255, G=0, B=16)

    def __init__(self, path):
        self.FullPath = path


def _object(layer=0):
    return types.SimpleNamespace(Attributes=types.SimpleNamespace(LayerIndex=layer))


class _Objects(list):
    Count = property(len)

    def FindByLayer(self, layer):
        return [o for o in self if o.Attributes.LayerIndex == 0]


class _HouseDoc:
    """house.3dm: two layers, seven objects."""

    Name, Path, ModelUnitSystem, ModelAbsoluteTolerance = "house.3dm", "/x/house.3dm", "Centimeters", 0.01
    new_object = staticmethod(_object)
    Views = types.SimpleNamespace(Redraw=lambda: None)

    def __init__(self):
        self.Layers = [_Layer("קירות::Exterior"), _Layer("Interior")]
        self.Objects = _Objects([*(_object(0) for _ in range(3)), *(_object(1) for _ in range(4))])

    def BeginUndoRecord(self, name):
        return 1

    def EndUndoRecord(self, record):
        return True


class BridgeHost:
    """The real bridge script, started inside a fake Rhino on a port of its own.

    rhino: the fake Rhino module. script: the bridge module. bridge: the running bridge."""

    def __init__(self, monkeypatch):
        self.rhino = self._install_modules(monkeypatch)
        self.port = free_port()
        monkeypatch.setenv("ARCH_APPS_RHINO_PORT", str(self.port))
        monkeypatch.syspath_prepend(str(ADDON))
        self.script = importlib.reload(importlib.import_module("arch_apps_rhino_bridge"))
        self.bridge = self.script.Bridge()
        self._stop = threading.Event()
        threading.Thread(target=self._pump, daemon=True).start()

    @staticmethod
    def _install_modules(monkeypatch):
        rhino = types.ModuleType("Rhino")
        rhino.RhinoApp = types.SimpleNamespace(
            Idle=_Event(), Version="8.0", RunScript=lambda command, echo: True, Wait=lambda: None,
            ClearCommandHistoryWindow=lambda: None, CommandHistoryWindowText="done")
        rhino.RhinoDoc = types.SimpleNamespace(ActiveDoc=_HouseDoc())
        context = types.ModuleType("scriptcontext")
        context.sticky, context.doc = {}, None
        modules = {"Rhino": rhino, "scriptcontext": context, "System": types.ModuleType("System"),
                   "rhinoscriptsyntax": types.ModuleType("rhinoscriptsyntax")}
        for name, module in modules.items():
            monkeypatch.setitem(sys.modules, name, module)
        return rhino

    def _pump(self):
        """Stands in for Rhino's main-thread Idle event."""
        while not self._stop.is_set():
            for handler in list(self.rhino.RhinoApp.Idle):
                handler(None, None)
            time.sleep(0.01)

    def close(self):
        self._stop.set()
        self.bridge.stop()
