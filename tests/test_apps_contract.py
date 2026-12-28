"""Black-box tests of the apps_sync contract (apps_sync.py docstrings, Phase 2A + 2B).

The apps are faked at the bridge entry points the contract names, nothing deeper:
  Rhino    rhino.call / rhino.running   - "python" ops are EXECUTED against fake RhinoCommon
           objects (doc.Path, doc.Modified, doc.Save, Rhino.RhinoDoc.ActiveDoc/OpenDocuments),
           the same way the real bridge executes them (op_python: namespace Rhino, rs, sc, doc,
           System, show; answer = `result`).
  Revit    revit.call / revit.running   - "run" ops are executed against fake Revit API objects
           (doc.PathName, doc.IsModified, doc.Save(), doc.Close(False),
           uiapp.Application.Documents, uiapp.OpenAndActivateDocument), like arch_apps_revit.op_run.
  AutoCAD  autocad.IS_WIN / autocad._app / autocad._doc  - a fake COM application (Documents,
           FullName, Saved, Save, Close, Open, GetVariable); Mac: autocad_mac.is_live,
           autocad.run_lisp.
  Adobe    adobe.is_running / adobe.run_jsx / adobe.running  - ExtendScript can't be executed
           here, so Adobe is only used for "not running" and "can't be asked".
The fakes don't know which code the implementation sends; they keep document state and answer
whatever the code asks of it. version_before_change is checked on a real temporary project with
project.log.
"""
import builtins
import json
import os
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import adobe, apps_sync, autocad, autocad_mac, project, revit, rhino  # noqa: E402
from arch_apps_mcp.core import settings  # noqa: E402
from arch_apps_mcp.core.errors import BridgeError  # noqa: E402

ADOBE = ("illustrator", "indesign", "photoshop")


# ------------------------------------------------------------------ generic stand-in objects

class Stub:
    """Any API member the fakes don't model: callable, attribute-able, empty and falsy."""

    def __init__(self, name="stub"):
        self._name = name

    def __getattr__(self, item):
        if item.startswith("__"):
            raise AttributeError(item)
        return Stub(f"{self._name}.{item}")

    def __call__(self, *a, **kw):
        return Stub(f"{self._name}()")

    def __iter__(self):
        return iter(())

    def __len__(self):
        return 0

    def __bool__(self):
        return False

    def __str__(self):
        return ""

    def __add__(self, other):
        return other

    __radd__ = __add__
    __iadd__ = __add__
    __isub__ = __add__


def _system_module():
    system = types.ModuleType("System")
    io = types.ModuleType("System.IO")
    io.File = types.SimpleNamespace(Exists=os.path.isfile, ReadAllBytes=lambda p: Path(p).read_bytes())
    io.Directory = types.SimpleNamespace(Exists=os.path.isdir)
    io.Path = types.SimpleNamespace(GetFullPath=os.path.abspath, GetFileName=os.path.basename,
                                    GetDirectoryName=os.path.dirname, Combine=os.path.join,
                                    GetExtension=lambda p: os.path.splitext(p)[1])
    system.IO = io
    system.Guid = types.SimpleNamespace(NewGuid=lambda: "guid", Empty="")
    system.String = str
    system.DateTime = Stub("DateTime")
    system.Drawing = Stub("Drawing")
    return system, io


def _run_user_code(code: str, ns: dict, modules: dict, label: str) -> dict:
    """Execute code like the in-app bridges do and answer {"result", "output", "changes"}."""
    saved = {k: sys.modules.get(k) for k in modules}
    sys.modules.update(modules)
    base = {"__builtins__": builtins, "unicode": str, "basestring": str, "long": int,
            "xrange": range, "result": None}
    base.update(ns)
    try:
        import io as _io
        import contextlib
        out = _io.StringIO()
        with contextlib.redirect_stdout(out):
            exec(compile(code, "<claude>", "exec"), base)
    except BridgeError:
        raise
    except Exception as e:  # the real bridges report script errors as BridgeError
        raise BridgeError(f"{label} reported an error:\n{type(e).__name__}: {e}") from e
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    res = json.loads(json.dumps(base.get("result"), default=str))
    return {"result": res, "output": out.getvalue(), "changes": {}}


# ------------------------------------------------------------------ fake Rhino

class RhinoDocFake:
    def __init__(self, app, path: str, modified: bool = False):
        self._app = app
        self.Path = path
        self.Name = os.path.basename(path) if path else "Untitled"
        self.Modified = modified
        self.IsAvailable = True
        self.IsOpening = False
        self.IsClosing = False
        self.IsReadOnly = False
        self.RuntimeSerialNumber = len(app.docs) + 1
        self.saves = 0
        self.closed = False

    def __getattr__(self, item):
        if item.startswith("__"):
            raise AttributeError(item)
        return Stub(f"doc.{item}")

    def _saved(self, path=None):
        if self._app.fail_save:
            raise RuntimeError("the file is read-only")
        if path is None or os.path.abspath(str(path)) == os.path.abspath(self.Path):
            self.saves += 1
            self.Modified = False
        return True

    def Save(self, *a):
        return self._saved()

    def SaveAs(self, path, *a):
        return self._saved(path)

    def Write3dmFile(self, path, *a):
        return self._saved(path)

    def Dispose(self):
        self.closed = True

    def CloseDocument(self, *a):
        self.closed = True


class FakeRhino:
    """Rhino with documents; call(op, ...) behaves like the bridge for python/command/ping."""

    def __init__(self):
        self.docs: list[RhinoDocFake] = []
        self.active = None
        self.raises: Exception | None = None
        self.fail_save = False
        self.ops: list[str] = []
        self.scripts: list[str] = []

    def add(self, path, modified=False, active=False):
        d = RhinoDocFake(self, str(path) if path else "", modified)
        self.docs.append(d)
        if active or self.active is None:
            self.active = d
        return d

    def _modules(self):
        app = self
        rhino_mod = types.ModuleType("Rhino")

        class RhinoDoc:
            @staticmethod
            def OpenDocuments(*a):
                return [d for d in app.docs if not d.closed]

            @staticmethod
            def Open(path, *a):
                app.ops.append(f"open:{path}")
                hit = [d for d in app.docs if d.Path == str(path) and not d.closed]
                d = hit[0] if hit else app.add(path)
                return (d, bool(hit))

            @staticmethod
            def OpenFile(path, *a):
                app.ops.append(f"open:{path}")
                return True

            @staticmethod
            def FromRuntimeSerialNumber(n):
                return next((d for d in app.docs if d.RuntimeSerialNumber == n), None)

        RhinoDoc.ActiveDoc = self.active
        rhino_mod.RhinoDoc = RhinoDoc

        def run_script(cmd, *a):
            app.scripts.append(str(cmd))
            if "save" in str(cmd).lower() and app.active is not None:
                app.active._saved()
            return True

        rhino_mod.RhinoApp = types.SimpleNamespace(RunScript=run_script, Wait=lambda: None,
                                                   WriteLine=lambda *a: None, Version="8")
        rhino_mod.FileIO = Stub("Rhino.FileIO")
        rhino_mod.DocObjects = Stub("Rhino.DocObjects")
        sc = types.ModuleType("scriptcontext")
        sc.doc = self.active
        sc.sticky = {}
        rs = types.ModuleType("rhinoscriptsyntax")
        rs.DocumentPath = lambda: os.path.dirname(app.active.Path) if app.active else None
        rs.DocumentName = lambda: app.active.Name if app.active else None
        rs.DocumentModified = lambda *a: app.active.Modified if app.active else False
        rs.Command = run_script
        system, io = _system_module()
        return {"Rhino": rhino_mod, "scriptcontext": sc, "rhinoscriptsyntax": rs,
                "System": system, "System.IO": io}

    def call(self, op, timeout=120, **params):
        self.ops.append(op)
        if self.raises is not None:
            raise self.raises
        if op == "ping":
            return {"rhino": "8"}
        if op == "info":
            d = self.active
            return {"name": d.Name if d else None, "path": d.Path if d else None}
        if op == "command":
            self.scripts.append(params.get("command", ""))
            return {"ran": True, "history": ""}
        if op == "open":
            # Like Rhino for Windows: opening a file that is open (and saved) loads a fresh copy.
            path = params.get("path")
            self.ops.append(f"open:{path}")
            old = [d for d in self.docs if d.Path == str(path) and not d.closed and not d.Modified]
            for d in old:
                d.closed = True
            if old:
                fresh = self.add(path)
                if self.active in old:
                    self.active = fresh
            return {"opened": path}
        if op == "python":
            mods = self._modules()
            ns = {"Rhino": mods["Rhino"], "rs": mods["rhinoscriptsyntax"], "sc": mods["scriptcontext"],
                  "doc": self.active, "System": mods["System"], "show": lambda *a: None}
            return _run_user_code(params["code"], ns, mods, "Rhino")
        raise BridgeError(f"Rhino reported an error:\nUnknown op {op}")

    def running(self):
        if self.raises is not None:
            return {"connected": False, "note": str(self.raises)}
        return {"connected": True, "rhino": "8"}


# ------------------------------------------------------------------ fake Revit

class RevitDocFake:
    def __init__(self, app, path: str, modified: bool = False):
        self._app = app
        self.PathName = path
        self.Title = os.path.splitext(os.path.basename(path))[0] if path else "Project1"
        self.IsModified = modified
        self.IsFamilyDocument = False
        self.IsLinked = False
        self.IsReadOnly = False
        self.IsWorkshared = False
        self.IsValidObject = True
        self.saves = 0
        self.closed_with = None

    def __getattr__(self, item):
        if item.startswith("__"):
            raise AttributeError(item)
        return Stub(f"doc.{item}")

    def Save(self, *a):
        if self._app.fail_save:
            raise RuntimeError("The file is read-only.")
        self.saves += 1
        self.IsModified = False

    def Close(self, save_modified=True, *a):
        self.closed_with = bool(save_modified)
        if save_modified and self.IsModified:
            self.Save()
        self._app.docs.remove(self)
        if self._app.active is self:
            self._app.active = self._app.docs[0] if self._app.docs else None
        return True


class FakeRevit:
    def __init__(self):
        self.docs: list[RevitDocFake] = []
        self.active = None
        self.raises: Exception | None = None
        self.fail_save = False
        self.ops: list[str] = []

    def add(self, path, modified=False, active=False):
        d = RevitDocFake(self, str(path) if path else "", modified)
        self.docs.append(d)
        if active or self.active is None:
            self.active = d
        return d

    def _uiapp(self):
        app = self

        class Documents:
            def __iter__(self):
                return iter(list(app.docs))

            @property
            def Size(self):
                return len(app.docs)

            @property
            def IsEmpty(self):
                return not app.docs

            def __len__(self):
                return len(app.docs)

        def open_activate(path, *a):
            path = str(getattr(path, "path", path))
            app.ops.append(f"open:{path}")
            hit = [d for d in app.docs if d.PathName == path]
            d = hit[0] if hit else app.add(path)
            app.active = d
            return types.SimpleNamespace(Document=d)

        def open_doc(path, *a):
            path = str(getattr(path, "path", path))
            app.ops.append(f"open:{path}")
            hit = [d for d in app.docs if d.PathName == path]
            return hit[0] if hit else app.add(path)

        application = types.SimpleNamespace(Documents=Documents(), OpenDocumentFile=open_doc,
                                            VersionNumber="2025", VersionName="Autodesk Revit 2025")
        uidoc = types.SimpleNamespace(Document=self.active)
        return types.SimpleNamespace(Application=application, ActiveUIDocument=uidoc,
                                     OpenAndActivateDocument=open_activate), uidoc

    def call(self, op, payload=None, timeout=180):
        self.ops.append(op)
        if self.raises is not None:
            raise self.raises
        if op == "status":
            return {"revit": "2025"}
        if op == "info":
            return {"title": self.active.Title if self.active else None,
                    "path": self.active.PathName if self.active else None}
        if op == "open":
            self.ops.append(f"open:{(payload or {}).get('path')}")
            return {"opened": (payload or {}).get("path")}
        if op == "run":
            uiapp, uidoc = self._uiapp()
            system, io = _system_module()
            db = Stub("DB")
            ns = {"doc": self.active, "uidoc": uidoc, "uiapp": uiapp, "DB": db, "UI": Stub("UI"),
                  "System": system}
            mods = {"System": system, "System.IO": io}
            return _run_user_code((payload or {})["code"], ns, mods, "Revit")
        raise BridgeError(f"Revit reported an error:\nUnknown op {op}")

    def running(self):
        if self.raises is not None:
            return {"connected": False, "note": str(self.raises)}
        return {"connected": True, "revit": "2025"}


# ------------------------------------------------------------------ fake AutoCAD (Windows COM)

class AcadDocFake:
    def __init__(self, app, path: str, saved: bool = True):
        self._app = app
        self.FullName = path
        self.Name = os.path.basename(path) if path else "Drawing1.dwg"
        self.Path = os.path.dirname(path) if path else ""
        self.Saved = saved
        self.ReadOnly = False
        self.saves = 0
        self.closed_with = "open"

    def __getattr__(self, item):
        if item.startswith("__"):
            raise AttributeError(item)
        return Stub(f"acad.doc.{item}")

    def Save(self):
        if self._app.fail_save:
            raise RuntimeError("Drawing is write protected")
        self.saves += 1
        self.Saved = True

    def SaveAs(self, path, *a):
        if os.path.abspath(str(path)) == os.path.abspath(self.FullName):
            self.Save()

    def Close(self, SaveChanges=None, FileName=None, *a):
        self.closed_with = SaveChanges
        if SaveChanges and not self.Saved:
            self.Save()
        self._app.docs.remove(self)
        if self._app.active is self:
            self._app.active = self._app.docs[0] if self._app.docs else None

    def Activate(self):
        self._app.active = self

    def GetVariable(self, name):
        n = str(name).upper()
        if n == "DBMOD":
            return 0 if self.Saved else 1
        if n == "DWGPREFIX":
            return (self.Path + os.sep) if self.Path else ""
        if n == "DWGNAME":
            return self.Name
        if n == "DWGTITLED":
            return 1 if self.FullName else 0
        return 0

    def SendCommand(self, cmd):
        self._app.commands.append(cmd)
        if "qsave" in cmd.lower() or "_save" in cmd.lower():
            self.Save()


class FakeAutoCAD:
    def __init__(self):
        self.docs: list[AcadDocFake] = []
        self.active = None
        self.raises: Exception | None = None
        self.fail_save = False
        self.ops: list[str] = []
        self.commands: list[str] = []
        self.Version = "25.0s"

    def add(self, path, saved=True, active=False):
        d = AcadDocFake(self, str(path) if path else "", saved)
        self.docs.append(d)
        if active or self.active is None:
            self.active = d
        return d

    @property
    def Documents(self):
        app = self

        class Docs:
            @property
            def Count(self):
                return len(app.docs)

            def Item(self, i):
                if isinstance(i, int):
                    return app.docs[i]
                return next(d for d in app.docs if d.Name == i)

            def __iter__(self):
                return iter(list(app.docs))

            def __len__(self):
                return len(app.docs)

            def Open(self, path, *a):
                app.ops.append(f"open:{path}")
                d = app.add(str(path), active=True)
                return d

            def Add(self, *a):
                return app.add("", active=True)

        return Docs()

    @property
    def ActiveDocument(self):
        if self.active is None:
            raise RuntimeError("No document")
        return self.active

    def _app(self):
        if self.raises is not None:
            raise self.raises
        return self

    def _doc(self):
        app = self._app()
        if not app.docs:
            raise BridgeError("AutoCAD is open but no drawing is open.")
        return app.ActiveDocument


# ------------------------------------------------------------------ the fixture: no apps at all

@pytest.fixture
def apps(tmp_path, monkeypatch):
    """All six apps closed. Tests switch on the apps they need."""
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_READ_ONLY", raising=False)
    rh, rv, ac = FakeRhino(), FakeRevit(), FakeAutoCAD()
    state = {"rhino_on": False, "revit_on": False, "adobe_on": set(), "adobe_raise": {}}

    not_rhino = BridgeError(rhino.NOT_RUNNING)
    not_revit = BridgeError(revit.NOT_RUNNING)

    def rhino_call(op, timeout=120, **params):
        if not state["rhino_on"]:
            raise not_rhino
        return rh.call(op, timeout, **params)

    def revit_call(op, payload=None, timeout=180):
        if not state["revit_on"]:
            raise not_revit
        return rv.call(op, payload, timeout)

    monkeypatch.setattr(rhino, "call", rhino_call)
    monkeypatch.setattr(rhino, "running", lambda: rh.running() if state["rhino_on"]
                        else {"connected": False, "note": rhino.NOT_RUNNING})
    monkeypatch.setattr(revit, "call", revit_call)
    monkeypatch.setattr(revit, "running", lambda: rv.running() if state["revit_on"]
                        else {"connected": False, "note": revit.NOT_RUNNING})

    acad_closed = BridgeError("AutoCAD isn't open (or it's AutoCAD LT, which can't be automated). ")
    ac.raises = acad_closed
    monkeypatch.setattr(autocad, "IS_WIN", True)
    monkeypatch.setattr(autocad, "_app", ac._app)
    monkeypatch.setattr(autocad, "_doc", ac._doc)
    monkeypatch.setattr(autocad_mac, "is_live", lambda: False)

    def mac_lisp(*a, **kw):
        raise BridgeError(autocad_mac.LIVE_HINT)

    monkeypatch.setattr(autocad, "run_lisp", mac_lisp)

    def is_running(app):
        return app.strip().lower() in state["adobe_on"]

    def run_jsx(app, code, timeout=120):
        app = app.strip().lower()
        if app not in state["adobe_on"]:
            raise BridgeError(f"{app} isn't open.")
        err = state["adobe_raise"].get(app)
        if err is not None:
            raise err
        raise BridgeError(f"{app} script error: (fake Adobe can't run ExtendScript)")

    monkeypatch.setattr(adobe, "is_running", is_running)
    monkeypatch.setattr(adobe, "run_jsx", run_jsx)
    monkeypatch.setattr(adobe, "running", lambda: {k: {"connected": is_running(k)} for k in ADOBE})

    def acad_on():
        ac.raises = None

    ns = types.SimpleNamespace(rhino=rh, revit=rv, autocad=ac, state=state, acad_on=acad_on,
                               acad_closed=acad_closed)
    return ns


@pytest.fixture
def proj(tmp_path):
    """A real project folder with one saved version, and a look-alike folder next to it."""
    root = tmp_path / "Villa"
    (root / "plans").mkdir(parents=True)
    (root / "model.3dm").write_bytes(b"3dm v1\x00\xff")
    (root / "plans" / "ground.dwg").write_bytes(b"AC1032 ground v1\x00")
    (root / "house.rvt").write_bytes(b"rvt v1\x00")
    (root / "notes.txt").write_text("notes v1", encoding="utf-8")
    project.init(str(root), "Villa")
    project.commit(str(root), "first version")
    other = tmp_path / "Villa2"  # same prefix, different folder: outside the project
    other.mkdir()
    (other / "model.3dm").write_bytes(b"other")
    (other / "ground.dwg").write_bytes(b"other")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "site.3dm").write_bytes(b"site")
    (elsewhere / "site.dwg").write_bytes(b"site")
    (elsewhere / "tower.rvt").write_bytes(b"tower")
    return root.resolve()


def rel_pairs(items):
    return sorted((d["app"], d["path"]) for d in items)


# ================================================================== open_documents

def test_no_app_running_means_no_documents_and_nothing_skipped(apps, proj):
    out = apps_sync.open_documents(str(proj))
    assert out == {"documents": [], "skipped": []}


def test_apps_not_running_are_not_listed_in_skipped(apps, proj):
    apps.state["rhino_on"] = True
    apps.rhino.add(proj / "model.3dm")
    out = apps_sync.open_documents(str(proj))
    skipped_apps = {s["app"] for s in out["skipped"]}
    assert skipped_apps.isdisjoint({"revit", "autocad", *ADOBE})


def test_rhino_document_inside_project_is_listed_with_relative_path(apps, proj):
    apps.state["rhino_on"] = True
    apps.rhino.add(proj / "model.3dm", modified=False)
    out = apps_sync.open_documents(str(proj))
    assert out["documents"] == [{"app": "rhino", "path": "model.3dm", "unsaved": False}]
    assert out["skipped"] == []


def test_unsaved_flag_follows_the_apps_modified_state(apps, proj):
    apps.state["rhino_on"] = True
    apps.rhino.add(proj / "model.3dm", modified=True)
    out = apps_sync.open_documents(str(proj))
    assert out["documents"] == [{"app": "rhino", "path": "model.3dm", "unsaved": True}]


def test_documents_outside_the_project_are_ignored(apps, proj, tmp_path):
    apps.state["rhino_on"] = True
    apps.rhino.add(tmp_path / "elsewhere" / "site.3dm", modified=True, active=True)
    out = apps_sync.open_documents(str(proj))
    assert out["documents"] == []


def test_document_in_a_lookalike_sibling_folder_is_outside(apps, proj, tmp_path):
    """/x/Villa2/model.3dm starts with the text '/x/Villa' but is not inside /x/Villa."""
    apps.state["rhino_on"] = True
    apps.rhino.add(tmp_path / "Villa2" / "model.3dm", modified=True)
    assert apps_sync.open_documents(str(proj))["documents"] == []


def test_never_saved_new_document_is_ignored(apps, proj):
    apps.state["rhino_on"] = True
    apps.rhino.add("", modified=True)
    assert apps_sync.open_documents(str(proj))["documents"] == []


def test_paths_use_forward_slashes_relative_to_root(apps, proj):
    apps.acad_on()
    apps.autocad.add(proj / "plans" / "ground.dwg")
    out = apps_sync.open_documents(str(proj))
    assert out["documents"] == [{"app": "autocad", "path": "plans/ground.dwg", "unsaved": False}]


def test_autocad_windows_lists_project_drawings_only(apps, proj, tmp_path):
    apps.acad_on()
    apps.autocad.add(proj / "plans" / "ground.dwg", saved=False)
    apps.autocad.add(tmp_path / "elsewhere" / "site.dwg", saved=False)
    apps.autocad.add(tmp_path / "Villa2" / "ground.dwg", saved=False)
    apps.autocad.add("", saved=False)  # Drawing1.dwg, never saved
    out = apps_sync.open_documents(str(proj))
    assert out["documents"] == [{"app": "autocad", "path": "plans/ground.dwg", "unsaved": True}]


def test_revit_lists_project_documents_only(apps, proj, tmp_path):
    apps.state["revit_on"] = True
    apps.revit.add(proj / "house.rvt", modified=True)
    apps.revit.add(tmp_path / "elsewhere" / "tower.rvt", modified=True)
    out = apps_sync.open_documents(str(proj))
    assert out["documents"] == [{"app": "revit", "path": "house.rvt", "unsaved": True}]


def test_documents_from_several_apps_are_all_listed(apps, proj):
    apps.state["rhino_on"] = True
    apps.state["revit_on"] = True
    apps.acad_on()
    apps.rhino.add(proj / "model.3dm")
    apps.revit.add(proj / "house.rvt")
    apps.autocad.add(proj / "plans" / "ground.dwg")
    out = apps_sync.open_documents(str(proj))
    assert rel_pairs(out["documents"]) == [("autocad", "plans/ground.dwg"), ("revit", "house.rvt"),
                                           ("rhino", "model.3dm")]


def test_running_app_whose_bridge_fails_is_skipped_with_a_reason(apps, proj, monkeypatch):
    apps.state["rhino_on"] = True
    apps.rhino.add(proj / "model.3dm")
    apps.rhino.raises = None

    def broken(op, timeout=120, **params):
        if op == "ping":
            return {"rhino": "8"}
        raise BridgeError("Rhino didn't answer in time.")

    monkeypatch.setattr(rhino, "call", broken)
    out = apps_sync.open_documents(str(proj))
    assert out["documents"] == []
    assert [s["app"] for s in out["skipped"]] == ["rhino"]
    assert isinstance(out["skipped"][0]["reason"], str) and out["skipped"][0]["reason"].strip()


def test_unexpected_exception_in_a_bridge_is_skipped_never_raised(apps, proj, monkeypatch):
    apps.state["rhino_on"] = True
    apps.state["revit_on"] = True
    apps.revit.add(proj / "house.rvt")

    def boom(op, timeout=120, **params):
        if op == "ping":
            return {"rhino": "8"}
        raise RuntimeError("socket exploded")

    monkeypatch.setattr(rhino, "call", boom)
    out = apps_sync.open_documents(str(proj))
    assert "rhino" in {s["app"] for s in out["skipped"]}
    assert rel_pairs(out["documents"]) == [("revit", "house.rvt")]  # one broken app hides no other


def test_running_check_that_raises_never_escapes(apps, proj, monkeypatch):
    def bad_running():
        raise RuntimeError("bad")

    monkeypatch.setattr(rhino, "running", bad_running)
    out = apps_sync.open_documents(str(proj))  # must not raise
    assert out["documents"] == []


def test_adobe_app_running_but_not_answering_is_skipped(apps, proj):
    apps.state["adobe_on"] = {"illustrator"}
    apps.state["adobe_raise"]["illustrator"] = BridgeError("Illustrator didn't finish in time.")
    out = apps_sync.open_documents(str(proj))
    assert [s["app"] for s in out["skipped"]] == ["illustrator"]
    assert out["skipped"][0]["reason"].strip()
    assert out["documents"] == []


def test_mac_autocad_with_live_mode_off_is_skipped_with_plain_reason(apps, proj, monkeypatch):
    monkeypatch.setattr(autocad, "IS_WIN", False)
    # On a real Mac without AutoCAD the harness can tell it isn't running (then it's silent);
    # here AutoCAD may be open, so live mode off must be reported.
    monkeypatch.setattr(apps_sync, "_autocad_surely_closed_on_mac", lambda: False)
    monkeypatch.setattr(autocad_mac, "is_live", lambda: False)
    out = apps_sync.open_documents(str(proj))
    hits = [s for s in out["skipped"] if s["app"] == "autocad"]
    assert len(hits) == 1 and hits[0]["reason"].strip()
    assert out["documents"] == []


def test_mac_autocad_live_mode_error_is_skipped_not_raised(apps, proj, monkeypatch):
    monkeypatch.setattr(autocad, "IS_WIN", False)
    monkeypatch.setattr(autocad_mac, "is_live", lambda: True)

    def lisp_fails(*a, **kw):
        raise BridgeError("AutoCAD didn't finish within the time limit.")

    monkeypatch.setattr(autocad, "run_lisp", lisp_fails)
    monkeypatch.setattr(autocad_mac, "run", lisp_fails)
    out = apps_sync.open_documents(str(proj))
    assert "autocad" in {s["app"] for s in out["skipped"]}


def test_results_are_json_safe(apps, proj):
    apps.state["rhino_on"] = True
    apps.acad_on()
    apps.rhino.add(proj / "model.3dm", modified=True)
    apps.autocad.add(proj / "plans" / "ground.dwg", saved=False)
    out = apps_sync.open_documents(str(proj))
    assert json.loads(json.dumps(out)) == out
    for d in out["documents"]:
        assert d["app"] in apps_sync.APPS


# ================================================================== unsaved_documents

def test_unsaved_documents_lists_only_modified_project_documents(apps, proj, tmp_path):
    apps.acad_on()
    apps.state["rhino_on"] = True
    apps.autocad.add(proj / "plans" / "ground.dwg", saved=False)
    apps.autocad.add(tmp_path / "elsewhere" / "site.dwg", saved=False)
    apps.rhino.add(proj / "model.3dm", modified=False)
    out = apps_sync.unsaved_documents(str(proj))
    assert rel_pairs(out) == [("autocad", "plans/ground.dwg")]


def test_unsaved_documents_respects_files_filter(apps, proj):
    apps.acad_on()
    apps.state["rhino_on"] = True
    apps.autocad.add(proj / "plans" / "ground.dwg", saved=False)
    apps.rhino.add(proj / "model.3dm", modified=True)
    assert rel_pairs(apps_sync.unsaved_documents(str(proj), ["model.3dm"])) == [("rhino", "model.3dm")]
    assert apps_sync.unsaved_documents(str(proj), ["notes.txt"]) == []


def test_unsaved_documents_is_empty_when_no_app_runs(apps, proj):
    assert apps_sync.unsaved_documents(str(proj)) == []


def test_unsaved_documents_never_raises_when_an_app_fails(apps, proj, monkeypatch):
    apps.state["rhino_on"] = True

    def boom(op, timeout=120, **params):
        if op == "ping":
            return {}
        raise RuntimeError("crash")

    monkeypatch.setattr(rhino, "call", boom)
    assert apps_sync.unsaved_documents(str(proj)) == []


# ================================================================== save_documents

def test_save_documents_saves_modified_project_documents_only(apps, proj, tmp_path):
    apps.acad_on()
    inside = apps.autocad.add(proj / "plans" / "ground.dwg", saved=False)
    outside = apps.autocad.add(tmp_path / "elsewhere" / "site.dwg", saved=False)
    clean = apps.autocad.add(proj / "model.dwg", saved=True)
    out = apps_sync.save_documents(str(proj))
    assert out["saved"] == [{"app": "autocad", "path": "plans/ground.dwg"}]
    assert out["failed"] == []
    assert inside.saves == 1 and inside.Saved
    assert outside.saves == 0 and not outside.Saved  # never touch the user's other work
    assert clean.saves == 0


def test_save_documents_with_files_saves_only_those(apps, proj):
    apps.acad_on()
    apps.state["revit_on"] = True
    dwg = apps.autocad.add(proj / "plans" / "ground.dwg", saved=False)
    rvt = apps.revit.add(proj / "house.rvt", modified=True)
    out = apps_sync.save_documents(str(proj), ["house.rvt"])
    assert out["saved"] == [{"app": "revit", "path": "house.rvt"}]
    assert rvt.saves == 1 and not rvt.IsModified
    assert dwg.saves == 0 and not dwg.Saved


def test_save_documents_rhino(apps, proj, tmp_path):
    apps.state["rhino_on"] = True
    d = apps.rhino.add(proj / "model.3dm", modified=True)
    apps.rhino.add(tmp_path / "elsewhere" / "site.3dm", modified=True)
    out = apps_sync.save_documents(str(proj))
    assert out["saved"] == [{"app": "rhino", "path": "model.3dm"}]
    assert not d.Modified


def test_save_failure_is_reported_in_failed_not_raised(apps, proj):
    apps.acad_on()
    apps.autocad.fail_save = True
    apps.autocad.add(proj / "plans" / "ground.dwg", saved=False)
    out = apps_sync.save_documents(str(proj))
    assert out["saved"] == []
    assert [(f["app"], f["path"]) for f in out["failed"]] == [("autocad", "plans/ground.dwg")]
    assert out["failed"][0]["reason"].strip()


def test_save_documents_with_unreachable_app_lists_it_in_skipped(apps, proj):
    apps.state["adobe_on"] = {"indesign"}
    apps.state["adobe_raise"]["indesign"] = BridgeError("InDesign is showing a dialog.")
    out = apps_sync.save_documents(str(proj))
    assert out["saved"] == [] and out["failed"] == []
    assert [s["app"] for s in out["skipped"]] == ["indesign"]


def test_save_documents_with_nothing_open(apps, proj):
    assert apps_sync.save_documents(str(proj)) == {"saved": [], "failed": [], "skipped": []}


# ================================================================== reload_documents

def test_reload_reopens_a_changed_file_that_is_open(apps, proj):
    apps.acad_on()
    d = apps.autocad.add(proj / "plans" / "ground.dwg", saved=True)
    (proj / "plans" / "ground.dwg").write_bytes(b"AC1032 ground v0 (restored)")
    out = apps_sync.reload_documents(str(proj), ["plans/ground.dwg"])
    assert out["reloaded"] == [{"app": "autocad", "path": "plans/ground.dwg"}]
    assert out["closed"] == [] and out["failed"] == []
    assert d.saves == 0  # the old copy in the app must not be saved over the restored file
    assert any(op.startswith("open:") and op.endswith("ground.dwg") for op in apps.autocad.ops)


def test_reload_closes_without_saving_a_file_that_no_longer_exists(apps, proj):
    apps.acad_on()
    (proj / "extra.dwg").write_bytes(b"extra")
    d = apps.autocad.add(proj / "extra.dwg", saved=True)
    (proj / "extra.dwg").unlink()
    out = apps_sync.reload_documents(str(proj), ["extra.dwg"])
    assert out["closed"] == [{"app": "autocad", "path": "extra.dwg"}]
    assert out["reloaded"] == []
    assert d.saves == 0 and not (proj / "extra.dwg").exists()  # not written back by a save
    assert d not in apps.autocad.docs and not d.closed_with


def test_reload_never_discards_unsaved_work_in_an_app(apps, proj):
    apps.acad_on()
    (proj / "extra.dwg").write_bytes(b"extra")
    d = apps.autocad.add(proj / "extra.dwg", saved=False)
    (proj / "extra.dwg").unlink()
    out = apps_sync.reload_documents(str(proj), ["extra.dwg"])
    assert out["closed"] == [] and [f["path"] for f in out["failed"]] == ["extra.dwg"]
    assert d in apps.autocad.docs and d.saves == 0  # still open, nothing lost, nothing written


def test_reload_ignores_files_that_are_not_open(apps, proj):
    apps.acad_on()
    other = apps.autocad.add(proj / "plans" / "ground.dwg", saved=True)
    out = apps_sync.reload_documents(str(proj), ["model.3dm", "notes.txt"])
    assert out["reloaded"] == [] and out["closed"] == [] and out["failed"] == []
    assert other in apps.autocad.docs and not apps.autocad.ops


def test_reload_revit_document(apps, proj):
    apps.state["revit_on"] = True
    d = apps.revit.add(proj / "house.rvt", modified=False)
    out = apps_sync.reload_documents(str(proj), ["house.rvt"])
    assert out["reloaded"] == [{"app": "revit", "path": "house.rvt"}]
    assert d.saves == 0


def test_reload_rhino_document_reports_it(apps, proj):
    apps.state["rhino_on"] = True
    d = apps.rhino.add(proj / "model.3dm", modified=False)
    out = apps_sync.reload_documents(str(proj), ["model.3dm"])
    assert out["reloaded"] == [{"app": "rhino", "path": "model.3dm"}]
    assert d.saves == 0


def test_reload_never_raises_when_the_app_fails(apps, proj, monkeypatch):
    apps.state["rhino_on"] = True

    def boom(op, timeout=120, **params):
        if op == "ping":
            return {}
        raise RuntimeError("crash")

    monkeypatch.setattr(rhino, "call", boom)
    out = apps_sync.reload_documents(str(proj), ["model.3dm"])
    assert set(out) >= {"reloaded", "closed", "failed", "skipped"}


def test_reload_with_no_files_does_nothing(apps, proj):
    apps.acad_on()
    apps.autocad.add(proj / "plans" / "ground.dwg")
    out = apps_sync.reload_documents(str(proj), [])
    assert out["reloaded"] == [] and out["closed"] == []
    assert not apps.autocad.ops


# ================================================================== version_before_change (2B)

def versions(root):
    return project.log(str(root), limit=100)


def test_auto_version_when_active_file_differs_from_last_version(apps, proj):
    apps.state["rhino_on"] = True
    d = apps.rhino.add(proj / "model.3dm", modified=False)
    (proj / "model.3dm").write_bytes(b"3dm v2 saved by the user")
    (proj / "notes.txt").write_text("notes v2", encoding="utf-8")  # another unsaved change
    before = len(versions(proj))
    out = apps_sync.version_before_change("rhino")
    log = versions(proj)
    assert len(log) == before + 1
    newest = log[0]
    assert newest["message"] == apps_sync.AUTO_MESSAGE == "Before Claude's changes"
    assert newest["author"] == "Claude (automatic)"
    assert newest["changed"] == ["model.3dm"] and newest["added"] == [] and newest["deleted"] == []
    assert out["file"] == "model.3dm" and out["project"] == "Villa"
    assert newest["id"].startswith(out["auto_version"]) and len(out["auto_version"]) >= 4
    st = project.status(str(proj))
    assert st["changed"] == ["notes.txt"]  # only that file went into the automatic version
    assert d.saves == 0  # does not save the document in the app


def test_auto_version_happens_once_per_file_per_version(apps, proj):
    apps.state["rhino_on"] = True
    apps.rhino.add(proj / "model.3dm")
    (proj / "model.3dm").write_bytes(b"3dm v2")
    assert apps_sync.version_before_change("rhino") is not None
    n = len(versions(proj))
    (proj / "model.3dm").write_bytes(b"3dm v3 (Claude's first change, saved)")
    assert apps_sync.version_before_change("rhino") is None
    assert apps_sync.version_before_change("rhino") is None
    assert len(versions(proj)) == n


def test_auto_version_again_after_the_user_saves_a_new_version(apps, proj):
    apps.state["rhino_on"] = True
    apps.rhino.add(proj / "model.3dm")
    (proj / "model.3dm").write_bytes(b"3dm v2")
    assert apps_sync.version_before_change("rhino") is not None
    (proj / "model.3dm").write_bytes(b"3dm v3")
    project.commit(str(proj), "the user's version")
    (proj / "model.3dm").write_bytes(b"3dm v4")
    out = apps_sync.version_before_change("rhino")
    assert out is not None and out["file"] == "model.3dm"
    log = versions(proj)
    assert [v["message"] for v in log[:3]] == [apps_sync.AUTO_MESSAGE, "the user's version",
                                               apps_sync.AUTO_MESSAGE]


def test_auto_version_is_per_file(apps, proj):
    apps.acad_on()
    apps.autocad.add(proj / "plans" / "ground.dwg", active=True)
    (proj / "plans" / "ground.dwg").write_bytes(b"ground v2")
    (proj / "house.rvt").write_bytes(b"rvt v2")
    a = apps_sync.version_before_change("autocad")
    assert a is not None and a["file"] == "plans/ground.dwg"
    apps.state["revit_on"] = True
    apps.revit.add(proj / "house.rvt")
    b = apps_sync.version_before_change("revit")
    assert b is not None and b["file"] == "house.rvt"
    log = versions(proj)
    assert log[0]["changed"] == ["house.rvt"] and log[1]["changed"] == ["plans/ground.dwg"]


def test_no_auto_version_when_file_unchanged(apps, proj):
    apps.state["rhino_on"] = True
    apps.rhino.add(proj / "model.3dm")
    n = len(versions(proj))
    assert apps_sync.version_before_change("rhino") is None
    assert len(versions(proj)) == n


def test_no_auto_version_for_a_document_outside_any_project(apps, proj, tmp_path):
    apps.state["rhino_on"] = True
    apps.rhino.add(tmp_path / "elsewhere" / "site.3dm")
    assert apps_sync.version_before_change("rhino") is None
    assert not (tmp_path / "elsewhere" / ".archgit").exists()  # never starts a project


def test_no_auto_version_for_a_never_saved_document(apps, proj):
    apps.state["rhino_on"] = True
    apps.rhino.add("", modified=True)
    assert apps_sync.version_before_change("rhino") is None


def test_no_auto_version_when_app_not_running(apps, proj):
    for app in apps_sync.APPS:
        assert apps_sync.version_before_change(app) is None


def test_no_auto_version_and_no_raise_when_the_app_errors(apps, proj, monkeypatch):
    apps.state["rhino_on"] = True
    (proj / "model.3dm").write_bytes(b"3dm v2")

    def boom(op, timeout=120, **params):
        raise RuntimeError("bridge crashed")

    monkeypatch.setattr(rhino, "call", boom)
    n = len(versions(proj))
    assert apps_sync.version_before_change("rhino") is None
    assert len(versions(proj)) == n


def test_no_raise_for_an_unknown_app_name(apps):
    assert apps_sync.version_before_change("sketchup") is None


def test_no_raise_when_the_project_is_broken(apps, proj):
    apps.state["rhino_on"] = True
    apps.rhino.add(proj / "model.3dm")
    (proj / "model.3dm").write_bytes(b"3dm v2")
    (proj / ".archgit" / "project.json").write_text("{not json", encoding="utf-8")
    import shutil
    shutil.rmtree(proj / ".archgit" / "objects")
    assert apps_sync.version_before_change("rhino") is None


def test_auto_version_leaves_no_loose_files_in_the_project(apps, proj):
    apps.state["rhino_on"] = True
    apps.rhino.add(proj / "model.3dm")

    def listing():
        return sorted(p.relative_to(proj).as_posix() for p in proj.rglob("*")
                      if ".archgit" not in p.relative_to(proj).parts)

    (proj / "model.3dm").write_bytes(b"3dm v2")
    before = listing()
    assert apps_sync.version_before_change("rhino") is not None
    assert listing() == before
    assert project.status(str(proj))["added"] == []

