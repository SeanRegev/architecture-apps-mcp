# -*- coding: utf-8 -*-
"""ArchApps bridge for Revit (a pyRevit extension).

What it does: lets Claude read and edit the open Revit project through the
architecture-apps plugin, using pyRevit Routes (a local web address that only
this computer can reach). Every change is one transaction, so Ctrl+Z undoes it.

Needs: pyRevit installed, this folder added under pyRevit Settings >
Custom Extension Directories, and pyRevit Settings > Routes switched on.
"""
import json
import sys
import traceback

from pyrevit import DB, HOST_APP, UI, revit, routes

try:
    from StringIO import StringIO
except ImportError:
    from io import StringIO

api = routes.API("arch-apps")

COMMON = ["Walls", "Doors", "Windows", "Rooms", "Floors", "Roofs", "Ceilings", "Stairs",
          "Columns", "StructuralColumns", "Furniture", "Sheets", "Views", "Levels", "Grids"]


def ok(data):
    return routes.make_response(data={"ok": True, "data": data})


def fail():
    return routes.make_response(data={"ok": False, "error": traceback.format_exc()})


def body(request):
    d = request.data
    if isinstance(d, dict):
        return d
    return json.loads(d) if d else {}


def eid(i):
    try:
        import System
        return DB.ElementId(System.Int64(int(i)))
    except Exception:
        return DB.ElementId(int(i))


def idval(element_id):
    try:
        return int(element_id.Value)          # Revit 2024+
    except Exception:
        return int(element_id.IntegerValue)   # older versions


def name_of(el):
    try:
        return DB.Element.Name.GetValue(el)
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
    return str(idval(p.AsElementId()))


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


@api.route("/status/")
def status(doc):
    return ok({"revit_version": HOST_APP.version, "document": doc.Title if doc else None})


@api.route("/info/")
def info(doc):
    try:
        if doc is None:
            return ok({"revit_version": HOST_APP.version, "document": None})
        counts = {}
        for c in COMMON:
            try:
                counts[c] = collect(doc, c).GetElementCount()
            except Exception:
                pass
        levels = sorted(DB.FilteredElementCollector(doc).OfClass(DB.Level), key=lambda l: l.Elevation)
        return ok({
            "title": doc.Title,
            "path": doc.PathName or "(not saved yet)",
            "revit_version": HOST_APP.version,
            "workshared": bool(doc.IsWorkshared),
            "levels": [l.Name for l in levels],
            "counts": counts,
        })
    except Exception:
        return fail()


@api.route("/query/", methods=["POST"])
def query(doc, request):
    try:
        b = body(request)
        limit = int(b.get("limit", 500))
        params = b.get("parameters") or []
        items, total = [], 0
        for el in collect(doc, b["category"]):
            total += 1
            if len(items) < limit:
                items.append(describe(doc, el, params))
        return ok({"total": total, "returned": len(items), "elements": items})
    except Exception:
        return fail()


@api.route("/set_parameters/", methods=["POST"])
def set_parameters(doc, request):
    try:
        b = body(request)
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
            return ok({"dry_run": True, "will_change": len(plan), "preview": preview[:50], "problems": problems})
        t = DB.Transaction(doc, "Claude: set parameters")
        t.Start()
        try:
            for el, p, ch in plan:
                v = ch["value"]
                if p.StorageType == DB.StorageType.String:
                    p.Set(u"%s" % v)
                elif p.StorageType == DB.StorageType.Integer and not isinstance(v, (str, type(u""))):
                    p.Set(int(v))
                elif not p.SetValueString(u"%s" % v):
                    raise Exception("Revit refused the value '%s' for element %s" % (v, ch["id"]))
            t.Commit()
        except Exception:
            t.RollBack()
            raise
        return ok({"dry_run": False, "changed": len(plan), "problems": problems})
    except Exception:
        return fail()


def safe(v, depth=0):
    if v is None or isinstance(v, (bool, int, float, str, type(u""))):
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


@api.route("/run/", methods=["POST"])
def run(doc, uidoc, uiapp, request):
    try:
        b = body(request)
        ns = {"doc": doc, "uidoc": uidoc, "uiapp": uiapp, "DB": DB, "UI": UI,
              "revit": revit, "result": None}
        tname = b.get("transaction") or ""
        buf, old = StringIO(), sys.stdout
        t = DB.Transaction(doc, "Claude: " + tname) if tname else None
        if t:
            t.Start()
        sys.stdout = buf
        try:
            exec(compile(b["code"], "<claude>", "exec"), ns)
            if t:
                t.Commit()
        except Exception:
            if t and t.HasStarted() and not t.HasEnded():
                t.RollBack()
            raise
        finally:
            sys.stdout = old
        return ok({"result": safe(ns.get("result")), "output": buf.getvalue()[-8000:]})
    except Exception:
        return fail()
