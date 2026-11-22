"""Tests for drawing compare (drawing_compare.py), on real Rhino and DXF files and real projects."""
from __future__ import annotations

import builtins
import json
import subprocess
import sys
import textwrap
from pathlib import Path

import ezdxf
import pytest
import rhino3dm as r

from arch_apps_mcp import drawing_compare as dc
from arch_apps_mcp import project as pj
from arch_apps_mcp.drawing_compare import CompareError, Drawing, Layer, Obj
from arch_apps_mcp.project import ProjectError


# ------------------------------------------------------------------ builders

def rhino_file(path: Path, build) -> Path:
    f = r.File3dm()
    build(f)
    assert f.Write(str(path), 7)
    return path


def rhino_edit(src: Path, dst: Path, edit) -> Path:
    f = r.File3dm.Read(str(src))
    edit(f)
    assert f.Write(str(dst), 7)
    return dst


def by_type(d: Drawing) -> dict[str, Obj]:
    return {o.type: o for o in d.objects.values()}


def attrs(f, layer: str, name: str = "") -> r.ObjectAttributes:
    a = r.ObjectAttributes()
    a.LayerIndex = _layer_index(f, layer)
    a.Name = name
    return a


def _layer_index(f, name: str) -> int:
    for la in f.Layers:
        if la.FullPath == name or la.Name == name:
            return la.Index
    raise KeyError(name)


def base_rhino(f):
    f.Settings.ModelUnitSystem = r.UnitSystem.Centimeters
    f.Layers.AddLayer("Walls", (255, 0, 0, 255))
    f.Layers.AddLayer("קירות", (0, 0, 255, 255))
    f.Layers.AddLayer("Doors", (0, 255, 0, 255))
    f.Objects.AddLine(r.Point3d(0, 0, 0), r.Point3d(100, 0, 0), attrs(f, "Walls", "wall 1"))
    f.Objects.AddLine(r.Point3d(0, 50, 0), r.Point3d(100, 50, 0), attrs(f, "Walls"))
    f.Objects.AddCircle(r.Circle(r.Point3d(50, 50, 0), 10), attrs(f, "קירות"))
    f.Objects.AddBrep(r.Brep.CreateFromBox(r.Box(r.BoundingBox(0, 0, 0, 10, 10, 10))),
                      attrs(f, "Doors"))


def dxf_doc():
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 4
    doc.layers.add("A-WALL", color=1)
    doc.layers.add("A-DOOR", color=3)
    doc.layers.add("טקסט", color=5)
    return doc


def dxf_save(doc, path: Path, fmt: str = "asc") -> Path:
    doc.saveas(str(path), fmt=fmt)
    return path


def load_file(kind: str, path: Path) -> Drawing:
    return dc.load(kind, path.read_bytes())


BLOCK_SCRIPT = textwrap.dedent("""
    import sys
    import rhino3dm as r
    f = r.File3dm()
    ln = r.LineCurve(r.Point3d(0, 0, 0), r.Point3d(1, 1, 0))
    bp = r.Point3d(0, 0, 0)
    at = r.ObjectAttributes()
    idx = f.InstanceDefinitions.Add("Door", "d", "u", "t", bp, (ln,), (at,))
    d = f.InstanceDefinitions.FindIndex(idx)
    f.Objects.AddInstanceObject(r.InstanceReference(d.Id, r.Transform.Translation(5, 5, 0)))
    pt = r.Point3d(0, 0, 0)
    idx2 = f.InstanceDefinitions.Add("Empty", "d", "u", "t", bp, (r.TextDot("x", pt),), (at,))
    e = f.InstanceDefinitions.FindIndex(idx2)
    f.Objects.AddInstanceObject(r.InstanceReference(e.Id, r.Transform.Translation(9, 9, 0)))
    assert f.Write(sys.argv[1], 7)
""")


# ------------------------------------------------------------------ load: Rhino

def test_load_rhino_types_layers_units(tmp_path):
    def build(f):
        base_rhino(f)
        f.Layers.AddLayer("Exterior", (1, 2, 3, 255))
        child = r.Layer()
        child.Name = "Inner"
        child.ParentLayerId = [la for la in f.Layers if la.Name == "Exterior"][0].Id
        child.Visible = False
        child.Locked = True
        f.Layers.Add(child)
        f.Objects.AddArc(r.Arc(r.Point3d(0, 0, 0), 5, 1.0), attrs(f, "Exterior::Inner"))
        f.Objects.AddPolyline(r.Polyline([r.Point3d(0, 0, 0), r.Point3d(1, 0, 0),
                                          r.Point3d(1, 1, 0)]))
        f.Objects.AddCurve(r.NurbsCurve.CreateControlPointCurve(
            [r.Point3d(0, 0, 0), r.Point3d(1, 3, 0), r.Point3d(2, -1, 0), r.Point3d(3, 0, 0)], 3))
        f.Objects.AddSphere(r.Sphere(r.Point3d(0, 0, 0), 2))
        f.Objects.AddSurface(r.PlaneSurface(r.Plane.WorldXY(), r.Interval(0, 1), r.Interval(0, 1)))
        f.Objects.AddExtrusion(r.Extrusion.Create(
            r.Circle(r.Point3d(0, 0, 0), 1).ToNurbsCurve(), 3, True))
        f.Objects.AddTextDot("hi", r.Point3d(1, 1, 0))
        f.Objects.AddPoint(r.Point3d(1, 2, 3))
        f.Objects.AddPointCloud(r.PointCloud([r.Point3d(0, 0, 0), r.Point3d(1, 1, 1)]))
        m = r.Mesh()
        for p in ((0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (2, 0, 0)):
            m.Vertices.Add(*p)
        m.Faces.AddFace(0, 1, 2, 3)
        m.Faces.AddFace(1, 4, 2)
        f.Objects.AddMesh(m)
        f.Objects.AddPolyline(r.Polyline([r.Point3d(0, 0, 0), r.Point3d(3, 0, 0)]))

    d = load_file("rhino", rhino_file(tmp_path / "a.3dm", build))
    assert d.kind == "rhino" and d.units == "cm"
    types = sorted(o.type for o in d.objects.values())
    assert types == sorted(["line", "line", "circle", "polysurface", "arc", "polyline", "curve",
                            "surface", "surface", "extrusion", "text dot", "point",
                            "point cloud", "mesh", "polyline"])
    t = by_type(d)
    assert t["line"].layer in ("Walls", "")
    assert t["circle"].layer == "קירות"
    assert t["arc"].layer == "Exterior::Inner"
    names = {o.name for o in d.objects.values()}
    assert "wall 1" in names
    layers = {la.name: la for la in d.layers.values()}
    assert layers["Walls"].color == "#ff0000" and layers["Walls"].visible
    assert layers["Exterior::Inner"].locked and not layers["Exterior::Inner"].visible
    assert layers["Exterior"].color == "#010203"
    # plan lines
    assert len(t["circle"].lines[0]) == 65
    polys = sorted(o.lines for o in d.objects.values() if o.type == "polyline")
    assert polys == [[[(0.0, 0.0), (1.0, 0.0), (1.0, 1.0)]], [[(0.0, 0.0), (3.0, 0.0)]]]
    assert len(t["polysurface"].lines) == 12
    assert t["extrusion"].lines
    assert len(t["point"].lines) == 2 and len(t["text dot"].lines) == 2   # crosses
    assert len(t["mesh"].lines) == 5                                       # outer edges
    assert t["point"].bbox == (1.0, 2.0, 3.0, 1.0, 2.0, 3.0)
    # equal files -> equal fingerprints
    again = load_file("rhino", tmp_path / "a.3dm")
    assert {k: o.shape for k, o in again.objects.items()} == \
        {k: o.shape for k, o in d.objects.items()}


def test_load_rhino_units_and_misc(tmp_path):
    for unit, word in ((r.UnitSystem.Millimeters, "mm"), (r.UnitSystem.Meters, "m"),
                       (r.UnitSystem.Kilometers, "km"), (r.UnitSystem.Inches, "in"),
                       (r.UnitSystem.Feet, "ft"), (r.UnitSystem.Yards, "units")):
        def build(f, unit=unit):
            f.Settings.ModelUnitSystem = unit
        assert load_file("rhino", rhino_file(tmp_path / f"{word}.3dm", build)).units == word


def test_load_rhino_big_mesh_and_point_cap(tmp_path, monkeypatch):
    def build(f):
        m = r.Mesh()
        for i in range(30):
            m.Vertices.Add(i, 0, 0)
            m.Vertices.Add(i, 1, 0)
        for i in range(29):
            m.Faces.AddFace(2 * i, 2 * i + 2, 2 * i + 3, 2 * i + 1)
        f.Objects.AddMesh(m)
        f.Objects.AddCircle(r.Circle(r.Point3d(0, 0, 0), 3))
    monkeypatch.setattr(dc, "_MESH_FACES", 10)
    monkeypatch.setattr(dc, "MAX_POINTS", 10)
    d = load_file("rhino", rhino_file(tmp_path / "m.3dm", build))
    t = by_type(d)
    assert len(t["mesh"].lines) == 1 and len(t["mesh"].lines[0]) == 5      # bbox rectangle
    assert len(t["circle"].lines) == 1 and len(t["circle"].lines[0]) == 5  # cap reached


def test_load_rhino_closed_mesh_is_rectangle(tmp_path):
    def build(f):
        f.Objects.AddMesh(r.Mesh.CreateFromBox(r.Box(r.BoundingBox(0, 0, 0, 2, 3, 4)), 1, 1, 1)
                          if hasattr(r.Mesh, "CreateFromBox") else _closed_mesh())
    d = load_file("rhino", rhino_file(tmp_path / "c.3dm", build))
    (o,) = d.objects.values()
    assert o.type == "mesh" and o.lines == [[(0.0, 0.0), (2.0, 0.0), (2.0, 3.0), (0.0, 3.0),
                                             (0.0, 0.0)]]


def _closed_mesh():
    m = r.Mesh()
    for p in ((0, 0, 0), (2, 0, 0), (0, 3, 0), (0, 0, 4)):
        m.Vertices.Add(*p)
    for a, b, c in ((0, 1, 2), (0, 1, 3), (1, 2, 3), (0, 2, 3)):
        m.Faces.AddFace(a, b, c)
    return m


def test_load_rhino_blocks(tmp_path):
    out = tmp_path / "blk.3dm"
    for _ in range(5):   # rhino3dm's block-definition writer is flaky in a busy process
        if subprocess.run([sys.executable, "-c", BLOCK_SCRIPT, str(out)],
                          capture_output=True).returncode == 0:
            break
    d = load_file("rhino", out)
    blocks = sorted((o for o in d.objects.values()), key=lambda o: o.name)
    assert [(o.type, o.name) for o in blocks] == [("block", "Door"), ("block", "Empty")]
    door, empty = blocks
    assert door.bbox == (5.0, 5.0, 0.0, 6.0, 6.0, 0.0)
    assert door.lines == [[(5.0, 5.0), (6.0, 6.0)]]
    assert empty.bbox[:2] == (9.0, 9.0) and len(empty.lines) == 2          # a cross


def test_rhino_type_fallbacks():
    class G:
        class ObjectType:
            name = "Light"
    assert dc._rhino_type(r, G()) == "light"
    assert dc._rhino_bbox(object()) is None
    assert dc._rhino_lines(r, object(), "line") == ("rect", [])
    assert dc._rhino_lines(r, object(), "hatch") == ("rect", [])
    hatchlike = type("H", (), {"ObjectType": None})()
    assert dc._rhino_type(r, hatchlike) == "h"


def test_load_rhino_unreadable_and_missing_library(monkeypatch):
    with pytest.raises(CompareError) as e:
        dc.load("rhino", b"not a rhino file at all")
    assert str(e.value) == dc.NOTE_UNREADABLE
    with pytest.raises(CompareError, match="couldn't be read"):
        dc.load("pdf", b"x")
    monkeypatch.setattr(r.File3dm, "FromByteArray", staticmethod(lambda data: 1 / 0))
    with pytest.raises(CompareError, match="couldn't be read"):
        dc.load("rhino", b"x")
    real = builtins.__import__

    def fake(name, *a, **k):
        if name.startswith(("rhino3dm", "ezdxf")):
            raise ImportError(name)
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", fake)
    for kind in ("rhino", "dxf"):
        with pytest.raises(CompareError) as e:
            dc.load(kind, b"x")
        assert str(e.value) == dc.NOTE_NO_LIBRARY


def test_load_rhino_reader_failure_after_open(tmp_path, monkeypatch):
    p = rhino_file(tmp_path / "a.3dm", base_rhino)
    monkeypatch.setattr(dc, "_read_rhino", lambda *a: 1 / 0)
    with pytest.raises(CompareError, match="couldn't be read"):
        load_file("rhino", p)

    def boom(*a):
        raise CompareError("plain")
    monkeypatch.setattr(dc, "_read_rhino", boom)
    with pytest.raises(CompareError, match="plain"):
        load_file("rhino", p)


# ------------------------------------------------------------------ diff: Rhino

def test_diff_rhino_moved_changed_added_removed_layers(tmp_path):
    a = rhino_file(tmp_path / "a.3dm", base_rhino)
    old = load_file("rhino", a)
    ids = {o.name or o.type + str(o.bbox[1]): o.id for o in old.objects.values()}

    def edit(f):
        objs = {str(o.Attributes.Id): o for o in f.Objects}
        objs[ids["wall 1"]].Geometry.Translate(r.Vector3d(0, 120, 0))     # moved
        for o in f.Objects:
            if o.Geometry.ObjectType == r.ObjectType.Brep:
                o.Attributes.LayerIndex = _layer_index(f, "Walls")          # changed: layer
            if isinstance(o.Geometry, r.NurbsCurve):
                o.Geometry.Scale(2.0)                                       # changed: shape
        f.Objects.Delete(ids["line50.0"])                                   # removed
        f.Objects.AddPolyline(r.Polyline([r.Point3d(0, 0, 0), r.Point3d(5, 5, 0)]),
                              attrs(f, "Walls"))                            # added
        for la in f.Layers:
            if la.Name == "Walls":
                la.Name = "A-WALL-EXT"                                      # renamed
            if la.Name == "Doors":
                la.Color = (1, 1, 1, 255)
                la.Visible = False
                la.Locked = True
        f.Layers.AddLayer("A-TEXT", (0, 0, 0, 255))

    b = rhino_edit(a, tmp_path / "b.3dm", edit)
    new = load_file("rhino", b)
    assert ids["wall 1"] in new.objects                                    # ids survive
    d = dc.diff_drawings(old, new)
    assert d["units"] == "cm" and d["objects_before"] == 4 and d["objects_after"] == 4
    assert d["counts"] == {"added": 1, "removed": 1, "changed": 2, "moved": 1, "unchanged": 0}
    (mv,) = d["objects"]["moved"]
    assert mv["id"] == ids["wall 1"] and mv["by"] == [0.0, 120.0, 0.0]
    assert mv["distance"] == 120.0 and mv["what"] == [] and mv["type"] == "line"
    assert mv["layer"] == "A-WALL-EXT" and mv["name"] == "wall 1"
    changed = {c["type"]: c["what"] for c in d["objects"]["changed"]}
    assert changed == {"polysurface": ["layer"], "circle": ["shape"]}
    assert d["layers"] == {"added": ["A-TEXT"], "removed": [],
                           "renamed": [{"from": "Walls", "to": "A-WALL-EXT"}],
                           "changed": [{"layer": "Doors",
                                        "what": ["colour", "visibility", "lock"]}]}
    assert d["summary"][0] == "1 added, 1 moved, 2 changed, 1 removed (4 objects now)."
    assert d["summary"][1:5] == ["Layers added: A-TEXT.", "Layer renamed: Walls -> A-WALL-EXT.",
                                 "Layer Doors: colour, visibility and lock changed.",
                                 "A-WALL-EXT: 1 polyline added, 1 line moved 120 cm, "
                                 "1 polysurface changed, 1 line removed."]
    assert d["summary"][5] == "קירות: 1 circle changed."
    assert d["by_layer"][0] == {"layer": "A-WALL-EXT", "added": 1, "removed": 1, "changed": 1,
                                "moved": 1}
    assert dc.object_status(old, new)[ids["wall 1"]] == "moved"
    same = dc.diff_drawings(old, load_file("rhino", a))
    assert same["summary"] == ["Nothing changed in the drawing (4 objects)."]
    assert same["counts"]["unchanged"] == 4 and not same["more"]


# ------------------------------------------------------------------ load: DXF

def test_load_dxf_types_layers(tmp_path):
    doc = dxf_doc()
    doc.layers.get("A-DOOR").off()
    doc.layers.get("טקסט").freeze()
    doc.layers.get("A-WALL").lock()
    doc.layers.add("TRUE", true_color=ezdxf.colors.rgb2int((10, 20, 30)))
    msp = doc.modelspace()
    msp.add_line((0, 0), (10, 0), dxfattribs={"layer": "A-WALL"})
    msp.add_lwpolyline([(0, 0), (1, 0), (1, 1)], format="xy")
    msp.add_polyline2d([(0, 0), (2, 0), (2, 2)])
    msp.add_arc((0, 0), 1, 0, 90)
    msp.add_circle((0, 0), 5)
    msp.add_ellipse((0, 0), (3, 0), 0.5)
    msp.add_spline([(0, 0), (1, 2), (3, 1), (4, 4)])
    msp.add_text("hello", dxfattribs={"insert": (1, 1), "layer": "טקסט"})
    msp.add_mtext("multi")
    msp.add_linear_dim(base=(0, 3), p1=(0, 0), p2=(10, 0)).render()
    msp.add_leader([(0, 0), (2, 2), (4, 2)])
    hatch = msp.add_hatch()
    hatch.paths.add_polyline_path([(0, 0), (2, 0), (2, 2)], is_closed=True)
    blk = doc.blocks.new("DOOR")
    blk.add_line((0, 0), (1, 1))
    blk.add_arc((0, 0), 1, 0, 90)
    doc.blocks.new("EMPTY")
    msp.add_blockref("DOOR", (5, 5))
    msp.add_blockref("EMPTY", (7, 7))
    msp.add_point((3, 3))
    msp.add_solid([(0, 0), (1, 0), (1, 1)])
    msp.add_3dface([(0, 0, 0), (1, 0, 0), (1, 1, 1)])
    pf = msp.add_polyface()
    pf.append_face([(0, 0, 0), (1, 0, 0), (1, 1, 0)])
    mesh = msp.add_mesh()
    with mesh.edit_data() as md:
        md.vertices = [(0, 0, 0), (1, 0, 0), (1, 1, 0)]
        md.faces = [(0, 1, 2)]
    msp.add_xline((0, 0), (1, 0))
    path = dxf_save(doc, tmp_path / "a.dxf")
    d = load_file("dxf", path)
    assert d.kind == "dxf" and d.units == "mm"
    types = sorted(o.type for o in d.objects.values())
    assert types == sorted(["line", "polyline", "polyline", "arc", "circle", "ellipse", "spline",
                            "text", "text", "dimension", "leader", "hatch", "block", "block",
                            "point", "solid", "solid", "mesh", "mesh", "xline"])
    layers = {la.name: la for la in d.layers.values()}
    assert layers["A-WALL"].color == "#ff0000" and layers["A-WALL"].locked
    assert not layers["A-DOOR"].visible and layers["A-DOOR"].color == "#00ff00"
    assert not layers["טקסט"].visible
    assert layers["TRUE"].color == "#0a141e"
    blocks = {o.name: o for o in d.objects.values() if o.type == "block"}
    assert set(blocks) == {"DOOR", "EMPTY"}
    assert len(blocks["DOOR"].lines) == 2 and len(blocks["EMPTY"].lines) == 2   # cross
    t = by_type(d)
    assert t["line"].lines == [[(0.0, 0.0), (10.0, 0.0)]] and t["line"].layer == "A-WALL"
    assert len(t["circle"].lines[0]) <= 65 and t["text"].layer in ("טקסט", "0")
    assert t["mesh"].lines and t["hatch"].lines
    # binary DXF reads the same
    b = load_file("dxf", dxf_save(doc, tmp_path / "b.dxf", fmt="bin"))
    assert {k: o.shape for k, o in b.objects.items()} == {k: o.shape for k, o in d.objects.items()}


def test_load_dxf_units_and_bad(tmp_path):
    for code, word in ((5, "cm"), (6, "m"), (7, "km"), (1, "in"), (2, "ft"), (0, "units"),
                       (14, "units")):
        doc = ezdxf.new("R2018")
        doc.header["$INSUNITS"] = code
        assert load_file("dxf", dxf_save(doc, tmp_path / f"{code}.dxf")).units == word
    with pytest.raises(CompareError) as e:
        dc.load("dxf", b"\x00\x01garbage\xff")
    assert str(e.value) == dc.NOTE_UNREADABLE


def test_dxf_helpers_odd_entities():
    class Odd:
        def dxftype(self):
            return "POLYLINE"

        def get_mode(self):
            raise ValueError
    assert dc._dxf_type(Odd()) == "polyline"
    assert dc._dxf_lines(None, object(), "line", None) == ("rect", [])
    assert dc._shape_text([(102, "{ACAD"), (330, "1"), (102, "}"), (10, 1.0), (8, "L")]) == \
        "10\t1.0"


def test_dxf_mesh_limit_and_cap(tmp_path, monkeypatch):
    doc = dxf_doc()
    msp = doc.modelspace()
    pf = msp.add_polyface()
    for i in range(5):
        pf.append_face([(i, 0, 0), (i + 1, 0, 0), (i + 1, 1, 0)])
    msp.add_circle((0, 0), 5)
    msp.add_point((1, 1))
    monkeypatch.setattr(dc, "_MESH_FACES", 2)
    d = load_file("dxf", dxf_save(doc, tmp_path / "m.dxf"))
    assert len(by_type(d)["mesh"].lines) == 1          # bbox rectangle
    monkeypatch.setattr(dc, "MAX_POINTS", 3)
    d = load_file("dxf", tmp_path / "m.dxf")
    assert all(len(o.lines) == 1 for o in d.objects.values())


def test_dxf_odd_paths(monkeypatch):
    class Prim:
        def __init__(self, empty=False):
            self.is_empty, self.mesh, self.path = empty, None, None

        def vertices(self):
            return [ezdxf.math.Vec3(1, 2, 0)]

    class Path1:
        has_curves = False

        def control_vertices(self):
            return [ezdxf.math.Vec3(4, 4, 0)]

    class P2(Prim):
        def __init__(self):
            super().__init__()
            self.path = type("PP", (), {"sub_paths": lambda s: [Path1()]})()

    fake = type("D", (), {"recursive_decompose": staticmethod(lambda e: e),
                          "to_primitives": staticmethod(lambda e: [Prim(True), Prim(), P2()])})
    how, lines = dc._dxf_lines(fake, [], "line", (0, 0, 0, 1, 1, 0))
    assert how == "lines" and lines == [[(1.0, 2.0)], [(4.0, 4.0), (4.0, 4.0)]]
    empty = type("D", (), {"recursive_decompose": staticmethod(lambda e: e),
                           "to_primitives": staticmethod(lambda e: [])})
    assert dc._dxf_lines(empty, [], "line", None) == ("rect", [])


def test_dxf_entity_failures(tmp_path, monkeypatch):
    doc = dxf_doc()
    doc.modelspace().add_line((0, 0), (1, 0))
    p = dxf_save(doc, tmp_path / "a.dxf")
    from ezdxf import bbox as ebbox
    from ezdxf.entities import Line
    monkeypatch.setattr(ebbox, "extents", lambda *a, **k: 1 / 0)
    monkeypatch.setattr(Line, "export_dxf", lambda self, tw: 1 / 0)
    (o,) = load_file("dxf", p).objects.values()
    assert o.bbox is None and o.lines == [] and o.shape


def test_dxf_bad_units_header(tmp_path, monkeypatch):
    doc = dxf_doc()
    p = dxf_save(doc, tmp_path / "a.dxf")
    from ezdxf.sections.header import HeaderSection
    monkeypatch.setattr(HeaderSection, "get", lambda self, k, d=None: "bad")
    assert load_file("dxf", p).units == "units"


# ------------------------------------------------------------------ diff: DXF

def test_diff_dxf(tmp_path):
    doc = dxf_doc()
    msp = doc.modelspace()
    wall = msp.add_line((0, 0), (100, 0), dxfattribs={"layer": "A-WALL"})
    wall2 = msp.add_line((0, 10), (100, 10), dxfattribs={"layer": "A-WALL"})
    door = msp.add_lwpolyline([(0, 0), (1, 0), (1, 1)], dxfattribs={"layer": "A-DOOR"})
    txt = msp.add_text("hello", dxfattribs={"insert": (1, 1), "layer": "טקסט"})
    gone = msp.add_circle((0, 0), 5)
    old = load_file("dxf", dxf_save(doc, tmp_path / "a.dxf"))
    wall.translate(0, 50, 0)
    wall2.translate(0, 70, 0)
    door.dxf.layer = "A-WALL"
    door.dxf.color = 4                       # colour is not part of the shape
    txt.dxf.text = "שלום"
    gone_id = gone.dxf.handle
    msp.delete_entity(gone)
    msp.add_lwpolyline([(0, 0), (5, 5)], dxfattribs={"layer": "A-WALL"})
    msp.add_lwpolyline([(0, 0), (6, 5)], dxfattribs={"layer": "A-WALL"})
    doc.layers.get("A-DOOR").rename("A-DOOR-NEW")
    doc.layers.get("A-WALL").color = 2
    doc.layers.get("A-WALL").off()
    doc.layers.add("NEW")
    new = load_file("dxf", dxf_save(doc, tmp_path / "b.dxf"))
    d = dc.diff_drawings(old, new)
    assert d["counts"] == {"added": 2, "removed": 1, "changed": 2, "moved": 2, "unchanged": 0}
    moved = {m["id"]: m for m in d["objects"]["moved"]}
    assert moved[wall.dxf.handle]["by"] == [0.0, 50.0, 0.0]
    changed = {c["id"]: c["what"] for c in d["objects"]["changed"]}
    assert changed == {door.dxf.handle: ["layer"], txt.dxf.handle: ["shape"]}
    assert d["layers"]["renamed"] == [{"from": "A-DOOR", "to": "A-DOOR-NEW"}]
    assert d["layers"]["changed"] == [{"layer": "A-WALL", "what": ["colour", "visibility"]}]
    assert d["layers"]["added"] == ["NEW"]
    assert d["summary"] == [
        "2 added, 2 moved, 2 changed, 1 removed (6 objects now).",
        "Layers added: NEW.",
        "Layer renamed: A-DOOR -> A-DOOR-NEW.",
        "Layer A-WALL: colour and visibility changed.",
        "A-WALL: 2 polylines added, 2 lines moved up to 70 mm, 1 polyline changed.",
        "0: 1 circle removed.",
        "טקסט: 1 text changed."]
    st = dc.object_status(old, new)
    assert st[gone_id] == "removed" and len(st) == 7


# ------------------------------------------------------------------ diff: pure rules

def mk(oid, typ="line", layer="L", name="", shape="s", bbox=(0, 0, 0, 1, 1, 0)):
    return Obj(oid, typ, layer, name, shape, bbox)


def drawing(*objs, layers=(), units="m"):
    return Drawing("dxf", units, {o.id: o for o in objs}, {la.id: la for la in layers})


def test_diff_none_sides_and_plurals():
    objs = [mk("1", "mesh"), mk("2", "mesh"), mk("3", "text"), mk("4", "text"),
            mk("5", "polysurface"), mk("6", "polysurface"), mk("7", "subd"), mk("8", "subd"),
            mk("9", "point cloud"), mk("10", "point cloud"), mk("11", "line")]
    lay = Layer("x", "L", "#000000", True, False)
    d = dc.diff_drawings(None, drawing(*objs, layers=[lay]))
    assert d["summary"] == ["11 added (11 objects now).", "Layers added: L.",
                            "L: 2 meshes added, 2 point clouds added, 2 polysurfaces added, "
                            "2 subds added, 2 texts added, 1 line added."]
    assert d["objects_before"] == 0 and d["units"] == "m"
    g = dc.diff_drawings(drawing(mk("1")), None)
    assert g["summary"] == ["1 removed (0 objects now).", "L: 1 line removed."]
    assert g["units"] == "m" and g["objects_after"] == 0
    one = dc.diff_drawings(drawing(mk("1")), drawing(mk("1")))
    assert one["summary"] == ["Nothing changed in the drawing (1 object)."]
    empty = dc.diff_drawings(None, None)
    assert empty["units"] == "units" and empty["counts"]["added"] == 0


def test_diff_moved_rules_and_limits():
    old = drawing(mk("a", bbox=(0, 0, 0, 1, 1, 0)),
                  mk("b", bbox=(0, 0, 0, 1, 1, 0), name="x"),
                  mk("c", bbox=(0, 0, 0, 1, 1, 0)),
                  mk("d", bbox=None),
                  mk("e", bbox=(0, 0, 0, 1, 1, 0)),
                  *[mk(f"z{i}", layer="Z") for i in range(5)])
    new = drawing(mk("a", shape="t", bbox=(3, 4, 0, 4, 5, 0)),                # moved 5
                  mk("b", shape="t", bbox=(1, 0, 0, 2, 1, 0), name="y", layer="M"),
                  mk("c", shape="t", bbox=(0, 0, 0, 2, 1, 0)),                # bigger: changed
                  mk("d", shape="t", bbox=None),                              # no bbox: changed
                  mk("e", shape="t", bbox=(0, 0, 0, 1, 1, 0)),                # same place
                  *[mk(f"z{i}", layer="Z", shape="t", bbox=(0, 0, 0, 1, 1, 0)) for i in range(5)])
    d = dc.diff_drawings(old, new, limit=2)
    assert d["counts"]["moved"] == 2 and d["counts"]["changed"] == 8
    m = {e["id"]: e for e in d["objects"]["moved"]}
    assert m["a"]["by"] == [3.0, 4.0, 0.0] and m["a"]["distance"] == 5.0 and m["a"]["what"] == []
    assert m["b"]["what"] == ["layer", "name"] and m["b"]["layer"] == "M"
    assert len(d["objects"]["changed"]) == 2 and d["more"]
    assert [e["id"] for e in d["objects"]["changed"]] == ["c", "d"]
    assert d["summary"][1] == "L: 3 lines changed, 1 line moved 5 m." or \
        d["summary"][1].startswith("Z:")
    assert d["by_layer"][0]["layer"] == "Z"
    st = dc.object_status(old, new)
    assert st == {"a": "moved", "b": "moved", "c": "changed", "d": "changed", "e": "changed",
                  **{f"z{i}": "changed" for i in range(5)}}
    assert dc.diff_drawings(old, new, limit=0)["objects"]["moved"] == []


def test_diff_summary_cap_and_layer_lines_first():
    old_layers = [Layer(str(i), f"L{i}", "#000000", True, False) for i in range(6)]
    new_layers = [Layer(str(i), f"N{i}", "#000000", True, False) for i in range(6)]
    objs = [mk(str(i), layer=f"N{i % 3}") for i in range(9)]
    d = dc.diff_drawings(drawing(layers=old_layers), drawing(*objs, layers=new_layers))
    assert len(d["summary"]) == 8
    assert d["summary"][1:7] == [f"Layer renamed: L{i} -> N{i}." for i in range(6)]
    assert d["summary"][7] == "N0: 3 lines added."
    removed = dc.diff_drawings(drawing(layers=old_layers[:2]), drawing())
    assert removed["layers"]["removed"] == ["L0", "L1"]
    assert removed["summary"] == ["Nothing changed in the drawing (0 objects).",
                                  "Layers removed: L0, L1."]


def test_num_format():
    assert dc._num(120.0) == "120" and dc._num(1.5) == "1.5" and dc._num(-0.0001) == "0"
    assert dc._thin(list(range(200)))[-1] == 199 and len(dc._thin(list(range(200)))) == 65


# ------------------------------------------------------------------ compare() / pair()

@pytest.fixture
def proj(tmp_path):
    d = tmp_path / "פרויקט"
    d.mkdir()
    rhino_file(d / "plan.3dm", base_rhino)
    doc = dxf_doc()
    doc.modelspace().add_line((0, 0), (10, 0), dxfattribs={"layer": "A-WALL"})
    dxf_save(doc, d / "תכנית.dxf")
    (d / "old.dwg").write_bytes(b"AC1032\x00dwg one")
    (d / "notes.txt").write_text("hello")
    (d / "same.dxf").write_bytes((d / "תכנית.dxf").read_bytes())
    pj.init(str(d), "Test")
    pj.commit(str(d), "first")
    # second version: Rhino moved line, DXF new entity, DWG changed, txt changed, new files
    def edit(f):
        for o in f.Objects:
            if o.Attributes.Name == "wall 1":
                o.Geometry.Translate(r.Vector3d(0, 120, 0))
    rhino_edit(d / "plan.3dm", d / "plan.3dm", edit)
    doc.modelspace().add_circle((0, 0), 3, dxfattribs={"layer": "A-WALL"})
    dxf_save(doc, d / "תכנית.dxf")
    (d / "old.dwg").write_bytes(b"AC1032\x00dwg two")
    (d / "notes.txt").write_text("hello again")
    (d / "added.txt").write_text("new")
    rhino_file(d / "new model.3dm", lambda f: f.Objects.AddLine(r.Point3d(0, 0, 0),
                                                                r.Point3d(1, 0, 0)))
    pj.commit(str(d), "second")
    return d


def test_compare_versions(proj):
    res = dc.compare(str(proj), "HEAD~1", "HEAD")
    assert res["old"] == pj.log(str(proj))[1]["short"] and res["new"] == pj.log(str(proj))[0]["short"]
    files = {e["file"]: e for e in res["drawings"]}
    assert list(files) == ["new model.3dm", "old.dwg", "plan.3dm", "תכנית.dxf"]
    plan = files["plan.3dm"]
    assert plan["kind"] == "rhino" and plan["status"] == "changed"
    assert plan["compared"] == "objects" and plan["note"] is None and plan["picture"]
    assert plan["counts"]["moved"] == 1 and plan["summary"][1].startswith("Walls: 1 line moved 120")
    dxf = files["תכנית.dxf"]
    assert dxf["counts"]["added"] == 1 and dxf["kind"] == "dxf"
    added = files["new model.3dm"]
    assert added["status"] == "added" and added["counts"]["added"] == 1
    dwg = files["old.dwg"]
    assert dwg == {"file": "old.dwg", "kind": "dwg", "status": "changed", "compared": "file",
                   "note": dc.NOTE_DWG_NO_COPY, "picture": False}
    assert res["other_files"] == {"added": ["added.txt"], "changed": ["notes.txt"], "deleted": []}
    assert res["more_drawings"] == 0
    assert res["summary"] == [
        "new model.3dm: 1 added (1 object now).",
        "old.dwg: changed (only the file can be compared for this DWG: it wasn't open in AutoCAD "
        "when the version was saved).",
        "plan.3dm: 1 moved (4 objects now).",
        "תכנית.dxf: 1 added (2 objects now).",
        "Other files: 1 changed, 1 added."]
    json.dumps(res)


def test_compare_disk_deleted_and_file(proj):
    (proj / "plan.3dm").unlink()
    (proj / "notes.txt").unlink()
    res = dc.compare(str(proj / "notes.txt"))
    assert res["new"] == "disk"
    (e,) = res["drawings"]
    assert e["status"] == "deleted" and e["counts"]["removed"] == 4 and e["objects_after"] == 0
    assert res["other_files"]["deleted"] == ["notes.txt"]
    one = dc.compare(str(proj), "HEAD~1", "HEAD", file="\\same.dxf")
    assert one["drawings"] == [{"file": "same.dxf", "kind": "dxf", "status": "same",
                                "compared": "file", "note": None, "picture": False}]
    assert one["other_files"] == {"added": [], "changed": [], "deleted": []}
    assert one["summary"] == ["same.dxf: the same in both versions."]
    with pytest.raises(CompareError, match="isn't in either"):
        dc.compare(str(proj), file="nothing.3dm")
    with pytest.raises(ProjectError):
        dc.compare(str(proj), "no-such-version")
    with pytest.raises(CompareError, match="isn't a drawing"):
        dc.compare(str(proj), "HEAD~1", "HEAD", file="added.txt")
    added = dc.compare(str(proj), "HEAD~1", "HEAD", file="old.dwg")
    assert added["drawings"][0]["status"] == "changed"


def test_compare_dwg_pictures_and_added_dwg(proj):
    log = pj.log(str(proj))
    for v in log[:2]:
        folder = proj / ".archgit" / "pictures" / v["id"]
        folder.mkdir(parents=True)
        (folder / "1.png").write_bytes(b"\x89PNG")
        (folder / "index.json").write_text(json.dumps(
            [{"file": "old.dwg", "app": "autocad", "png": "1.png", "width": 1, "height": 1}]))
    e = dc.compare(str(proj), "HEAD~1", "HEAD", file="old.dwg")["drawings"][0]
    assert e["picture"] is True
    assert dc.compare(str(proj), "HEAD~1", "", file="old.dwg")["drawings"][0]["picture"] is False
    (proj / "x.DWG").write_bytes(b"AC1032")
    r2 = dc.compare(str(proj), "HEAD", "")
    (e2,) = r2["drawings"]
    assert e2["status"] == "added" and e2["kind"] == "dwg" and not e2["picture"]
    assert r2["summary"] == ["x.DWG: added (only the file can be compared for this DWG: it wasn't "
                            "open in AutoCAD when the version was saved)."]


def test_has_picture_failure(proj, monkeypatch):
    from arch_apps_mcp import version_pictures
    monkeypatch.setattr(version_pictures, "stored", lambda *a: 1 / 0)
    assert dc._has_picture(str(proj), {"id": "abc"}, "old.dwg") is False


def test_compare_notes(proj, monkeypatch):
    monkeypatch.setattr(dc, "MAX_BYTES", 10)
    e = dc.compare(str(proj), "HEAD~1", "HEAD", file="plan.3dm")
    assert e["drawings"][0]["note"] == dc.NOTE_TOO_BIG and e["drawings"][0]["compared"] == "file"
    assert e["summary"] == ["plan.3dm: changed (too big to compare object by object)."]
    monkeypatch.setattr(dc, "MAX_BYTES", 200 * 1024 * 1024)
    (proj / "plan.3dm").write_bytes(b"garbage garbage")
    e = dc.compare(str(proj), "HEAD", "", file="plan.3dm")["drawings"][0]
    assert e["note"] == dc.NOTE_UNREADABLE and not e["picture"]

    def thinned(*a, **k):
        raise ProjectError(pj.CONTENT_THINNED)
    monkeypatch.setattr(pj, "read_file", thinned)
    e = dc.compare(str(proj), "HEAD~1", "HEAD", file="תכנית.dxf")
    assert e["drawings"][0]["note"] == pj.CONTENT_THINNED
    assert "thinned out" in e["summary"][0]

    def other(*a, **k):
        raise ProjectError("something else")
    monkeypatch.setattr(pj, "read_file", other)
    with pytest.raises(ProjectError, match="something else"):
        dc.compare(str(proj), "HEAD~1", "HEAD", file="new model.3dm")


def test_compare_no_library(proj, monkeypatch):
    real = builtins.__import__

    def fake(name, *a, **k):
        if name.startswith("rhino3dm"):
            raise ImportError(name)
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", fake)
    e = dc.compare(str(proj), "HEAD~1", "HEAD", file="plan.3dm")
    assert e["drawings"][0]["note"] == dc.NOTE_NO_LIBRARY
    assert e["summary"] == ["plan.3dm: changed (this kind of drawing can't be read on this "
                            "computer)."]


def test_compare_cache(proj, monkeypatch):
    first = dc.compare(str(proj), "HEAD~1", "HEAD")
    cache = list((proj / ".archgit" / "compare").glob("*.json"))
    assert len(cache) == 3
    monkeypatch.setattr(dc, "load", lambda *a: 1 / 0)
    assert dc.compare(str(proj), "HEAD~1", "HEAD") == first
    # a damaged / old-format cache is recomputed; an unwritable one is ignored
    for p in cache:
        p.write_text(json.dumps({"format": 0, "diff": {}}))
    monkeypatch.undo()
    monkeypatch.setattr(dc.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("ro")))
    assert dc.compare(str(proj), "HEAD~1", "HEAD") == first
    assert not list((proj / ".archgit" / "compare").glob("*.tmp"))
    assert dc.compare(str(proj), "HEAD~1", "HEAD", limit=1)["drawings"][2]["more"] is False


def test_compare_cache_dir_unwritable(proj, monkeypatch):
    (proj / ".archgit" / "compare").write_text("not a folder")
    res = dc.compare(str(proj), "HEAD~1", "HEAD", file="plan.3dm")
    assert res["drawings"][0]["compared"] == "objects"


def test_compare_max_drawings(proj, monkeypatch):
    monkeypatch.setattr(dc, "MAX_DRAWINGS", 1)
    res = dc.compare(str(proj), "HEAD~1", "HEAD")
    assert len(res["drawings"]) == 1 and res["more_drawings"] == 3
    assert res["summary"][1] == "3 more drawings also changed."
    monkeypatch.setattr(dc, "MAX_DRAWINGS", 3)
    assert dc.compare(str(proj), "HEAD~1", "HEAD")["summary"][3] == "1 more drawing also changed."


def test_pair(proj):
    old, new, info = dc.pair(str(proj), "HEAD~1", "HEAD", "plan.3dm")
    log = pj.log(str(proj))
    assert isinstance(old, Drawing) and isinstance(new, Drawing)
    files_old = pj.files_at(str(proj), "HEAD~1")["files"]
    assert info == {"root": str(proj.resolve()), "file": "plan.3dm", "kind": "rhino",
                    "old": log[1]["short"], "new": log[0]["short"], "old_id": log[1]["id"],
                    "new_id": log[0]["id"], "old_sha": files_old["plan.3dm"],
                    "new_sha": pj.files_at(str(proj), "HEAD")["files"]["plan.3dm"]}
    assert dc.object_status(old, new)
    o2, n2, i2 = dc.pair(str(proj), "HEAD~1", "", "new model.3dm")
    assert o2 is None and n2 is not None and i2["new"] == "disk" and i2["new_id"] is None
    assert i2["old_sha"] is None
    with pytest.raises(CompareError) as e:
        dc.pair(str(proj), "HEAD~1", "HEAD", "old.dwg")
    assert str(e.value) == dc.NOTE_DWG_NO_COPY
    with pytest.raises(CompareError, match="isn't in either"):
        dc.pair(str(proj), "HEAD~1", "HEAD", "missing.dxf")
    with pytest.raises(CompareError, match="isn't in either"):
        dc.pair(str(proj), "HEAD~1", "HEAD", "")
    with pytest.raises(CompareError, match="isn't a drawing"):
        dc.pair(str(proj), "HEAD~1", "HEAD", "notes.txt")
    (proj / "תכנית.dxf").write_bytes(b"\x00junk")
    with pytest.raises(CompareError) as e:
        dc.pair(str(proj), "HEAD", "", "תכנית.dxf")
    assert str(e.value) == dc.NOTE_UNREADABLE
