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

## Building natively

Revit already works the way an architect thinks: use its walls, doors, rooms, tags and views, with the **types and families that are loaded in this project**. Never draw detail lines or a generic model where a real element exists, and never load or invent a type without asking. Name things the way the project does.

```python
# what this project uses: wall, door and window types with how often, levels, title blocks, plan views
import collections
def types(cat):
    n = collections.Counter()
    for e in DB.FilteredElementCollector(doc).OfCategory(cat).WhereElementIsNotElementType():
        t = doc.GetElement(e.GetTypeId())
        if t is not None:
            n[DB.Element.Name.GetValue(t)] += 1
    return dict(n)
B = DB.BuiltInCategory
result = {"walls": types(B.OST_Walls), "doors": types(B.OST_Doors), "windows": types(B.OST_Windows),
          "levels": [(l.Name, round(l.Elevation * 30.48, 1)) for l in DB.FilteredElementCollector(doc).OfClass(DB.Level)],
          "title_blocks": [DB.Element.Name.GetValue(t) for t in DB.FilteredElementCollector(doc)
                           .OfCategory(B.OST_TitleBlocks).WhereElementIsElementType()],
          "plans": [v.Name for v in DB.FilteredElementCollector(doc).OfClass(DB.ViewPlan) if not v.IsTemplate]}
```

```python
# a 5 m wall with a door in it   (transaction_name="Wall with door")
cm = 1 / 30.48
def by_name(collector, name):
    return next((e for e in collector if DB.Element.Name.GetValue(e) == name), None)
level = by_name(DB.FilteredElementCollector(doc).OfClass(DB.Level), "Level 1")
wt = by_name(DB.FilteredElementCollector(doc).OfClass(DB.WallType), "Interior - 10cm")
door = by_name(DB.FilteredElementCollector(doc).OfCategory(DB.BuiltInCategory.OST_Doors).WhereElementIsElementType(), "90 x 210")
if not (level and wt and door):
    result = "use the names from the project"
else:
    line = DB.Line.CreateBound(DB.XYZ(0, 0, level.Elevation), DB.XYZ(500 * cm, 0, level.Elevation))
    wall = DB.Wall.Create(doc, line, wt.Id, level.Id, 280 * cm, 0, False, False)
    if not door.IsActive:
        door.Activate()
    doc.Regenerate()
    d = doc.Create.NewFamilyInstance(DB.XYZ(145 * cm, 0, level.Elevation), door, wall, level,
                                     DB.Structure.StructuralType.NonStructural)
    result = {"wall": str(wall.Id), "door": str(d.Id)}   # wrong swing: d.flipFacing() or d.flipHand()
```

```python
# move a wall 30 cm: doors, joins, rooms and dimensions follow   (transaction_name="Move wall")
wall = doc.GetElement(DB.ElementId(123456))      # the id from revit_query
before = len(list(doc.GetWarnings()))
DB.ElementTransformUtils.MoveElement(doc, wall.Id, DB.XYZ(30 / 30.48, 0, 0))
doc.Regenerate()
result = {"new_warnings": [w.GetDescriptionText() for w in list(doc.GetWarnings())[before:]]}
```

```python
# rooms in every closed space of a level, each with a tag in the plan   (transaction_name="Rooms")
view = doc.ActiveView
level = view.GenLevel
ids = list(doc.Create.NewRooms2(level))
tagged = 0
for i in ids:
    room = doc.GetElement(i)
    p = room.Location.Point
    tag = doc.Create.NewRoomTag(DB.LinkElementId(i), DB.UV(p.X, p.Y), view.Id)
    tagged += 1 if tag else 0
result = {"rooms": len(ids), "tagged": tagged}
```

```python
# a dimension between two parallel walls, face to face   (transaction_name="Dimension")
a, b = doc.GetElement(DB.ElementId(111)), doc.GetElement(DB.ElementId(222))
la, lb = a.Location.Curve, b.Location.Curve
pa = la.Evaluate(0.5, True)
pb = lb.Project(pa).XYZPoint
def facing(wall, towards):                       # the face that looks at the other wall
    faces = list(DB.HostObjectUtils.GetSideFaces(wall, DB.ShellLayerType.Exterior)) + \
            list(DB.HostObjectUtils.GetSideFaces(wall, DB.ShellLayerType.Interior))
    return min(faces, key=lambda r: wall.GetGeometryObjectFromReference(r).Project(towards).Distance)
refs = DB.ReferenceArray()
refs.Append(facing(a, pb))
refs.Append(facing(b, pa))
d = doc.Create.NewDimension(doc.ActiveView, DB.Line.CreateBound(pa, pb), refs)
result = d.ValueString
```

```python
# a sheet with a plan on it   (transaction_name="Sheet")
tb = DB.FilteredElementCollector(doc).OfCategory(DB.BuiltInCategory.OST_TitleBlocks).WhereElementIsElementType().FirstElementId()
view = next((v for v in DB.FilteredElementCollector(doc).OfClass(DB.ViewPlan) if v.Name == "Level 1" and not v.IsTemplate), None)
if view is None:
    result = "no plan with that name"
else:
    sheet = DB.ViewSheet.Create(doc, tb)
    sheet.SheetNumber, sheet.Name = "A-101", "Level 1"
    if DB.Viewport.CanAddViewToSheet(doc, sheet.Id, view.Id):
        o = sheet.Outline
        DB.Viewport.Create(doc, sheet.Id, view.Id, DB.XYZ((o.Min.U + o.Max.U) / 2, (o.Min.V + o.Max.V) / 2, 0))
        result = "on the sheet"
    else:
        result = "this plan is already on another sheet"   # then duplicate the view, if the user wants
```

After every change read the new warnings (as in *move a wall*): overlapping walls, rooms that aren't enclosed and doors that cut nothing are mistakes to fix before you report. Moving a wall in plan also changes sections, elevations and schedules by itself; walls on other floors, and anything that isn't joined or hosted, need their own change.

## Traps

- Internal units are feet. Convert: length `ft * 30.48` = cm; area `sqft * 0.092903` = m2. Or read `AsValueString()` for the value as shown in Revit.
- Element ids: use `revit_query` ids as given. In code, `el.Id.Value` (2024+) or `el.Id.IntegerValue` (older).
- Element name: `DB.Element.Name.GetValue(el)`.
- Parameter names follow the Revit language. In a Hebrew or other localised Revit, built-in names differ; query one element first and check which parameters return values, or use `el.get_Parameter(DB.BuiltInParameter.X)`.
- Workshared models: elements owned by someone else cannot be changed; report which ones failed.
- `doc.Delete(...)` and purge are blocked until the user agrees and you pass `allow_delete=true`.
- A Revit dialog (warnings, "do you want to...") blocks the connection. Ask the user to look at Revit and answer it.
- First change: in a tracked project a version is saved automatically first; otherwise suggest `backup_file` on the path from `revit_info` (not for cloud or central models; there ask them to Save As a local copy).
