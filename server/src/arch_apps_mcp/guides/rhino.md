# Rhino patterns

Works on Windows and Mac. The ArchApps plugin connects by itself when Rhino opens. `rhino_run_python` runs inside Rhino with `Rhino`, `rs` (rhinoscriptsyntax), `sc` (scriptcontext), `doc`, `System` and `show` already available. Assign the answer to `result`. Each run is one Undo step.

## Build live, part by part

Rhino only repaints when a script ends, so a whole model built in one script pops in at once. To let the user watch it grow, call `show()` after each part: it repaints the viewport right away. `show(0.4)` also pauses 0.4 s so the step is visible.

```python
# a slab, then the walls one after another (cm)
rs.EnableRedraw(True)
def box(x, y, z, dx, dy, dz, layer):
    b = Rhino.Geometry.Box(Rhino.Geometry.BoundingBox(x, y, z, x + dx, y + dy, z + dz))
    if not rs.IsLayer(layer):
        rs.AddLayer(layer)
    i = doc.Objects.AddBrep(b.ToBrep())
    rs.ObjectLayer(i, layer)
    show(0.3)
    return i
box(0, 0, -20, 700, 500, 20, "A-SLAB")
box(0, 0, 0, 700, 25, 280, "A-WALL-EXT")
box(0, 475, 0, 700, 25, 280, "A-WALL-EXT")
box(0, 25, 0, 25, 450, 280, "A-WALL-EXT")
box(675, 25, 0, 25, 450, 280, "A-WALL-EXT")
result = "slab and four walls"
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

```python
# how this model is organised: layers in use, blocks, dimension styles, layouts, units
import collections
used = collections.Counter(doc.Layers[o.Attributes.LayerIndex].FullPath for o in doc.Objects)
result = {"units": str(doc.ModelUnitSystem), "tolerance": doc.ModelAbsoluteTolerance,
          "layers": dict(used),
          "blocks": dict((d.Name, len(d.GetReferences(0))) for d in doc.InstanceDefinitions if not d.IsDeleted),
          "dimension_styles": [d.Name for d in doc.DimStyles if not d.IsDeleted],
          "current_dimension_style": doc.DimStyles.Current.Name,
          "sheets": [v.PageName for v in doc.Views.GetPageViews()]}
```

Run that before the first change, and use the layers, blocks and styles it shows.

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
# walls: closed footprints on a layer become closed solids 280 cm high
made, skipped = 0, 0
for o in doc.Objects.FindByLayer("A-WALL-EXT") or []:
    c = o.Geometry
    if not isinstance(c, Rhino.Geometry.Curve):
        continue
    e = Rhino.Geometry.Extrusion.Create(c, 280.0, True) if c.IsClosed and c.IsPlanar() else None
    if e is None:
        skipped += 1
        continue
    if e.GetBoundingBox(True).Max.Z - c.GetBoundingBox(True).Max.Z < 1:   # it went down: turn it up
        e = Rhino.Geometry.Extrusion.Create(c, -280.0, True)
    doc.Objects.AddExtrusion(e, o.Attributes)
    made += 1
result = {"walls": made, "open or bent outlines left alone": skipped}
```

```python
# cut a window opening through a wall: wall = its id, the opening box goes right through the wall
def cut_opening(wall, x, y, z, dx, dy, dz):
    g = rs.coercebrep(wall)
    hole = Rhino.Geometry.Box(Rhino.Geometry.BoundingBox(x, y, z, x + dx, y + dy, z + dz)).ToBrep()
    parts = Rhino.Geometry.Brep.CreateBooleanDifference(g, hole, doc.ModelAbsoluteTolerance)
    if not parts or len(parts) != 1 or not parts[0].IsSolid:
        return False                       # leave the wall as it was and look why
    parts[0].MergeCoplanarFaces(doc.ModelAbsoluteTolerance)
    return doc.Objects.Replace(wall, parts[0])
# e.g. cut_opening(wall_id, 200, -5, 90, 150, 35, 130) : 150 wide, sill at 90, 130 high, in a 25 cm wall
result = "ready"
```

```python
# a door drawn in plan as a block (opening w, wall th): frame, leaf, swing. Its corner is the hinge
# corner on the face it opens towards; it opens to the left of its direction
import math
G = Rhino.Geometry
def door_block(w, th):
    name = "DOOR-%dx%d" % (w, th)
    old = doc.InstanceDefinitions.Find(name)
    if old is not None:
        return old.Index
    c = w - 10.0
    def rect(x0, y0, x1, y1):
        return G.Polyline([G.Point3d(x0, y0, 0), G.Point3d(x1, y0, 0), G.Point3d(x1, y1, 0),
                           G.Point3d(x0, y1, 0), G.Point3d(x0, y0, 0)]).ToNurbsCurve()
    arc = G.Arc(G.Circle(G.Plane(G.Point3d(5, 0, 0), G.Vector3d.ZAxis), c), math.pi / 2)
    parts = [rect(0, 0, 5, -th), rect(w - 5, 0, w, -th), rect(5, 0, 9, c),
             G.LineCurve(G.Point3d(5, 0, 0), G.Point3d(w - 5, 0, 0)),
             G.LineCurve(G.Point3d(5, -th, 0), G.Point3d(w - 5, -th, 0)), G.ArcCurve(arc)]
    look = []
    for p in parts:                        # the block takes the colour of the layer it is put on
        a = Rhino.DocObjects.ObjectAttributes()
        a.LayerIndex = 0
        a.ColorSource = Rhino.DocObjects.ObjectColorSource.ColorFromParent
        look.append(a)
    return doc.InstanceDefinitions.Add(name, "Door in plan", G.Point3d.Origin, parts, look)
def put(index, x, y, angle, layer, mirror=False):
    t = G.Transform.Translation(x, y, 0) * G.Transform.Rotation(angle, G.Point3d.Origin)
    if mirror:
        t = t * G.Transform.Mirror(G.Plane.WorldYZ)
    i = doc.Objects.AddInstanceObject(index, t)
    if not rs.IsLayer(layer):
        rs.AddLayer(layer)
    rs.ObjectLayer(i, layer)
    return i
put(door_block(90, 20), 100, 0, 0, "A-DOOR")
result = "door placed"
```

```python
# real dimensions in the model's own dimension style: parts first, the total further out
G = Rhino.Geometry
def dim(x0, x1, y, line_y):
    d = G.LinearDimension(G.Plane.WorldXY, G.Point2d(x0, y), G.Point2d(x1, y), G.Point2d((x0 + x1) / 2.0, line_y))
    d.DimensionStyleId = doc.DimStyles.Current.Id
    i = doc.Objects.AddLinearDimension(d)
    if not rs.IsLayer("A-DIM"):
        rs.AddLayer("A-DIM")
    rs.ObjectLayer(i, "A-DIM")
xs = [0, 100, 190, 500]
for a, b in zip(xs, xs[1:]):
    dim(a, b, 0, 60)
dim(xs[0], xs[-1], 0, 110)
result = "dimensioned"
```

```python
# room area: closed outlines along the inner wall faces, on layer A-AREA (model in cm)
out = []
for o in doc.Objects.FindByLayer("A-AREA") or []:
    c = o.Geometry
    if isinstance(c, Rhino.Geometry.Curve) and c.IsClosed:
        m = Rhino.Geometry.AreaMassProperties.Compute(c)
        out.append({"room": o.Name, "m2": round(m.Area / 10000.0, 2)})
result = out
```

```python
# an A3 sheet with a locked plan view at 1:100
D = Rhino.Display.DefinedViewportProjection
back = doc.Views.ActiveView
mm = Rhino.RhinoMath.UnitScale(Rhino.UnitSystem.Millimeters, doc.PageUnitSystem)
page = doc.Views.AddPageView("Plan 1-100", 420 * mm, 297 * mm)
P = Rhino.Geometry.Point2d
detail = page.AddDetailView("Plan", P(15 * mm, 30 * mm), P(405 * mm, 285 * mm), D.Top)
page.SetActiveDetail(detail.Id)
detail.Viewport.ZoomExtents()
detail.CommitViewportChanges()
detail.DetailGeometry.IsProjectionLocked = True
detail.DetailGeometry.SetScale(100.0, Rhino.UnitSystem.Millimeters, 1.0, Rhino.UnitSystem.Millimeters)
detail.CommitChanges()
page.SetPageAsActive()
doc.Views.ActiveView = back
result = "sheet ready"
```

**Moving a wall:** move the solid, its openings go with it. Then stretch the walls that join it (move their end faces, or rebuild them from the footprint), move the door and window blocks in it, and update the plan, dimensions and room outline. **Plans and sections of a model:** a clipping plane at 120 cm (`doc.Objects.AddClippingPlane`) for looking, `_-Make2D` on a named view for a drawing. Put the result on its own `2D` layers next to the model, cut lines heavier than lines beyond, and add the doors, dimensions and titles there. A Make2D doesn't follow the model: after a change, make it again and say so.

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

- Solids should be closed (`IsSolid`) and overlap nothing: a wall that isn't closed breaks sections, booleans and areas later. Use the smallest number of clean solids, not a pile of surfaces.

- Units: check `doc.ModelUnitSystem`; the user's standard is centimetres. Do not rescale a model without asking. The numbers in these recipes are centimetres: convert them if the model is in mm or m.
- Commands in `rhino_run_command` need `_` (English) and `-` (no dialog) prefixes: `_-Export "C:/x/plan.dwg" _Enter`. A command that opens a dialog blocks the connection.
- Export for AutoCAD: select what is needed (`rs.SelectObjects`), then `_-Export "path.dwg" _Enter`. Paths use forward slashes and quotes.
- `rs.DeleteObject(s)`, `_Delete`, `_Purge` are blocked until the user agrees and you pass `allow_delete=true`. Prefer hiding or moving to a `_to-check` layer.
- Grasshopper: the bridge does not edit definitions. Describe the definition step by step, or build the geometry directly in Rhino.
- If Rhino isn't connected, `rhino_*` tools say so. Usually Rhino was open before Claude's plugin was in place: ask the user once to quit Rhino completely (Mac: Cmd+Q) and open it again. `busy` means it is connected but in the middle of a command: ask them to finish it or press Esc. Never ask for a Python file or a command.
