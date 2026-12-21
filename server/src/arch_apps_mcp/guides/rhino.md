# Rhino patterns

Works on Windows and Mac. The ArchApps plugin connects by itself when Rhino opens. `rhino_run_python` runs inside Rhino with `Rhino`, `rs` (rhinoscriptsyntax), `sc` (scriptcontext), `doc`, `System` and `show` already available. Assign the answer to `result`. Each run is one Undo step.

## Build live, part by part

Rhino only repaints when a script ends, so a whole model built in one script pops in at once. To let the user watch it grow, call `show()` after each part: it repaints the viewport right away. `show(0.4)` also pauses 0.4 s so the step is visible.

```python
rs.EnableRedraw(True)
body = rs.AddSphere((0, 0, 40), 25); show(0.4)
head = rs.AddSphere((30, 0, 60), 14); show(0.4)
for x, y in [(-12, -10), (-12, 10), (12, -10), (12, 10)]:
    rs.AddCylinder((x, y, 0), 25, 4); show(0.2)
result = "done"
```

Default to live building for anything the user will watch being made (models, massing, a demo). For a large batch job (renaming 300 layers, exporting) skip `show()`: it is faster. Split a big model into a few scripts by stage (base, walls, roof, details) and capture the view after each stage, rather than dozens of tiny calls.

**Write Python 2.7-compatible code**: no f-strings, use `"%s" % x` or `.format()`; `print("x")` with one argument is fine. Rhino may run it in IronPython.

## Reading

```python
# objects per layer and type
import collections
c = collections.Counter()
for o in doc.Objects:
    c[(doc.Layers[o.Attributes.LayerIndex].FullPath, str(o.ObjectType))] += 1
result = [{"layer": k[0], "type": k[1], "count": v} for k, v in c.most_common(60)]
```

```python
# model size
bb = rs.BoundingBox(rs.AllObjects())
result = {"units": str(doc.ModelUnitSystem),
          "size": [bb[6].X - bb[0].X, bb[6].Y - bb[0].Y, bb[6].Z - bb[0].Z]} if bb else None
```

After any geometry change call `rhino_capture_view` and look. To frame it first: `rhino_run_command("_Zoom _All _Extents")`; to pick a view: `rhino_run_command("_-SetView _World _Top")` or `_Perspective`.

## Changing

```python
# standard layers with colours
import System.Drawing as SD
for name, rgb in [("A-WALL-EXT", (0, 0, 0)), ("A-WALL-INT", (120, 120, 120)),
                  ("A-DOOR", (200, 0, 200)), ("A-WINDOW", (0, 120, 255)), ("A-FURN", (255, 140, 0))]:
    if not rs.IsLayer(name):
        rs.AddLayer(name, SD.Color.FromArgb(*rgb))
result = rs.LayerNames()
```

```python
# walls: extrude closed footprint curves on a layer to 280 cm
made = 0
for cid in rs.ObjectsByLayer("A-WALL-EXT") or []:
    if rs.IsCurve(cid) and rs.IsCurveClosed(cid):
        path = rs.AddLine((0, 0, 0), (0, 0, 280))
        srf = rs.ExtrudeCurve(cid, path)
        rs.CapPlanarHoles(srf)
        rs.ObjectLayer(srf, "A-WALL-EXT")
        rs.HideObject(path)  # tidy up the helper line
        made += 1
result = made
```

```python
# rename layers with a prefix
n = 0
for l in doc.Layers:
    if not l.IsDeleted and l.Name.lower().startswith("wall"):
        l.Name = "A-" + l.Name
        n += 1
result = n
```

## Traps

- Units: check `doc.ModelUnitSystem`; the user's standard is centimetres. Do not rescale a model without asking.
- Commands in `rhino_run_command` need `_` (English) and `-` (no dialog) prefixes: `_-Export "C:/x/plan.dwg" _Enter`. A command that opens a dialog blocks the connection.
- Export for AutoCAD: select what is needed (`rs.SelectObjects`), then `_-Export "path.dwg" _Enter`. Paths use forward slashes and quotes.
- `rs.DeleteObject(s)`, `_Delete`, `_Purge` are blocked until the user agrees and you pass `allow_delete=true`. Prefer hiding or moving to a `_to-check` layer.
- Grasshopper: the bridge does not edit definitions. Describe the definition step by step, or build the geometry directly in Rhino.
- If Rhino isn't connected, `rhino_*` tools say so. Usually Rhino was open before Claude's plugin was in place: ask the user once to quit Rhino completely (Mac: Cmd+Q) and open it again. `busy` means it is connected but in the middle of a command: ask them to finish it or press Esc. Never keep asking for a Python file or a command (see `app_guide("setup")`).
