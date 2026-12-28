"""The real handler file of the Revit add-in, loaded against stand-ins for the Revit API."""
import importlib.util
import json
import sys
import time
import types
from pathlib import Path

import pytest

from arch_apps_mcp.connectors.addons import ADDONS
from arch_apps_mcp.core import files


@pytest.fixture
def fake_revit(monkeypatch):
    """Load the real Revit handler file against stand-ins for the Revit API."""
    class ElementId:
        def __init__(self, v): self.Value = int(v)

    class Param:
        def __init__(self, v): self.v, self.HasValue, self.IsReadOnly, self.StorageType = v, True, False, "String"
        def AsString(self): return self.v
        def Set(self, v): self.v = v

    class El:
        Category = types.SimpleNamespace(Name="Doors")
        def __init__(self, i, name): self.Id, self.Name, self.LevelId, self.params = ElementId(i), name, None, {"Mark": Param("D1")}
        def GetTypeId(self): return None
        def LookupParameter(self, n): return self.params.get(n)

    els = [El(1, "דלת"), El(2, "Door 2")]

    class Collector:
        def __init__(self, doc): pass
        def OfCategory(self, c): return self
        def OfClass(self, c): return iter([])
        def WhereElementIsNotElementType(self): return self
        def GetElementCount(self): return len(els)
        def __iter__(self): return iter(els)

    class Transaction:
        log = []
        def __init__(self, doc, name): self.name, self.state = name, None
        def Start(self): self.state = "started"
        def Commit(self):
            self.state = "done"; Transaction.log.append(("commit", self.name))
            ev = types.SimpleNamespace(GetAddedElementIds=lambda: [ElementId(1)],
                                       GetModifiedElementIds=lambda: [], GetDeletedElementIds=lambda: [ElementId(7)])
            for h in list(Transaction.application.DocumentChanged):
                h(None, ev)
        def RollBack(self): self.state = "done"; Transaction.log.append(("rollback", self.name))
        def HasStarted(self): return self.state is not None
        def HasEnded(self): return self.state == "done"

    class Doc:
        Title, PathName, IsWorkshared = "Tower", "C:/p/Tower.rvt", False
        def GetElement(self, i): return next((e for e in els if e.Id.Value == i.Value), None)

    DB = types.ModuleType("DB")
    DB.ElementId, DB.FilteredElementCollector, DB.Transaction = ElementId, Collector, Transaction
    DB.BuiltInCategory = types.SimpleNamespace(OST_Doors="doors", OST_Walls="walls")
    DB.StorageType = types.SimpleNamespace(String="String", Integer="Integer", Double="Double")
    DB.Element = types.SimpleNamespace(Name=types.SimpleNamespace(GetValue=lambda e: e.Name))
    DB.ViewSheet, DB.Level = type("ViewSheet", (), {}), type("Level", (), {})
    revit_pkg = types.ModuleType("Autodesk.Revit"); revit_pkg.DB, revit_pkg.UI = DB, types.ModuleType("UI")
    system = types.ModuleType("System"); system.Int64 = system.Int32 = int
    for name, mod in (("Autodesk", types.ModuleType("Autodesk")), ("Autodesk.Revit", revit_pkg), ("System", system)):
        monkeypatch.setitem(sys.modules, name, mod)
    spec = importlib.util.spec_from_file_location("arch_apps_revit", ADDONS / "revit" / "arch_apps_revit.py")
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    class Event(list):
        def __iadd__(self, h): self.append(h); return self
        def __isub__(self, h): self.remove(h); return self

    application = types.SimpleNamespace(VersionNumber="2025", DocumentChanged=Event())
    DB.Transaction.application = application
    uiapp = types.SimpleNamespace(Application=application,
                                  ActiveUIDocument=types.SimpleNamespace(Document=Doc(), ActiveView=None))
    call = lambda req: json.loads(mod.handle(json.dumps(req), uiapp))
    return call, els, Transaction, (DB, uiapp)


def test_revit_capture(fake_revit, tmp_path, monkeypatch):
    call, els, T, (DB, uiapp) = fake_revit
    view = types.SimpleNamespace(Name="Level 1", ViewType="FloorPlan", CanBePrinted=True, Id=1, IsTemplate=False)
    uiapp.ActiveUIDocument.ActiveView = view

    class Opts:
        def SetViewsAndSheets(self, ids): self.ids = ids
    DB.ImageExportOptions = Opts
    for n in ("ExportRange", "ZoomFitType", "FitDirectionType", "ImageResolution", "ImageFileType"):
        setattr(DB, n, types.SimpleNamespace(SetOfViews=1, FitToPage=1, Horizontal=1, DPI_150=1, PNG=1))

    def export(o):  # Revit adds the view type and name to the file name
        Path(o.FilePath + " - Floor Plan - Level 1.png").write_bytes(b"\x89PNG")
    type(uiapp.ActiveUIDocument.Document).ExportImage = lambda self, o: export(o)
    import System
    System.IO = types.SimpleNamespace(Path=types.SimpleNamespace(GetTempPath=lambda: str(tmp_path)))
    gen = types.ModuleType("System.Collections.Generic"); gen.List = {DB.ElementId: list}
    monkeypatch.setitem(sys.modules, "System.Collections", types.ModuleType("System.Collections"))
    monkeypatch.setitem(sys.modules, "System.Collections.Generic", gen)
    out = call({"op": "capture", "size": 800})
    assert out["ok"], out
    assert Path(out["data"]["path"]).name.endswith("Level 1.png") and out["data"]["view"] == "Level 1"
    assert files.take_image(out["data"]["path"]) == b"\x89PNG" and not Path(out["data"]["path"]).exists()
    view.CanBePrinted = False
    assert "can't make a picture" in call({"op": "capture"})["error"]


def test_revit_handler(fake_revit):
    call, els, T, _ = fake_revit
    assert call({"op": "status"}) == {"ok": True, "data": {"revit_version": "2025", "document": "Tower"}}
    q = call({"op": "query", "category": "Doors", "parameters": ["Mark"]})["data"]
    assert q["total"] == 2 and q["elements"][0] == {"id": 1, "name": "דלת", "Mark": "D1"}
    dry = call({"op": "set_parameters", "dry_run": True, "changes": [{"id": 1, "parameter": "Mark", "value": "D9"}]})
    assert dry["data"]["will_change"] == 1 and els[0].params["Mark"].v == "D1"
    call({"op": "set_parameters", "dry_run": False, "changes": [{"id": 1, "parameter": "Mark", "value": "D9"}]})
    assert els[0].params["Mark"].v == "D9" and T.log[-1] == ("commit", "Claude: set parameters")
    run = call({"op": "run", "code": "print('hi')\nresult = {'t': doc.Title}", "transaction": ""})
    assert run["data"]["result"] == {"t": "Tower"} and run["data"]["output"] == "hi\n"
    made = call({"op": "run", "code": "result = 1", "transaction": "Add door"})["data"]
    assert made["changes"] == {"added": {"Doors": 1}, "modified": {}, "deleted": 1}
    bad = call({"op": "run", "code": "1/0", "transaction": "x"})
    assert bad["ok"] is False and "ZeroDivisionError" in bad["error"] and T.log[-1] == ("rollback", "Claude: x")
    assert call({"op": "query", "category": "Nonsense"})["ok"] is False


def test_revit_drops_a_request_that_comes_too_late(fake_revit):
    call, els, T, _ = fake_revit
    before = len(T.log)
    change = {"op": "set_parameters", "dry_run": False, "changes": [{"id": 1, "parameter": "Mark", "value": "D9"}]}
    late = call(dict(change, start_by=time.time() - 1))
    assert late["ok"] is False and "dropped; nothing was changed" in late["error"]
    assert els[0].params["Mark"].v == "D1" and len(T.log) == before
    assert call(dict(change, start_by=time.time() + 60))["ok"] is True and els[0].params["Mark"].v == "D9"
