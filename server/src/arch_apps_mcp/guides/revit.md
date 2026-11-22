# Revit patterns

Windows only, Revit 2023-2026. The ArchApps add-in connects by itself when Revit opens. Use the structured tools first; fall back to `revit_run_python` for everything else.

## Structured tools

- `revit_info`: title, path, version, levels, counts per category.
- `revit_query(category, parameters, limit)`: e.g. `category="Doors"`, `parameters=["Mark", "Width", "Height", "Fire Rating"]`. Category names are English without spaces: Walls, Doors, Windows, Rooms, Floors, Sheets, Views, Levels, Furniture, StructuralColumns.
- `revit_set_parameters(changes, dry_run)`: always call with `dry_run=true` first, show the user the first 10 lines of the preview and the count, get a yes, then repeat with `dry_run=false`. Values are given as the user would type them in Revit (project units), e.g. `"90"` for a width in cm projects.

Schedule default columns: Mark, Type, Level, Width, Height, Count; sort by Level then Mark. Sheets: numbering A-101, A-102 ...

## revit_run_python

Names available: `doc`, `uidoc`, `uiapp`, `DB` (Autodesk.Revit.DB), `UI`, `System`. Assign the answer to `result`. **Python 3** (IronPython 3.4): f-strings work; the standard library (json, collections, math, os) is available. Give `transaction_name` for anything that changes the model: the code then runs inside one transaction that is rolled back on error and is one Ctrl+Z for the user. Leave it empty for read-only code.

```python
# floor area per apartment (rooms grouped by Department), in m2
import collections
tot = collections.defaultdict(float)
for r in DB.FilteredElementCollector(doc).OfCategory(DB.BuiltInCategory.OST_Rooms):
    if r.Area > 0:
        key = (r.LookupParameter("Department").AsString() or "(none)")
        tot[key] += r.Area * 0.092903  # internal square feet -> m2
result = dict((k, round(v, 2)) for k, v in tot.items())
```

```python
# door schedule   (transaction_name="Door schedule")
s = DB.ViewSchedule.CreateSchedule(doc, DB.ElementId(DB.BuiltInCategory.OST_Doors))
s.Name = "Door Schedule"
want = ["Mark", "Type", "Level", "Width", "Height", "Count"]
fields = dict((f.GetName(doc), f) for f in s.Definition.GetSchedulableFields())
added = []
for w in want:
    if w in fields:
        s.Definition.AddField(fields[w]); added.append(w)
result = {"schedule": s.Name, "columns": added}
```

```python
# rename sheets   (transaction_name="Rename sheets")
n = 0
for sh in DB.FilteredElementCollector(doc).OfClass(DB.ViewSheet):
    if sh.Name.startswith("Unnamed"):
        sh.Name = "Plan " + sh.SheetNumber; n += 1
result = n
```

```python
# export IFC2x3 next to the project   (transaction_name="Export IFC")
import os
opt = DB.IFCExportOptions(); opt.FileVersion = DB.IFCVersion.IFC2x3CV2
folder = os.path.dirname(doc.PathName)
doc.Export(folder, doc.Title + ".ifc", opt)
result = os.path.join(folder, doc.Title + ".ifc")
```

## Traps

- Internal units are feet. Convert: length `ft * 30.48` = cm; area `sqft * 0.092903` = m2. Or read `AsValueString()` for the value as shown in Revit.
- Element ids: use `revit_query` ids as given. In code, `el.Id.Value` (2024+) or `el.Id.IntegerValue` (older).
- Element name: `DB.Element.Name.GetValue(el)`.
- Parameter names follow the Revit language. In a Hebrew or other localised Revit, built-in names differ; query one element first and check which parameters return values, or use `el.get_Parameter(DB.BuiltInParameter.X)`.
- Workshared models: elements owned by someone else cannot be changed; report which ones failed.
- `doc.Delete(...)` and purge are blocked until the user agrees and you pass `allow_delete=true`.
- A Revit dialog (warnings, "do you want to...") blocks the connection. Ask the user to look at Revit and answer it.
- First change: in a tracked project a version is saved automatically first; otherwise suggest `backup_file` on the path from `revit_info` (not for cloud or central models; there ask them to Save As a local copy).
