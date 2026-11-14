# -*- coding: utf-8 -*-
"""ArchApps for Revit: the request handler run by the ArchApps add-in (IronPython 3.4).

The add-in calls handle(request_json, uiapp) on Revit's main thread for each
request and sends the returned JSON back. Every change is one transaction, so
Ctrl+Z in Revit undoes it.
"""
import json
import sys
import traceback
from io import StringIO

import System
from Autodesk.Revit import DB, UI

COMMON = ["Walls", "Doors", "Windows", "Rooms", "Floors", "Roofs", "Ceilings", "Stairs",
          "Columns", "StructuralColumns", "Furniture", "Sheets", "Views", "Levels", "Grids"]


def active(uiapp):
    uidoc = uiapp.ActiveUIDocument
    doc = uidoc.Document if uidoc is not None else None
    return uidoc, doc


def need_doc(uiapp):
    uidoc, doc = active(uiapp)
    if doc is None:
        raise Exception("No project is open in Revit. Ask the user to open one.")
    return uidoc, doc


def eid(i):
    try:
        return DB.ElementId(System.Int64(int(i)))   # Revit 2024+
    except Exception:
        return DB.ElementId(System.Int32(int(i)))   # Revit 2023


def idval(element_id):
    try:
        return int(element_id.Value)
    except Exception:
        return int(element_id.IntegerValue)


def name_of(el):
    try:
        return DB.Element.Name.GetValue(el)
    except Exception:
        try:
            return el.Name
        except Exception:
            return ""


def pval(p):
    if p is None or not p.HasValue:
        return None
    if p.StorageType == DB.StorageType.String:
        return p.AsString()
    v = p.AsValueString()
    if v is not None:
        return v
    if p.StorageType == DB.StorageType.Integer:
        return p.AsInteger()
    if p.StorageType == DB.StorageType.Double:
        return p.AsDouble()
    return idval(p.AsElementId())


def category(name):
    key = name.strip().replace(" ", "")
    for cand in ("OST_" + key, "OST_" + key + "s", key):
        if hasattr(DB.BuiltInCategory, cand):
            return getattr(DB.BuiltInCategory, cand)
    raise Exception("Unknown category '%s'. Try for example: %s" % (name, ", ".join(COMMON)))


def collect(doc, name):
    return DB.FilteredElementCollector(doc).OfCategory(category(name)).WhereElementIsNotElementType()


def describe(doc, el, params):
    d = {"id": idval(el.Id), "name": name_of(el)}
    try:
        t = doc.GetElement(el.GetTypeId())
        if t is not None:
            d["type"] = name_of(t)
    except Exception:
        pass
    try:
        lvl = doc.GetElement(el.LevelId)
        if lvl is not None:
            d["level"] = lvl.Name
    except Exception:
        pass
    if isinstance(el, DB.ViewSheet):
        d["sheet_number"] = el.SheetNumber
    for pn in params:
        d[pn] = pval(el.LookupParameter(pn))
    return d


def safe(v, depth=0):
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if depth > 6:
        return str(v)
    if isinstance(v, dict):
        return dict((str(k), safe(x, depth + 1)) for k, x in v.items())
    if isinstance(v, (list, tuple, set)):
        return [safe(x, depth + 1) for x in v]
    if isinstance(v, DB.ElementId):
        return idval(v)
    return str(v)


# ------------------------------------------------------------------ operations
def op_status(uiapp, b):
    uidoc, doc = active(uiapp)
    return {"revit_version": str(uiapp.Application.VersionNumber),
            "document": doc.Title if doc is not None else None}


def op_info(uiapp, b):
    uidoc, doc = active(uiapp)
    if doc is None:
        return {"revit_version": str(uiapp.Application.VersionNumber), "document": None}
    counts = {}
    for c in COMMON:
        try:
            counts[c] = collect(doc, c).GetElementCount()
        except Exception:
            pass
    levels = sorted(DB.FilteredElementCollector(doc).OfClass(DB.Level), key=lambda l: l.Elevation)
    return {
        "title": doc.Title,
        "path": doc.PathName or "(not saved yet)",
        "revit_version": str(uiapp.Application.VersionNumber),
        "workshared": bool(doc.IsWorkshared),
        "levels": [l.Name for l in levels],
        "counts": counts,
    }


def op_query(uiapp, b):
    uidoc, doc = need_doc(uiapp)
    limit = int(b.get("limit", 500))
    params = b.get("parameters") or []
    items, total = [], 0
    for el in collect(doc, b["category"]):
        total += 1
        if len(items) < limit:
            items.append(describe(doc, el, params))
    return {"total": total, "returned": len(items), "elements": items}


def op_set_parameters(uiapp, b):
    uidoc, doc = need_doc(uiapp)
    dry = bool(b.get("dry_run", True))
    plan, problems = [], []
    for ch in b.get("changes", []):
        el = doc.GetElement(eid(ch["id"]))
        p = el.LookupParameter(ch["parameter"]) if el is not None else None
        if p is None:
            problems.append({"id": ch["id"], "problem": "element or parameter not found"})
        elif p.IsReadOnly:
            problems.append({"id": ch["id"], "problem": "parameter is read-only"})
        else:
            plan.append((el, p, ch))
    preview = [{"id": c["id"], "name": name_of(e), "parameter": c["parameter"],
                "old": pval(p), "new": c["value"]} for e, p, c in plan]
    if dry:
        return {"dry_run": True, "will_change": len(plan), "preview": preview[:50], "problems": problems}
    t = DB.Transaction(doc, "Claude: set parameters")
    t.Start()
    try:
        for el, p, ch in plan:
            v = ch["value"]
            if p.StorageType == DB.StorageType.String:
                p.Set(str(v))
            elif p.StorageType == DB.StorageType.Integer and not isinstance(v, str):
                p.Set(int(v))
            elif not p.SetValueString(str(v)):
                raise Exception("Revit refused the value '%s' for element %s" % (v, ch["id"]))
        t.Commit()
    except Exception:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        raise
    return {"dry_run": False, "changed": len(plan), "problems": problems}


def op_run(uiapp, b):
    uidoc, doc = active(uiapp)
    ns = {"doc": doc, "uidoc": uidoc, "uiapp": uiapp, "DB": DB, "UI": UI, "System": System,
          "result": None}
    tname = b.get("transaction") or ""
    if tname and doc is None:
        raise Exception("No project is open in Revit. Ask the user to open one.")
    buf, old = StringIO(), sys.stdout
    t = DB.Transaction(doc, "Claude: " + tname) if tname else None
    if t is not None:
        t.Start()
    sys.stdout = buf
    try:
        exec(compile(b["code"], "<claude>", "exec"), ns)
        if t is not None:
            t.Commit()
    except Exception:
        if t is not None and t.HasStarted() and not t.HasEnded():
            t.RollBack()
        raise
    finally:
        sys.stdout = old
    return {"result": safe(ns.get("result")), "output": buf.getvalue()[-8000:]}


OPS = {"ping": op_status, "status": op_status, "info": op_info, "query": op_query,
       "set_parameters": op_set_parameters, "run": op_run}


def handle(raw, uiapp):
    try:
        req = json.loads(raw)
        op = OPS.get(req.get("op"))
        if op is None:
            raise Exception("Unknown request: %s" % req.get("op"))
        return json.dumps({"ok": True, "data": op(uiapp, req)})
    except Exception:
        return json.dumps({"ok": False, "error": traceback.format_exc()})
