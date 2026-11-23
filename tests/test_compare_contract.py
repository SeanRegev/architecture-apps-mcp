"""Black-box tests of the Phase 4 drawing-compare contract.

Written from the contract docstrings only (drawing_compare.py, compare_picture.py and
project.files_at / project.read_file), with real drawings: Rhino .3dm files made with rhino3dm
and DXF files made with ezdxf, inside real projects (project.init / project.commit).
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import re
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import compare_picture as cp  # noqa: E402
from arch_apps_mcp import drawing_compare as dc  # noqa: E402
from arch_apps_mcp import project  # noqa: E402
from arch_apps_mcp.drawing_compare import CompareError, Drawing, Layer, Obj  # noqa: E402
from arch_apps_mcp.project import ProjectError  # noqa: E402
from arch_apps_mcp.util import BridgeError  # noqa: E402

rhino3dm = pytest.importorskip("rhino3dm")
ezdxf = pytest.importorskip("ezdxf")
PIL = pytest.importorskip("PIL")
from PIL import Image  # noqa: E402

PNG_SIG = b"\x89PNG\r\n\x1a\n"


# =============================================================== helpers: ids, drawings

def gid(n: int) -> str:
    """A fixed GUID string for object/layer number n."""
    return str(uuid.UUID(int=0x10000000_0000_4000_8000_000000000000 + n))


UNIT_SYSTEMS = {"mm": "Millimeters", "cm": "Centimeters", "m": "Meters", "km": "Kilometers",
                "in": "Inches", "ft": "Feet"}


def P(x, y, z=0.0):
    return rhino3dm.Point3d(float(x), float(y), float(z))


def r_line(x0, y0, x1, y1):
    return rhino3dm.LineCurve(P(x0, y0), P(x1, y1))


def rhino_bytes(tmp: Path, objects: list[dict], layers: list[dict] | None = None,
                units: str = "cm") -> bytes:
    """objects: {"id", "geom", "layer" (layer id), "name"?, "space"?}
    layers: {"id", "name", "color"?, "visible"?, "locked"?, "parent"?}"""
    f = rhino3dm.File3dm()
    f.Settings.ModelUnitSystem = getattr(rhino3dm.UnitSystem, UNIT_SYSTEMS.get(units, units))
    layers = layers if layers is not None else [{"id": gid(900), "name": "Default"}]
    index = {}
    for lay in layers:
        L = rhino3dm.Layer()
        L.Name = lay["name"]
        L.Id = uuid.UUID(lay["id"])
        c = lay.get("color", (0, 0, 0))
        L.Color = (c[0], c[1], c[2], 255)
        L.Visible = lay.get("visible", True)
        L.Locked = lay.get("locked", False)
        if lay.get("parent"):
            L.ParentLayerId = uuid.UUID(lay["parent"])
        index[lay["id"]] = f.Layers.Add(L)
    for o in objects:
        a = rhino3dm.ObjectAttributes()
        a.Id = uuid.UUID(o["id"])
        a.LayerIndex = index[o.get("layer", layers[0]["id"])]
        a.Name = o.get("name", "")
        if o.get("space") == "page":
            a.ActiveSpace = rhino3dm.ActiveSpace.PageSpace
        g = o["geom"]
        if isinstance(g, rhino3dm.Brep):
            f.Objects.AddBrep(g, a)
        else:
            f.Objects.Add(g, a)
    p = tmp / f"r{uuid.uuid4().hex}.3dm"
    f.Write(str(p), 7)
    return p.read_bytes()


def dxf_bytes(doc, tmp: Path, fmt: str = "asc") -> bytes:
    p = tmp / f"d{uuid.uuid4().hex}.dxf"
    doc.saveas(str(p), fmt=fmt) if fmt == "bin" else doc.saveas(str(p))
    return p.read_bytes()


def dxf_reload(data: bytes, tmp: Path):
    """Read DXF bytes back, so handles stay the same in the next version."""
    p = tmp / f"d{uuid.uuid4().hex}.dxf"
    p.write_bytes(data)
    return ezdxf.readfile(str(p))


def obj(i, type="line", layer="L", name="", shape=None, bbox=(0, 0, 0, 1, 1, 0), lines=None):
    return Obj(id=str(i), type=type, layer=layer, name=name, shape=shape or f"s{i}",
               bbox=None if bbox is None else tuple(float(v) for v in bbox),
               lines=lines if lines is not None else [])


def drawing(objs, layers=None, units="cm", kind="dxf"):
    return Drawing(kind=kind, units=units, objects={o.id: o for o in objs},
                   layers={la.id: la for la in (layers or [])})


def lay(i, name, color="#000000", visible=True, locked=False):
    return Layer(id=str(i), name=name, color=color, visible=visible, locked=locked)


def moved_copy(o: Obj, dx=0.0, dy=0.0, dz=0.0, **kw) -> Obj:
    b = o.bbox
    nb = (b[0] + dx, b[1] + dy, b[2] + dz, b[3] + dx, b[4] + dy, b[5] + dz)
    d = dict(id=o.id, type=o.type, layer=o.layer, name=o.name, shape=o.shape + "-moved", bbox=nb,
             lines=[[(x + dx, y + dy) for x, y in pl] for pl in o.lines])
    d.update(kw)
    return Obj(**d)


def blob_id(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\x00" % len(data) + data).hexdigest()


# =============================================================== helpers: projects

class Proj:
    def __init__(self, root: Path, tmp: Path):
        self.root, self.p, self.tmp = root, str(root), tmp

    def write(self, rel, data: bytes):
        f = self.root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)

    def rm(self, rel):
        (self.root / rel).unlink()

    def commit(self, msg):
        return project.commit(self.p, msg)

    def sha_at(self, ref, rel):
        return project.files_at(self.p, ref)["files"].get(rel)


@pytest.fixture
def proj(tmp_path):
    root = tmp_path / "Villa Cohen"
    root.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    p = Proj(root, work)
    p.write("notes.txt", b"first notes\n")
    project.init(p.p, "Villa")
    return p


def plan_dxf_v1(tmp):
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 5  # cm
    doc.layers.add("A-WALL", color=1)
    doc.layers.add("A-DOOR", color=3)
    msp = doc.modelspace()
    msp.add_line((0, 0), (500, 0), dxfattribs={"layer": "A-WALL"})
    msp.add_line((500, 0), (500, 400), dxfattribs={"layer": "A-WALL"})
    msp.add_circle((100, 100), 20, dxfattribs={"layer": "A-DOOR"})
    return dxf_bytes(doc, tmp)


def handles(doc):
    return {e.dxf.handle: e for e in doc.modelspace()}


@pytest.fixture
def two_versions(proj):
    """model.3dm and plan.dxf and plan.dwg and notes.txt, changed between v1 and v2."""
    t = proj.tmp
    L = [{"id": gid(900), "name": "Walls"}]
    proj.write("model.3dm", rhino_bytes(t, [
        {"id": gid(1), "geom": r_line(0, 0, 100, 0), "layer": gid(900)},
        {"id": gid(2), "geom": r_line(0, 0, 0, 100), "layer": gid(900)},
    ], L))
    v1d = plan_dxf_v1(t)
    proj.write("plan.dxf", v1d)
    proj.write("plan.dwg", b"AC1032\x00fake dwg v1")
    proj.write("photo.jpg", b"\xff\xd8\xff old")
    v1 = proj.commit("first")
    proj.write("model.3dm", rhino_bytes(t, [
        {"id": gid(1), "geom": r_line(0, 120, 100, 120), "layer": gid(900)},  # moved 120 up
        {"id": gid(2), "geom": r_line(0, 0, 0, 100), "layer": gid(900)},
        {"id": gid(3), "geom": r_line(5, 5, 50, 50), "layer": gid(900)},       # added
    ], L))
    doc = dxf_reload(v1d, t)
    first = [e for e in doc.modelspace() if e.dxftype() == "LINE"][0]
    doc.modelspace().delete_entity(first)
    proj.write("plan.dxf", dxf_bytes(doc, t))
    proj.write("plan.dwg", b"AC1032\x00fake dwg v2")
    proj.write("notes.txt", b"second notes\n")
    proj.write("extra.pdf", b"%PDF-1.4 new")
    proj.rm("photo.jpg")
    v2 = proj.commit("second")
    return proj, v1, v2


# =============================================================== project.files_at / read_file

def test_files_at_disk(proj):
    proj.write("plan.dxf", b"0\nEOF\n")
    r = project.files_at(proj.p, "")
    assert r["version"] == "disk" and r["id"] is None
    assert Path(r["root"]).resolve() == proj.root.resolve()
    assert r["files"]["plan.dxf"] == blob_id(b"0\nEOF\n")


def test_files_at_version(proj):
    proj.write("a/b.dxf", b"one")
    v1 = proj.commit("v1")
    proj.write("a/b.dxf", b"two")
    r = project.files_at(proj.p, v1["short"])
    assert r["version"] == v1["short"] and r["id"] == v1["id"]
    assert r["files"]["a/b.dxf"] == blob_id(b"one")
    assert project.files_at(proj.p, "HEAD")["id"] == v1["id"]
    assert project.files_at(proj.p, "")["files"]["a/b.dxf"] == blob_id(b"two")


def test_files_at_unknown_version(proj):
    with pytest.raises(ProjectError):
        project.files_at(proj.p, "nosuchversion")


def test_read_file_disk_and_version(proj):
    proj.write("Plans/תוכנית.dxf", b"v1 \x00\xff")
    v1 = proj.commit("v1")
    proj.write("Plans/תוכנית.dxf", b"v2")
    assert project.read_file(proj.p, v1["short"], "Plans/תוכנית.dxf") == b"v1 \x00\xff"
    assert project.read_file(proj.p, "", "Plans/תוכנית.dxf") == b"v2"
    assert project.read_file(proj.p, "", "Plans\\תוכנית.dxf") == b"v2"
    assert project.read_file(str(proj.root / "Plans"), "HEAD", "Plans/תוכנית.dxf") == b"v1 \x00\xff"


def test_read_file_missing(proj):
    proj.write("x.dxf", b"x")
    v = proj.commit("v1")
    with pytest.raises(ProjectError):
        project.read_file(proj.p, v["short"], "nothere.dxf")
    with pytest.raises(ProjectError):
        project.read_file(proj.p, "", "nothere.dxf")
    proj.write("junk.tmp", b"ignored")
    with pytest.raises(ProjectError):
        project.read_file(proj.p, "", "junk.tmp")


def test_read_file_too_big(proj):
    big = b"x" * (2 * 1024 * 1024 + 10)
    proj.write("big.dxf", big)
    v = proj.commit("v1")
    for ref in (v["short"], ""):
        with pytest.raises(ProjectError) as e:
            project.read_file(proj.p, ref, "big.dxf", max_bytes=1024 * 1024)
        assert str(e.value).startswith("too big:")
    assert project.read_file(proj.p, "", "big.dxf", max_bytes=3 * 1024 * 1024) == big


# =============================================================== load(): Rhino

def test_compare_error_is_a_bridge_error():
    assert issubclass(CompareError, BridgeError)


def test_load_rhino_basic(tmp_path):
    L = [{"id": gid(900), "name": "Walls", "color": (255, 0, 0)},
         {"id": gid(901), "name": "Exterior", "parent": gid(900), "visible": False, "locked": True}]
    data = rhino_bytes(tmp_path, [
        {"id": gid(1), "geom": r_line(0, 0, 10, 5), "layer": gid(901), "name": "wall 1"},
    ], L, units="mm")
    d = dc.load("rhino", data)
    assert isinstance(d, Drawing) and d.kind == "rhino" and d.units == "mm"
    o = d.objects[gid(1)]
    assert o.id == gid(1) and o.type == "line" and o.name == "wall 1"
    assert o.layer == "Walls::Exterior"
    assert o.bbox == pytest.approx((0, 0, 0, 10, 5, 0))
    assert [[tuple(pt) for pt in pl] for pl in o.lines] == [[(0, 0), (10, 5)]]
    assert d.layers[gid(900)].name in ("Walls",)
    assert d.layers[gid(900)].color.lower() == "#ff0000"
    ext = d.layers[gid(901)]
    assert ext.visible is False and ext.locked is True
    assert ext.name in ("Exterior", "Walls::Exterior")


@pytest.mark.parametrize("units", ["mm", "cm", "m", "km", "in", "ft"])
def test_load_rhino_units(tmp_path, units):
    data = rhino_bytes(tmp_path, [{"id": gid(1), "geom": r_line(0, 0, 1, 1)}], units=units)
    assert dc.load("rhino", data).units == units


def test_load_rhino_other_units_are_a_known_word(tmp_path):
    data = rhino_bytes(tmp_path, [{"id": gid(1), "geom": r_line(0, 0, 1, 1)}], units="Microns")
    assert dc.load("rhino", data).units in dc.UNITS


def _rhino_types(tmp_path):
    box = rhino3dm.Brep.CreateFromBox(rhino3dm.Box(rhino3dm.BoundingBox(0, 0, 0, 10, 10, 10)))
    srf = rhino3dm.PlaneSurface(rhino3dm.Plane.WorldXY(), rhino3dm.Interval(0, 5), rhino3dm.Interval(0, 5))
    one_face = rhino3dm.Brep.CreateFromSurface(srf)
    m = rhino3dm.Mesh()
    for v in ((0, 0, 0), (1, 0, 0), (1, 1, 0)):
        m.Vertices.Add(*v)
    m.Faces.AddFace(0, 1, 2)
    nc = rhino3dm.NurbsCurve.Create(False, 3, [P(0, 0), P(1, 2), P(3, 1), P(4, 4)])
    ext = rhino3dm.Extrusion.Create(rhino3dm.Circle(P(0, 0), 1).ToNurbsCurve(), 5, True)
    pl = rhino3dm.PolylineCurve([P(0, 0), P(1, 0), P(1, 1)])
    return {
        gid(1): ("line", r_line(0, 0, 1, 0)),
        gid(2): ("polyline", pl),
        gid(3): ("curve", nc),
        gid(4): ("polysurface", box),
        gid(5): ("surface", one_face),
        gid(6): ("extrusion", ext),
        gid(7): ("mesh", m),
        gid(8): ("point", rhino3dm.Point(P(3, 3))),
        gid(9): ("point cloud", rhino3dm.PointCloud([P(0, 0), P(1, 1)])),
        gid(10): ("text dot", rhino3dm.TextDot("A", P(2, 2))),
        gid(11): ("surface", srf),
    }


def test_load_rhino_type_words(tmp_path):
    spec = _rhino_types(tmp_path)
    data = rhino_bytes(tmp_path, [{"id": i, "geom": g} for i, (_, g) in spec.items()])
    d = dc.load("rhino", data)
    got = {i: d.objects[i].type for i in spec if i in d.objects}
    assert got == {i: t for i, (t, _) in spec.items()}


def test_load_rhino_circle_and_arc(tmp_path):
    """rhino3dm stores AddCircle/AddArc as curves that are exact circles/arcs."""
    f = rhino3dm.File3dm()
    f.Layers.Add(rhino3dm.Layer())
    c = f.Objects.AddCircle(rhino3dm.Circle(P(0, 0), 5))
    a = f.Objects.AddArc(rhino3dm.Arc(P(0, 0), 3, 1.0))
    p = tmp_path / "c.3dm"
    f.Write(str(p), 7)
    d = dc.load("rhino", p.read_bytes())
    assert d.objects[str(c)].type == "circle"
    assert d.objects[str(a)].type == "arc"
    circle = d.objects[str(c)]
    pts = [pt for pl in circle.lines for pt in pl]
    assert all(len(pl) - 1 <= 64 for pl in circle.lines)
    assert all(abs(math.hypot(x, y) - 5) < 0.05 for x, y in pts)
    assert circle.bbox == pytest.approx((-5, -5, 0, 5, 5, 0), abs=1e-6)


_BLOCK_SCRIPT = r"""
import sys, uuid, rhino3dm as r
f = r.File3dm()
f.Settings.ModelUnitSystem = r.UnitSystem.Centimeters
f.Layers.Add(r.Layer())
geom, attrs, base = r.LineCurve(r.Point3d(0, 0, 0), r.Point3d(1, 0, 0)), r.ObjectAttributes(), r.Point3d(0, 0, 0)
idx = f.InstanceDefinitions.Add("Chair", "", "", "", base, (geom,), (attrs,))
ref = f.Objects.AddInstanceObject(r.InstanceReference(f.InstanceDefinitions[idx].Id,
                                                      r.Transform.Translation(5, 5, 0)))
a = r.ObjectAttributes()
a.ActiveSpace = r.ActiveSpace.PageSpace
f.Objects.Add(r.Point(r.Point3d(9, 9, 0)), a)
plain = f.Objects.AddLine(r.Point3d(0, 0, 0), r.Point3d(2, 2, 0))
f.Write(sys.argv[1], 7)
print(ref, plain)
"""


def test_load_rhino_blocks_and_page_space(tmp_path):
    """Made in a separate process: rhino3dm's block table can crash when used after other files."""
    import subprocess
    p = tmp_path / "b.3dm"
    out = subprocess.run([sys.executable, "-c", _BLOCK_SCRIPT, str(p)], capture_output=True, text=True,
                         timeout=120)
    if out.returncode != 0:
        pytest.skip(f"rhino3dm couldn't make a block file here: {out.stderr[-300:]}")
    ref, plain = out.stdout.split()
    d = dc.load("rhino", p.read_bytes())
    assert set(d.objects) == {str(ref), str(plain)}
    blk = d.objects[str(ref)]
    assert blk.type == "block" and blk.name == "Chair"


def test_load_rhino_shape_ignores_layer_and_name(tmp_path):
    L = [{"id": gid(900), "name": "A"}, {"id": gid(901), "name": "B"}]
    a = dc.load("rhino", rhino_bytes(tmp_path, [{"id": gid(1), "geom": r_line(0, 0, 1, 1), "layer": gid(900)}], L))
    b = dc.load("rhino", rhino_bytes(tmp_path, [{"id": gid(1), "geom": r_line(0, 0, 1, 1), "layer": gid(901),
                                                 "name": "x"}], L))
    c = dc.load("rhino", rhino_bytes(tmp_path, [{"id": gid(1), "geom": r_line(0, 0, 1, 2), "layer": gid(900)}], L))
    assert a.objects[gid(1)].shape == b.objects[gid(1)].shape
    assert a.objects[gid(1)].shape != c.objects[gid(1)].shape


def test_load_rhino_brep_lines_are_its_edges(tmp_path):
    box = rhino3dm.Brep.CreateFromBox(rhino3dm.Box(rhino3dm.BoundingBox(0, 0, 0, 10, 20, 5)))
    d = dc.load("rhino", rhino_bytes(tmp_path, [{"id": gid(1), "geom": box}]))
    o = d.objects[gid(1)]
    assert o.bbox == pytest.approx((0, 0, 0, 10, 20, 5))
    pts = [pt for pl in o.lines for pt in pl]
    assert pts and all(-1e-6 <= x <= 10 + 1e-6 and -1e-6 <= y <= 20 + 1e-6 for x, y in pts)
    xs, ys = {round(x, 6) for x, _ in pts}, {round(y, 6) for _, y in pts}
    assert {0, 10} <= xs and {0, 20} <= ys


def test_load_rhino_text_dot_is_a_small_cross(tmp_path):
    d = dc.load("rhino", rhino_bytes(tmp_path, [
        {"id": gid(1), "geom": r_line(0, 0, 1000, 0)},
        {"id": gid(2), "geom": rhino3dm.TextDot("Hi", P(500, 300))}]))
    o = d.objects[gid(2)]
    pts = [pt for pl in o.lines for pt in pl]
    assert pts
    assert all(abs(x - 500) <= 25 and abs(y - 300) <= 25 for x, y in pts)   # ~1% of 1000
    assert max(x for x, _ in pts) - min(x for x, _ in pts) > 0


def test_load_rhino_unreadable():
    with pytest.raises(CompareError) as e:
        dc.load("rhino", b"this is not a rhino file at all" * 10)
    assert str(e.value) == dc.NOTE_UNREADABLE


def test_load_without_library(monkeypatch, tmp_path):
    data = rhino_bytes(tmp_path, [{"id": gid(1), "geom": r_line(0, 0, 1, 1)}])
    monkeypatch.setitem(sys.modules, "rhino3dm", None)
    with pytest.raises(CompareError) as e:
        dc.load("rhino", data)
    assert str(e.value) == dc.NOTE_NO_LIBRARY


def test_load_dxf_without_library(monkeypatch, tmp_path):
    data = plan_dxf_v1(tmp_path)
    for m in [m for m in sys.modules if m == "ezdxf" or m.startswith("ezdxf.")]:
        monkeypatch.setitem(sys.modules, m, None)
    with pytest.raises(CompareError) as e:
        dc.load("dxf", data)
    assert str(e.value) == dc.NOTE_NO_LIBRARY


# =============================================================== load(): DXF

def test_load_dxf_basic(tmp_path):
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    doc.layers.add("A-WALL", color=1)
    off = doc.layers.add("OFF", color=5)
    off.off()
    off.lock()
    e = doc.modelspace().add_line((0, 0), (10, 5), dxfattribs={"layer": "A-WALL"})
    h, lh = e.dxf.handle, doc.layers.get("A-WALL").dxf.handle
    d = dc.load("dxf", dxf_bytes(doc, tmp_path))
    assert d.kind == "dxf" and d.units == "mm"
    o = d.objects[h]
    assert (o.id, o.type, o.layer, o.name) == (h, "line", "A-WALL", "")
    assert o.bbox == pytest.approx((0, 0, 0, 10, 5, 0))
    assert [[tuple(pt) for pt in pl] for pl in o.lines] == [[(0, 0), (10, 5)]]
    la = d.layers[lh]
    assert la.name == "A-WALL" and la.color.lower() == "#ff0000" and la.visible and not la.locked
    lo = d.layers[off.dxf.handle]
    assert lo.visible is False and lo.locked is True


@pytest.mark.parametrize("code,word", [(4, "mm"), (5, "cm"), (6, "m"), (7, "km"), (1, "in"), (2, "ft"),
                                       (0, "units")])
def test_load_dxf_units(tmp_path, code, word):
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = code
    doc.modelspace().add_line((0, 0), (1, 1))
    assert dc.load("dxf", dxf_bytes(doc, tmp_path)).units == word


def test_load_dxf_binary(tmp_path):
    doc = ezdxf.new("R2010")
    e = doc.modelspace().add_circle((0, 0), 3)
    d = dc.load("dxf", dxf_bytes(doc, tmp_path, fmt="bin"))
    assert d.objects[e.dxf.handle].type == "circle"


def test_load_dxf_type_words(tmp_path):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    blk = doc.blocks.new("DOOR")
    blk.add_line((0, 0), (1, 0))
    want = {}

    def add(e, word):
        want[e.dxf.handle] = word

    add(msp.add_line((0, 0), (1, 0)), "line")
    add(msp.add_lwpolyline([(0, 0), (1, 0), (1, 1)]), "polyline")
    add(msp.add_polyline2d([(0, 0), (2, 0), (2, 2)]), "polyline")
    add(msp.add_arc((0, 0), 1, 0, 90), "arc")
    add(msp.add_circle((0, 0), 1), "circle")
    add(msp.add_ellipse((0, 0), major_axis=(2, 0), ratio=0.5), "ellipse")
    add(msp.add_spline([(0, 0), (1, 2), (3, 1), (4, 4)]), "spline")
    add(msp.add_text("hello", dxfattribs={"insert": (1, 1)}), "text")
    add(msp.add_mtext("multi"), "text")
    add(msp.add_blockref("DOOR", (5, 5)), "block")
    add(msp.add_point((3, 3)), "point")
    add(msp.add_solid([(0, 0), (1, 0), (0, 1)]), "solid")
    add(msp.add_trace([(0, 0), (1, 0), (0, 1)]), "solid")
    add(msp.add_3dface([(0, 0, 0), (1, 0, 0), (1, 1, 0)]), "solid")
    hatch = msp.add_hatch()
    hatch.paths.add_polyline_path([(0, 0), (1, 0), (1, 1)], is_closed=True)
    add(hatch, "hatch")
    add(msp.add_leader([(0, 0), (1, 1), (2, 1)]), "leader")
    dim = msp.add_linear_dim(base=(0, 2), p1=(0, 0), p2=(3, 0))
    dim.render()
    add(dim.dimension, "dimension")
    mesh = msp.add_mesh()
    with mesh.edit_data() as md:
        md.vertices = [(0, 0, 0), (1, 0, 0), (1, 1, 0)]
        md.faces = [(0, 1, 2)]
    add(mesh, "mesh")
    add(msp.add_xline((0, 0), (1, 0)), "xline")
    data = dxf_bytes(doc, tmp_path)
    d = dc.load("dxf", data)
    got = {h: d.objects[h].type for h in want if h in d.objects}
    assert got == want
    assert d.objects[[h for h, w in want.items() if w == "block"][0]].name == "DOOR"


def test_load_dxf_only_model_space(tmp_path):
    doc = ezdxf.new("R2010")
    blk = doc.blocks.new("B")
    inner = blk.add_line((0, 0), (1, 0))
    paper = doc.layout("Layout1").add_line((0, 0), (9, 9))
    m = doc.modelspace().add_line((0, 0), (2, 2))
    ref = doc.modelspace().add_blockref("B", (10, 0))
    d = dc.load("dxf", dxf_bytes(doc, tmp_path))
    assert set(d.objects) == {m.dxf.handle, ref.dxf.handle}
    assert inner.dxf.handle not in d.objects and paper.dxf.handle not in d.objects


def test_load_dxf_block_drawn_exploded(tmp_path):
    doc = ezdxf.new("R2010")
    blk = doc.blocks.new("B")
    blk.add_line((0, 0), (4, 0))
    ref = doc.modelspace().add_blockref("B", (10, 20))
    d = dc.load("dxf", dxf_bytes(doc, tmp_path))
    pts = [tuple(round(c, 6) for c in pt) for pl in d.objects[ref.dxf.handle].lines for pt in pl]
    assert (10, 20) in pts and (14, 20) in pts


def test_load_dxf_shape_rules(tmp_path):
    doc = ezdxf.new("R2010")
    doc.layers.add("B")
    e = doc.modelspace().add_line((0, 0), (5, 5))
    t = doc.modelspace().add_text("abc", dxfattribs={"insert": (1, 1)})
    h, th = e.dxf.handle, t.dxf.handle
    v1 = dxf_bytes(doc, tmp_path)
    s1 = dc.load("dxf", v1).objects
    doc2 = dxf_reload(v1, tmp_path)
    e2 = doc2.entitydb[h]
    e2.dxf.layer = "B"
    e2.dxf.color = 3
    e2.dxf.linetype = "DASHED" if "DASHED" in doc2.linetypes else "CONTINUOUS"
    e2.dxf.lineweight = 50
    s2 = dc.load("dxf", dxf_bytes(doc2, tmp_path)).objects
    assert s2[h].shape == s1[h].shape and s2[h].layer == "B"
    assert s2[th].shape == s1[th].shape
    doc3 = dxf_reload(v1, tmp_path)
    doc3.entitydb[th].dxf.text = "abd"
    doc3.entitydb[h].translate(1, 0, 0)
    s3 = dc.load("dxf", dxf_bytes(doc3, tmp_path)).objects
    assert s3[h].shape != s1[h].shape and s3[th].shape != s1[th].shape


def test_load_dxf_unreadable():
    with pytest.raises(CompareError) as e:
        dc.load("dxf", b"\x00\x01\x02 garbage, not dxf \xff" * 20)
    assert str(e.value) == dc.NOTE_UNREADABLE


def test_load_max_points(monkeypatch, tmp_path):
    monkeypatch.setattr(dc, "MAX_POINTS", 50)
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    ents = [msp.add_lwpolyline([(i * 10 + k * 0.1, (k % 2) * 3) for k in range(30)]) for i in range(10)]
    d = dc.load("dxf", dxf_bytes(doc, tmp_path))
    total = sum(len(pl) for o in d.objects.values() for pl in o.lines)
    assert total < 10 * 30
    last = d.objects[ents[-1].dxf.handle]
    pts = [pt for pl in last.lines for pt in pl]
    assert 4 <= len(pts) <= 5   # just its bbox rectangle
    b = last.bbox
    assert {(round(x, 6), round(y, 6)) for x, y in pts} <= {
        (round(b[0], 6), round(b[1], 6)), (round(b[3], 6), round(b[1], 6)),
        (round(b[3], 6), round(b[4], 6)), (round(b[0], 6), round(b[4], 6))}


# =============================================================== diff_drawings

def test_diff_unchanged_moved_changed():
    a = obj(1, bbox=(0, 0, 0, 10, 10, 0))
    b = obj(2, bbox=(0, 0, 0, 10, 10, 0))
    c = obj(3, bbox=(0, 0, 0, 10, 10, 0))
    old = drawing([a, b, c])
    new = drawing([a, moved_copy(b, 5, -3, 1), obj(3, shape="other", bbox=(0, 0, 0, 20, 10, 0))])
    r = dc.diff_drawings(old, new)
    assert r["counts"] == {"added": 0, "removed": 0, "changed": 1, "moved": 1, "unchanged": 1}
    mv = r["objects"]["moved"][0]
    assert mv["id"] == "2" and mv["by"] == [5, -3, 1] and mv["what"] == []
    assert mv["distance"] == pytest.approx(round(math.sqrt(35), 3))
    ch = r["objects"]["changed"][0]
    assert ch["id"] == "3" and ch["what"] == ["shape"]
    assert set(ch) >= {"id", "type", "layer", "name", "what"}


def test_diff_keys_and_json_safe():
    r = dc.diff_drawings(drawing([obj(1)]), drawing([obj(1), obj(2)]))
    assert set(r) == {"units", "objects_before", "objects_after", "counts", "by_layer", "by_type",
                      "layers", "objects", "more", "summary"}
    assert set(r["layers"]) == {"added", "removed", "renamed", "changed"}
    assert set(r["objects"]) == {"added", "removed", "changed", "moved"}
    assert r["objects_before"] == 1 and r["objects_after"] == 2
    assert json.loads(json.dumps(r)) == r
    assert r["objects"]["added"] == [{"id": "2", "type": "line", "layer": "L", "name": ""}]


def test_diff_what_lists_in_order():
    o = obj(1, bbox=(0, 0, 0, 1, 1, 0))
    new = [
        obj(1, layer="M", name="n", shape="other", bbox=(0, 0, 0, 2, 1, 0)),
    ]
    r = dc.diff_drawings(drawing([o]), drawing(new))
    assert r["objects"]["changed"][0]["what"] == ["shape", "layer", "name"]
    r = dc.diff_drawings(drawing([o]), drawing([obj(1, name="door")]))
    assert r["objects"]["changed"][0]["what"] == ["name"]
    r = dc.diff_drawings(drawing([o]), drawing([obj(1, layer="X")]))
    assert r["objects"]["changed"][0]["what"] == ["layer"]
    assert r["counts"]["changed"] == 1
    # moved + other layer + new name: still moved, "shape" never listed
    r = dc.diff_drawings(drawing([o]), drawing([moved_copy(o, 10, layer="X", name="n")]))
    assert r["counts"]["moved"] == 1
    assert r["objects"]["moved"][0]["what"] == ["layer", "name"]
    assert r["objects"]["moved"][0]["layer"] == "X"


def test_diff_tolerance():
    big = obj(9, bbox=(0, 0, 0, 1000, 10, 0))   # largest extent 1000 -> TOL 1e-3
    o = obj(1, bbox=(0, 0, 0, 10, 10, 0))
    tiny = moved_copy(o, 0.0005)                   # within TOL: not a move -> changed
    r = dc.diff_drawings(drawing([big, o]), drawing([big, tiny]))
    assert r["counts"]["changed"] == 1 and r["counts"]["moved"] == 0
    just = moved_copy(o, 0.002)
    r = dc.diff_drawings(drawing([big, o]), drawing([big, just]))
    assert r["counts"]["moved"] == 1
    # size differs within TOL -> still moved; beyond TOL -> changed
    near = obj(1, shape="x", bbox=(5, 0, 0, 15.0005, 10, 0))
    assert dc.diff_drawings(drawing([big, o]), drawing([big, near]))["counts"]["moved"] == 1
    far = obj(1, shape="x", bbox=(5, 0, 0, 15.01, 10, 0))
    assert dc.diff_drawings(drawing([big, o]), drawing([big, far]))["counts"]["changed"] == 1


def test_diff_tolerance_minimum_is_one_unit_based():
    """TOL = 1e-6 * max(1.0, extent): small drawings still use 1e-6."""
    o = obj(1, bbox=(0, 0, 0, 0.01, 0.01, 0))
    r = dc.diff_drawings(drawing([o]), drawing([moved_copy(o, 5e-6)]))
    assert r["counts"]["moved"] == 1
    r = dc.diff_drawings(drawing([o]), drawing([moved_copy(o, 5e-7)]))
    assert r["counts"]["changed"] == 1


def test_diff_no_bbox_is_changed():
    o = obj(1, bbox=None)
    r = dc.diff_drawings(drawing([o]), drawing([obj(1, shape="z", bbox=None)]))
    assert r["counts"]["changed"] == 1 and r["objects"]["changed"][0]["what"] == ["shape"]
    r = dc.diff_drawings(drawing([o]), drawing([obj(1, bbox=None)]))
    assert r["counts"]["unchanged"] == 1


def test_diff_added_removed_and_none():
    d = drawing([obj(1), obj(2, layer="K")], units="mm")
    r = dc.diff_drawings(None, d)
    assert r["counts"]["added"] == 2 and r["objects_before"] == 0 and r["objects_after"] == 2
    assert r["units"] == "mm"
    r = dc.diff_drawings(d, None)
    assert r["counts"]["removed"] == 2 and r["objects_after"] == 0 and r["units"] == "mm"
    assert [o["id"] for o in r["objects"]["removed"]] == ["2", "1"]   # sorted by (layer, type, id): K < L
    r = dc.diff_drawings(drawing([obj(1)], units="m"), drawing([obj(1)], units="ft"))
    assert r["units"] == "ft"


def test_diff_layers():
    old = drawing([], layers=[lay(1, "WALLS"), lay(2, "A-DOOR"), lay(3, "GONE"), lay(4, "Z-VIS"),
                              lay(5, "LOCKME")])
    new = drawing([], layers=[lay(1, "A-WALL-EXT"), lay(2, "A-DOOR", color="#ff0000", visible=False,
                                                         locked=True),
                              lay(4, "Z-VIS", visible=False), lay(5, "LOCKME", locked=True),
                              lay(6, "B-NEW"), lay(7, "A-NEW")])
    r = dc.diff_drawings(old, new)
    L = r["layers"]
    assert L["added"] == ["A-NEW", "B-NEW"]
    assert L["removed"] == ["GONE"]
    assert L["renamed"] == [{"from": "WALLS", "to": "A-WALL-EXT"}]
    assert L["changed"] == [{"layer": "A-DOOR", "what": ["colour", "visibility", "lock"]},
                            {"layer": "LOCKME", "what": ["lock"]},
                            {"layer": "Z-VIS", "what": ["visibility"]}]


def test_diff_renamed_and_changed_layer():
    r = dc.diff_drawings(drawing([], layers=[lay(1, "A")]),
                         drawing([], layers=[lay(1, "B", color="#00ff00")]))
    assert r["layers"]["renamed"] == [{"from": "A", "to": "B"}]
    assert r["layers"]["changed"] == [{"layer": "B", "what": ["colour"]}]


def test_diff_counts_on_new_layer_and_sorting():
    o1 = obj(1, layer="OLD", type="line")
    old = drawing([o1, obj(2, layer="B", type="circle"), obj(3, layer="C")])
    new = drawing([moved_copy(o1, 3, layer="NEW"),
                   obj(4, layer="A", type="circle"), obj(5, layer="A", type="circle"),
                   obj(3, layer="C")])
    r = dc.diff_drawings(old, new)
    assert r["by_layer"] == [
        {"layer": "A", "added": 2, "removed": 0, "changed": 0, "moved": 0},
        {"layer": "B", "added": 0, "removed": 1, "changed": 0, "moved": 0},
        {"layer": "NEW", "added": 0, "removed": 0, "changed": 0, "moved": 1},
    ]
    assert r["by_type"] == [
        {"type": "circle", "added": 2, "removed": 1, "changed": 0, "moved": 0},
        {"type": "line", "added": 0, "removed": 0, "changed": 0, "moved": 1},
    ]


def test_diff_lists_sorted_and_limited():
    new = drawing([obj(i, layer=lyr, type=t) for i, lyr, t in
                   [(5, "B", "line"), (3, "A", "line"), (4, "A", "circle"), (1, "B", "arc"), (2, "A", "line")]])
    r = dc.diff_drawings(drawing([]), new)
    assert [o["id"] for o in r["objects"]["added"]] == ["4", "2", "3", "1", "5"]
    assert r["more"] is False
    r = dc.diff_drawings(drawing([]), new, limit=2)
    assert [o["id"] for o in r["objects"]["added"]] == ["4", "2"]
    assert r["more"] is True and r["counts"]["added"] == 5
    assert sum(x["added"] for x in r["by_layer"]) == 5


def test_diff_rounding():
    o = obj(1, bbox=(0, 0, 0, 1, 1, 0))
    r = dc.diff_drawings(drawing([o]), drawing([moved_copy(o, 1.23456, 2.0004, -0.0006)]))
    m = r["objects"]["moved"][0]
    assert m["by"] == [1.235, 2.0, -0.001]
    assert m["distance"] == round(math.sqrt(1.23456 ** 2 + 2.0004 ** 2 + 0.0006 ** 2), 3)


def test_object_status():
    a, b, c, d = obj(1), obj(2, bbox=(0, 0, 0, 5, 5, 0)), obj(3), obj(4)
    old = drawing([a, b, c, d])
    new = drawing([a, moved_copy(b, 2), obj(3, name="x"), obj(5)])
    assert dc.object_status(old, new) == {"1": "unchanged", "2": "moved", "3": "changed",
                                          "4": "removed", "5": "added"}
    assert dc.object_status(None, new) == {k: "added" for k in new.objects}
    assert dc.object_status(old, None) == {k: "removed" for k in old.objects}


def test_object_status_has_no_limit():
    new = drawing([obj(i) for i in range(200)])
    assert len(dc.object_status(None, new)) == 200


# =============================================================== summary lines

def test_summary_totals_line():
    keep = [obj(100 + i) for i in range(233)]
    rm = obj(1)
    mv = obj(2, bbox=(0, 0, 0, 1, 1, 0))
    ch = [obj(3), obj(4), obj(5)]
    old = drawing(keep + [rm, mv] + ch)
    new = drawing(keep + [moved_copy(mv, 1)] + [obj(o.id, name="x") for o in ch] + [obj(6), obj(7)])
    # 233 + 1 + 3 + 2 = 239 ... add one more kept to get 240
    old.objects["999"] = obj(999)
    new.objects["999"] = obj(999)
    r = dc.diff_drawings(old, new)
    assert r["objects_after"] == 240
    assert r["summary"][0] == "2 added, 1 moved, 3 changed, 1 removed (240 objects now)."


def test_summary_totals_only_non_zero_parts():
    r = dc.diff_drawings(drawing([obj(1)]), drawing([obj(1), obj(2), obj(3)]))
    assert r["summary"][0] == "2 added (3 objects now)."
    r = dc.diff_drawings(drawing([obj(1), obj(2)]), drawing([obj(2)]))
    assert r["summary"][0] == "1 removed (1 objects now)." or r["summary"][0].startswith("1 removed (1 object")


def test_summary_nothing_changed():
    d = drawing([obj(i) for i in range(240)])
    r = dc.diff_drawings(d, drawing(list(d.objects.values())))
    assert r["summary"] == ["Nothing changed in the drawing (240 objects)."]


def test_summary_layer_line_example():
    walls = [obj(1, layer="A-WALL-EXT", type="line", bbox=(0, 0, 0, 100, 0, 0))]
    old = drawing(walls)
    new = drawing([moved_copy(walls[0], 0, 120),
                   obj(2, layer="A-WALL-EXT", type="polyline"), obj(3, layer="A-WALL-EXT", type="polyline")])
    r = dc.diff_drawings(old, new)
    assert r["summary"] == ["2 added, 1 moved (3 objects now).",
                            "A-WALL-EXT: 2 polylines added, 1 line moved 120 cm."]


def test_summary_moved_up_to():
    a = obj(1, layer="W", bbox=(0, 0, 0, 1, 1, 0))
    b = obj(2, layer="W", bbox=(0, 0, 0, 1, 1, 0))
    r = dc.diff_drawings(drawing([a, b], units="mm"), drawing([moved_copy(a, 50), moved_copy(b, 0, 120)], units="mm"))
    assert r["summary"][1] == "W: 2 lines moved up to 120 mm."
    r = dc.diff_drawings(drawing([a, b], units="m"), drawing([moved_copy(a, 3), moved_copy(b, 0, 3)], units="m"))
    assert r["summary"][1] == "W: 2 lines moved 3 m."


@pytest.mark.parametrize("word,plural", [("mesh", "meshes"), ("text", "texts"), ("polysurface", "polysurfaces"),
                                         ("subd", "subds"), ("point cloud", "point clouds"),
                                         ("circle", "circles"), ("block", "blocks")])
def test_summary_plurals(word, plural):
    r = dc.diff_drawings(drawing([]), drawing([obj(1, type=word, layer="X"), obj(2, type=word, layer="X")]))
    assert r["summary"][1] == f"X: 2 {plural} added."
    r = dc.diff_drawings(drawing([]), drawing([obj(1, type=word, layer="X")]))
    assert r["summary"][1] == f"X: 1 {word} added."


def test_summary_changed_and_removed_words():
    r = dc.diff_drawings(drawing([obj(1, layer="X"), obj(2, layer="X", type="arc")]),
                         drawing([obj(1, layer="X", name="n")]))
    assert r["summary"][0] == "1 changed, 1 removed (1 objects now)." or \
        r["summary"][0].startswith("1 changed, 1 removed (1 object")
    line = r["summary"][1]
    assert line.startswith("X: ") and line.endswith(".")
    assert "1 line changed" in line and "1 arc removed" in line


def test_summary_layer_table_lines():
    old = drawing([obj(1, layer="A-DOOR")], layers=[lay(1, "WALLS"), lay(2, "A-DOOR"), lay(3, "X")])
    new = drawing([obj(1, layer="A-DOOR")], layers=[lay(1, "A-WALL-EXT"), lay(2, "A-DOOR", color="#123456"),
                                                    lay(4, "A-TEXT")])
    s = dc.diff_drawings(old, new)["summary"]
    for line in ("Layers added: A-TEXT.", "Layers removed: X.", "Layer renamed: WALLS -> A-WALL-EXT.",
                 "Layer A-DOOR: colour changed."):
        assert line in s


def test_summary_at_most_8_lines_biggest_layers_first():
    objs = []
    for i in range(12):
        for k in range(i + 1):
            objs.append(obj(f"{i}-{k}", layer=f"L{i:02d}"))
    r = dc.diff_drawings(drawing([]), drawing(objs))
    s = r["summary"]
    assert len(s) == 8
    assert [line.split(":")[0] for line in s[1:]] == [f"L{i:02d}" for i in range(11, 4, -1)]
    assert [b["layer"] for b in r["by_layer"][:3]] == ["L11", "L10", "L09"]


def test_summary_layer_lines_come_before_object_lines():
    objs = [obj(f"o{i}", layer=f"L{i:02d}") for i in range(10)]
    old = drawing([], layers=[lay(1, "WALLS"), lay(3, "X")])
    new = drawing(objs, layers=[lay(1, "A-WALL-EXT"), lay(4, "A-TEXT")])
    s = dc.diff_drawings(old, new)["summary"]
    assert len(s) == 8
    assert s[0].startswith("10 added")
    assert set(s[1:4]) == {"Layers added: A-TEXT.", "Layers removed: X.", "Layer renamed: WALLS -> A-WALL-EXT."}
    assert all(re.match(r"^L\d\d: 1 line added\.$", x) for x in s[4:])


# =============================================================== compare()

def test_compare_selects_drawings_and_other_files(two_versions):
    proj, v1, v2 = two_versions
    r = dc.compare(proj.p, v1["short"], v2["short"])
    assert r["old"] == v1["short"] and r["new"] == v2["short"]
    assert [e["file"] for e in r["drawings"]] == ["model.3dm", "plan.dwg", "plan.dxf"]
    assert r["other_files"] == {"added": ["extra.pdf"], "changed": ["notes.txt"], "deleted": ["photo.jpg"]}
    assert r["more_drawings"] == 0
    assert json.loads(json.dumps(r)) == r


def test_compare_rhino_entry(two_versions):
    proj, v1, v2 = two_versions
    r = dc.compare(proj.p, v1["short"], v2["short"])
    e = r["drawings"][0]
    assert e["kind"] == "rhino" and e["status"] == "changed" and e["compared"] == "objects"
    assert e["note"] is None and e["picture"] is True
    assert e["units"] == "cm"
    assert e["counts"] == {"added": 1, "removed": 0, "changed": 0, "moved": 1, "unchanged": 1}
    m = e["objects"]["moved"][0]
    assert m["id"] == gid(1) and m["by"] == [0, 120, 0] and m["distance"] == 120
    assert e["summary"][0] == "1 added, 1 moved (3 objects now)."
    assert e["summary"][1] == "Walls: 1 line added, 1 line moved 120 cm."
    assert "model.3dm: 1 added, 1 moved (3 objects now)." in r["summary"]


def test_compare_dxf_and_dwg_entries(two_versions):
    proj, v1, v2 = two_versions
    r = dc.compare(proj.p, v1["short"], v2["short"])
    dwg, dxf = r["drawings"][1], r["drawings"][2]
    assert dxf["kind"] == "dxf" and dxf["compared"] == "objects" and dxf["counts"]["removed"] == 1
    assert dxf["objects"]["removed"][0]["layer"] == "A-WALL"
    assert dwg == {"file": "plan.dwg", "kind": "dwg", "status": "changed", "compared": "file",
                   "note": dc.NOTE_DWG_NO_COPY, "picture": False}
    lines = r["summary"]
    assert any(x.startswith("plan.dwg: changed") and "DWG" in x for x in lines)
    assert lines[-1].startswith("Other files: 1 changed, 1 added") and "1 deleted" in lines[-1]


def test_compare_other_files_line(proj):
    proj.write("a.dxf", plan_dxf_v1(proj.tmp))
    proj.write("b.txt", b"1")
    proj.write("c.txt", b"1")
    v1 = proj.commit("v1")
    proj.write("b.txt", b"2")
    proj.write("c.txt", b"2")
    proj.write("d.txt", b"new")
    r = dc.compare(proj.p, v1["short"])
    assert r["new"] == "disk"
    assert r["drawings"] == []
    assert r["other_files"] == {"added": ["d.txt"], "changed": ["b.txt", "c.txt"], "deleted": []}
    assert r["summary"] == ["Other files: 2 changed, 1 added."]


def test_compare_default_is_head_against_disk(two_versions):
    proj, v1, v2 = two_versions
    r = dc.compare(proj.p)
    assert r["old"] == v2["short"] and r["new"] == "disk" and r["drawings"] == []
    proj.write("plan.dxf", plan_dxf_v1(proj.tmp))
    r = dc.compare(proj.p)
    assert [e["file"] for e in r["drawings"]] == ["plan.dxf"]


def test_compare_case_insensitive_extensions(proj):
    proj.write("A.DXF", plan_dxf_v1(proj.tmp))
    proj.write("B.3DM", rhino_bytes(proj.tmp, [{"id": gid(1), "geom": r_line(0, 0, 1, 1)}]))
    proj.write("C.Dwg", b"dwg")
    v1 = proj.commit("v1")
    assert dc.compare(proj.p, "HEAD", "")["drawings"] == []
    proj.rm("A.DXF")
    proj.rm("B.3DM")
    proj.rm("C.Dwg")
    r = dc.compare(proj.p, v1["short"], "")
    kinds = {e["file"]: (e["kind"], e["status"]) for e in r["drawings"]}
    assert kinds == {"A.DXF": ("dxf", "deleted"), "B.3DM": ("rhino", "deleted"), "C.Dwg": ("dwg", "deleted")}


def test_compare_added_and_deleted_drawings(proj):
    proj.write("old.dxf", plan_dxf_v1(proj.tmp))
    proj.write("old.dwg", b"dwg")
    v1 = proj.commit("v1")
    proj.rm("old.dxf")
    proj.rm("old.dwg")
    proj.write("new.3dm", rhino_bytes(proj.tmp, [{"id": gid(1), "geom": r_line(0, 0, 1, 1)},
                                                 {"id": gid(2), "geom": r_line(0, 0, 2, 1)}]))
    proj.write("new.dwg", b"dwg2")
    v2 = proj.commit("v2")
    r = dc.compare(proj.p, v1["short"], v2["short"])
    by = {e["file"]: e for e in r["drawings"]}
    assert list(by) == ["new.3dm", "new.dwg", "old.dwg", "old.dxf"]
    assert by["new.3dm"]["status"] == "added" and by["new.3dm"]["counts"]["added"] == 2
    assert by["new.3dm"]["objects_before"] == 0
    assert by["old.dxf"]["status"] == "deleted" and by["old.dxf"]["counts"]["removed"] == 3
    assert by["old.dxf"]["objects_after"] == 0
    assert by["new.dwg"]["status"] == "added" and by["new.dwg"]["compared"] == "file"
    assert by["old.dwg"]["status"] == "deleted" and by["old.dwg"]["note"] == dc.NOTE_DWG_NO_COPY
    assert any(x.startswith("new.dwg: added") for x in r["summary"])
    assert any(x.startswith("old.dwg: deleted") for x in r["summary"])
    assert "new.3dm: 2 added (2 objects now)." in r["summary"]


def test_compare_max_drawings(proj):
    for i in range(12):
        proj.write(f"d{i:02d}.dwg", b"v1 %d" % i)
    v1 = proj.commit("v1")
    for i in range(12):
        proj.write(f"d{i:02d}.dwg", b"v2 %d" % i)
    r = dc.compare(proj.p, v1["short"], "")
    assert len(r["drawings"]) == dc.MAX_DRAWINGS == 10
    assert [e["file"] for e in r["drawings"]] == [f"d{i:02d}.dwg" for i in range(10)]
    assert r["more_drawings"] == 2


def test_compare_one_file(two_versions):
    proj, v1, v2 = two_versions
    r = dc.compare(proj.p, v1["short"], v2["short"], file="plan.dxf")
    assert [e["file"] for e in r["drawings"]] == ["plan.dxf"]
    assert r["other_files"] == {"added": [], "changed": [], "deleted": []}
    assert r["more_drawings"] == 0


def test_compare_one_file_same(two_versions):
    proj, v1, v2 = two_versions
    proj.write("same.dxf", plan_dxf_v1(proj.tmp))
    v3 = proj.commit("v3")
    proj.write("same.dwg", b"x")
    v4 = proj.commit("v4")
    r = dc.compare(proj.p, v3["short"], v4["short"], file="same.dxf")
    assert r["drawings"] == [{"file": "same.dxf", "kind": "dxf", "status": "same", "compared": "file",
                              "note": None, "picture": False}]


def test_compare_one_file_in_neither_version(two_versions):
    proj, v1, v2 = two_versions
    with pytest.raises(CompareError):
        dc.compare(proj.p, v1["short"], v2["short"], file="nothere.dxf")


def test_compare_one_file_backslashes_and_hebrew(proj):
    proj.write("תוכניות/קומה א.dxf", plan_dxf_v1(proj.tmp))
    v1 = proj.commit("v1")
    doc = dxf_reload(plan_dxf_v1(proj.tmp), proj.tmp)
    doc.modelspace().add_line((0, 0), (1, 1), dxfattribs={"layer": "A-WALL"})
    proj.write("תוכניות/קומה א.dxf", dxf_bytes(doc, proj.tmp))
    r = dc.compare(proj.p, v1["short"], "", file="תוכניות\\קומה א.dxf")
    e = r["drawings"][0]
    assert e["file"] == "תוכניות/קומה א.dxf" and e["counts"]["added"] == 1
    assert r["summary"][0].startswith("תוכניות/קומה א.dxf: 1 added")


def test_compare_unknown_version(two_versions):
    proj, v1, v2 = two_versions
    with pytest.raises(ProjectError):
        dc.compare(proj.p, "nosuchversion", "")


def test_compare_head_tilde(two_versions):
    proj, v1, v2 = two_versions
    r = dc.compare(proj.p, "HEAD~1", "HEAD")
    assert r["old"] == v1["short"] and r["new"] == v2["short"] and len(r["drawings"]) == 3


def test_compare_unreadable_and_too_big(proj, monkeypatch):
    proj.write("bad.3dm", b"not rhino 1" * 50)
    proj.write("big.dxf", plan_dxf_v1(proj.tmp))
    v1 = proj.commit("v1")
    proj.write("bad.3dm", b"not rhino 2" * 50)
    doc = dxf_reload(plan_dxf_v1(proj.tmp), proj.tmp)
    doc.modelspace().add_line((0, 0), (3, 3))
    proj.write("big.dxf", dxf_bytes(doc, proj.tmp))
    monkeypatch.setattr(dc, "MAX_BYTES", 1000)
    r = dc.compare(proj.p, v1["short"], "")
    by = {e["file"]: e for e in r["drawings"]}
    assert by["bad.3dm"]["compared"] == "file" and by["bad.3dm"]["note"] == dc.NOTE_UNREADABLE
    assert by["bad.3dm"]["picture"] is False
    assert by["big.dxf"]["compared"] == "file" and by["big.dxf"]["note"] == dc.NOTE_TOO_BIG
    assert by["big.dxf"]["status"] == "changed"
    assert "counts" not in by["big.dxf"]


def test_compare_missing_library_note(proj, monkeypatch):
    proj.write("m.3dm", rhino_bytes(proj.tmp, [{"id": gid(1), "geom": r_line(0, 0, 1, 1)}]))
    v1 = proj.commit("v1")
    proj.write("m.3dm", rhino_bytes(proj.tmp, [{"id": gid(1), "geom": r_line(0, 0, 2, 1)}]))
    monkeypatch.setitem(sys.modules, "rhino3dm", None)
    r = dc.compare(proj.p, v1["short"], "")
    e = r["drawings"][0]
    assert e["compared"] == "file" and e["note"] == dc.NOTE_NO_LIBRARY and e["picture"] is False


def _store_picture(root: Path, commit_id: str, file: str, png: bytes):
    d = root / ".archgit" / "pictures" / commit_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "1.png").write_bytes(png)
    im = Image.open(io.BytesIO(png))
    (d / "index.json").write_text(json.dumps([{"file": file, "app": "autocad", "png": "1.png",
                                               "width": im.width, "height": im.height}]), encoding="utf-8")


def png_of(img) -> bytes:
    b = io.BytesIO()
    img.save(b, "PNG")
    return b.getvalue()


def dwg_picture(shift=0, w=120, h=80):
    im = Image.new("RGB", (w, h), (255, 255, 255))
    for x in range(20 + shift, 40 + shift):
        for y in range(20, 40):
            im.putpixel((x, y), (0, 0, 0))
    return png_of(im)


def test_compare_dwg_picture_flag_with_saved_pictures(proj):
    proj.write("plan.dwg", b"dwg v1")
    v1 = proj.commit("v1")
    proj.write("plan.dwg", b"dwg v2")
    v2 = proj.commit("v2")
    _store_picture(proj.root, v1["id"], "plan.dwg", dwg_picture(0))
    r = dc.compare(proj.p, v1["short"], v2["short"])
    assert r["drawings"][0]["picture"] is False
    _store_picture(proj.root, v2["id"], "plan.dwg", dwg_picture(30))
    r = dc.compare(proj.p, v1["short"], v2["short"])
    assert r["drawings"][0]["picture"] is True
    assert r["drawings"][0]["compared"] == "file"


def test_compare_cache_file(two_versions):
    proj, v1, v2 = two_versions
    dc.compare(proj.p, v1["short"], v2["short"])
    cache = proj.root / ".archgit" / "compare"
    o, n = proj.sha_at(v1["short"], "plan.dxf"), proj.sha_at(v2["short"], "plan.dxf")
    f = cache / f"{o}-{n}-{dc.LIST_LIMIT}.json"
    assert f.is_file()
    json.loads(f.read_text(encoding="utf-8"))
    assert str(dc.CACHE_FORMAT) in f.read_text(encoding="utf-8")
    dc.compare(proj.p, v1["short"], v2["short"], file="plan.dxf", limit=7)
    assert (cache / f"{o}-{n}-7.json").is_file()


def test_compare_cache_added_file_is_none(proj):
    proj.write("x.txt", b"x")
    v1 = proj.commit("v1")
    proj.write("new.dxf", plan_dxf_v1(proj.tmp))
    dc.compare(proj.p, v1["short"], "")
    n = proj.sha_at("", "new.dxf")
    assert (proj.root / ".archgit" / "compare" / f"none-{n}-{dc.LIST_LIMIT}.json").is_file()


def test_compare_cache_wrong_format_is_recomputed(two_versions):
    proj, v1, v2 = two_versions
    first = dc.compare(proj.p, v1["short"], v2["short"], file="plan.dxf")
    o, n = proj.sha_at(v1["short"], "plan.dxf"), proj.sha_at(v2["short"], "plan.dxf")
    f = proj.root / ".archgit" / "compare" / f"{o}-{n}-{dc.LIST_LIMIT}.json"
    f.write_text(json.dumps({"format": -999, "cache_format": -999, "counts": "garbage"}), encoding="utf-8")
    again = dc.compare(proj.p, v1["short"], v2["short"], file="plan.dxf")
    assert again["drawings"] == first["drawings"]
    f.write_text("{not json", encoding="utf-8")
    assert dc.compare(proj.p, v1["short"], v2["short"], file="plan.dxf")["drawings"] == first["drawings"]


def test_compare_cache_cannot_be_written(two_versions):
    proj, v1, v2 = two_versions
    (proj.root / ".archgit" / "compare").write_bytes(b"a file, not a folder")
    r = dc.compare(proj.p, v1["short"], v2["short"])
    assert r["drawings"][2]["counts"]["removed"] == 1


def test_compare_from_a_subfolder(two_versions):
    proj, v1, v2 = two_versions
    (proj.root / "Sub").mkdir()
    r = dc.compare(str(proj.root / "Sub"), v1["short"], v2["short"])
    assert [e["file"] for e in r["drawings"]] == ["model.3dm", "plan.dwg", "plan.dxf"]


def test_compare_dxf_layer_rename_end_to_end(proj):
    v1d = plan_dxf_v1(proj.tmp)
    proj.write("p.dxf", v1d)
    v1 = proj.commit("v1")
    doc = dxf_reload(v1d, proj.tmp)
    doc.layers.get("A-WALL").rename("A-WALL-EXT")
    doc.layers.add("A-TEXT")
    proj.write("p.dxf", dxf_bytes(doc, proj.tmp))
    e = dc.compare(proj.p, v1["short"], "")["drawings"][0]
    assert e["layers"]["renamed"] == [{"from": "A-WALL", "to": "A-WALL-EXT"}]
    assert e["layers"]["added"] == ["A-TEXT"] and e["layers"]["removed"] == []
    assert "Layer renamed: A-WALL -> A-WALL-EXT." in e["summary"]
    # objects on a renamed layer (same Layer.id) are not "changed"
    assert e["counts"]["changed"] == 0 and e["counts"]["unchanged"] == 3


def test_compare_rhino_layer_rename_end_to_end(proj):
    obs = [{"id": gid(1), "geom": r_line(0, 0, 1, 1), "layer": gid(900)}]
    proj.write("m.3dm", rhino_bytes(proj.tmp, obs, [{"id": gid(900), "name": "WALLS"}]))
    v1 = proj.commit("v1")
    proj.write("m.3dm", rhino_bytes(proj.tmp, obs, [{"id": gid(900), "name": "A-WALL", "color": (255, 0, 0)}]))
    e = dc.compare(proj.p, v1["short"], "")["drawings"][0]
    assert e["layers"]["renamed"] == [{"from": "WALLS", "to": "A-WALL"}]
    assert e["layers"]["changed"] == [{"layer": "A-WALL", "what": ["colour"]}]


# =============================================================== pair()

def test_pair_info(two_versions):
    proj, v1, v2 = two_versions
    old, new, info = dc.pair(proj.p, v1["short"], v2["short"], "model.3dm")
    assert isinstance(old, Drawing) and isinstance(new, Drawing)
    assert set(info) == {"root", "file", "kind", "old", "new", "old_id", "new_id", "old_sha", "new_sha"}
    assert Path(info["root"]).resolve() == proj.root.resolve()
    assert info["file"] == "model.3dm" and info["kind"] == "rhino"
    assert info["old"] == v1["short"] and info["new"] == v2["short"]
    assert info["old_id"] == v1["id"] and info["new_id"] == v2["id"]
    assert info["old_sha"] == proj.sha_at(v1["short"], "model.3dm")
    assert info["new_sha"] == proj.sha_at(v2["short"], "model.3dm")
    json.dumps(info)


def test_pair_disk_and_added(two_versions):
    proj, v1, v2 = two_versions
    proj.write("new.dxf", plan_dxf_v1(proj.tmp))
    old, new, info = dc.pair(proj.p, "HEAD", "", "new.dxf")
    assert old is None and isinstance(new, Drawing)
    assert info["new"] == "disk" and info["new_id"] is None and info["old_sha"] is None
    assert info["new_sha"] == proj.sha_at("", "new.dxf")


def test_pair_errors(two_versions, monkeypatch):
    proj, v1, v2 = two_versions
    with pytest.raises(CompareError) as e:
        dc.pair(proj.p, v1["short"], v2["short"], "plan.dwg")
    assert str(e.value) == dc.NOTE_DWG_NO_COPY
    with pytest.raises(CompareError):
        dc.pair(proj.p, v1["short"], v2["short"], "nothere.dxf")
    monkeypatch.setattr(dc, "MAX_BYTES", 100)
    with pytest.raises(CompareError) as e:
        dc.pair(proj.p, v1["short"], v2["short"], "plan.dxf")
    assert str(e.value) == dc.NOTE_TOO_BIG


# =============================================================== render()

def rgb(img, x, y):
    return img.getpixel((x, y))[:3]


def near(c, want, tol=3):
    return all(abs(a - b) <= tol for a, b in zip(c, want))


def blend(fg, alpha, bg=(255, 255, 255)):
    return tuple(round(b + (f - b) * alpha / 255) for f, b in zip(fg, bg))


def open_png(data: bytes):
    assert data[:8] == PNG_SIG
    return Image.open(io.BytesIO(data)).convert("RGB")


def pixels(img, colour, tol=0):
    w, h = img.size
    px = img.load()
    return [(x, y) for y in range(h) for x in range(w) if near(px[x, y], colour, tol)]


def rect_lines(x0, y0, x1, y1):
    return [[(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]]


def frame_obj(i="frame", x1=100, y1=50):
    return obj(i, bbox=(0, 0, 0, x1, y1, 0), lines=rect_lines(0, 0, x1, y1))


def seg(i, x0, y0, x1, y1, **kw):
    return obj(i, bbox=(min(x0, x1), min(y0, y1), 0, max(x0, x1), max(y0, y1), 0),
               lines=[[(x0, y0), (x1, y1)]], **kw)


def test_render_colours_and_background():
    f = frame_obj()
    gone = seg("gone", 10, 10, 90, 10)
    new_line = seg("new", 10, 40, 90, 40)
    old, new = drawing([f, gone]), drawing([f, new_line])
    img = open_png(cp.render(old, new, dc.object_status(old, new), size=600, zoom="all"))
    w, h = img.size
    for x, y in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
        assert rgb(img, x, y) == cp.BG
    assert len(pixels(img, cp.UNCHANGED)) > 100
    assert len(pixels(img, cp.ADD)) > 100
    assert len(pixels(img, cp.DEL)) > 30
    # Y flip: the new line (y=40) is in the upper part, the removed one (y=10) in the lower part
    ys_add = [y for _, y in pixels(img, cp.ADD)]
    ys_del = [y for _, y in pixels(img, cp.DEL)]
    assert max(ys_add) < h / 2 < min(ys_del)


def test_render_dashed_red():
    f = frame_obj()
    gone = seg("gone", 0, 25, 100, 25)
    old, new = drawing([f, gone]), drawing([f])
    img = open_png(cp.render(old, new, {"frame": "unchanged", "gone": "removed"}, size=800, zoom="all"))
    red = pixels(img, cp.DEL)
    row = max({y for _, y in red}, key=lambda y: sum(1 for _, yy in red if yy == y))
    xs = sorted(x for x, y in red if y == row)
    runs, start = [], xs[0]
    for a, b in zip(xs, xs[1:]):
        if b != a + 1:
            runs.append((start, a))
            start = b
    runs.append((start, xs[-1]))
    assert len(runs) >= 10
    inner = runs[1:-1]
    assert all(cp.DASH - 2 <= (b - a + 1) <= cp.DASH + 2 for a, b in inner)
    gaps = [n[0] - p[1] - 1 for p, n in zip(runs, runs[1:])]
    assert all(cp.DASH - 2 <= g <= cp.DASH + 2 for g in gaps[1:-1])
    # 2 px thick
    col = runs[len(runs) // 2][0] + 1
    assert sum(1 for x, y in red if x == col) == 2


def test_render_halo_colours():
    f = frame_obj()
    # short lines (< 15% of the drawing area each way): small enough for a halo (fix round rule)
    gone = seg("gone", 45, 10, 55, 10)
    new_line = seg("new", 45, 40, 55, 40)
    old, new = drawing([f, gone]), drawing([f, new_line])
    img = open_png(cp.render(old, new, dc.object_status(old, new), size=600, zoom="all"))
    add_ys = [y for _, y in pixels(img, cp.ADD)]
    del_ys = [y for _, y in pixels(img, cp.DEL)]
    add_x = sorted(x for x, _ in pixels(img, cp.ADD))[len(add_ys) // 2]
    del_x = sorted(x for x, _ in pixels(img, cp.DEL))[len(del_ys) // 2]
    halo_add = blend(cp.HALO_ADD[:3], cp.HALO_ADD[3])
    halo_del = blend(cp.HALO_DEL[:3], cp.HALO_DEL[3])
    assert near(rgb(img, add_x, min(add_ys) - 3), halo_add, 4)
    assert near(rgb(img, add_x, max(add_ys) + 3), halo_add, 4)
    assert near(rgb(img, del_x, min(del_ys) - 3), halo_del, 4)
    assert rgb(img, add_x, min(add_ys) - 12) == cp.BG


def test_render_halo_at_least_12px_for_a_tiny_change():
    f = frame_obj()
    dot = obj("dot", bbox=(50, 25, 0, 50, 25, 0), lines=[[(50, 25), (50, 25)]])
    old, new = drawing([f]), drawing([f, dot])
    img = open_png(cp.render(old, new, dc.object_status(old, new), size=600, zoom="all"))
    halo = pixels(img, blend(cp.HALO_ADD[:3], cp.HALO_ADD[3]), 4)
    xs, ys = [x for x, _ in halo], [y for _, y in halo]
    assert max(xs) - min(xs) + 1 >= 12 and max(ys) - min(ys) + 1 >= 12


def test_render_stroke_widths():
    f = frame_obj()
    keep = seg("keep", 50, 5, 50, 45)          # vertical unchanged: 1 px
    add = seg("add", 25, 5, 25, 45)            # vertical added: 2 px
    old, new = drawing([f, keep]), drawing([f, keep, add])
    img = open_png(cp.render(old, new, dc.object_status(old, new), size=600, zoom="all"))
    w, h = img.size
    mid = h // 2
    grey = [x for x in range(w) if rgb(img, x, mid) == cp.UNCHANGED]
    green = [x for x in range(w) if rgb(img, x, mid) == cp.ADD]
    # the frame's two vertical sides + the kept line: each 1 px
    assert len(grey) == 3
    assert len(green) == 2 and green[1] == green[0] + 1


def test_render_new_lines_drawn_over_old():
    f = frame_obj()
    o = seg("s", 10, 20, 90, 20)
    changed = seg("s", 10, 20, 90, 20, name="renamed")
    old, new = drawing([f, o]), drawing([f, changed])
    status = dc.object_status(old, new)
    assert status["s"] == "changed"
    img = open_png(cp.render(old, new, status, size=600, zoom="all"))
    assert pixels(img, cp.DEL) == []      # the old lines are fully covered by the new ones
    assert pixels(img, cp.CHANGED)        # changed in place is orange since the fix round


def test_render_moved_shows_both_places():
    f = frame_obj()
    o = seg("s", 10, 10, 40, 10)
    old, new = drawing([f, o]), drawing([f, moved_copy(o, 0, 30)])
    img = open_png(cp.render(old, new, dc.object_status(old, new), size=600, zoom="all"))
    assert pixels(img, cp.DEL) and pixels(img, cp.ADD)
    assert min(y for _, y in pixels(img, cp.DEL)) > max(y for _, y in pixels(img, cp.ADD))


def test_render_bbox_rectangle_when_no_lines():
    f = frame_obj()
    box = obj("box", bbox=(10, 10, 0, 40, 40, 0), lines=[])
    old, new = drawing([f]), drawing([f, box])
    img = open_png(cp.render(old, new, {"frame": "unchanged", "box": "added"}, size=600, zoom="all"))
    g = pixels(img, cp.ADD)
    assert len(g) > 200
    xs, ys = [x for x, _ in g], [y for _, y in g]
    cx, cy = (min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2
    assert rgb(img, cx, cy) != cp.ADD   # an outline, not filled


def test_render_missing_status_counts_as_unchanged():
    f = frame_obj()
    a = seg("a", 10, 10, 90, 40)
    b = seg("a", 10, 40, 90, 10)
    img = open_png(cp.render(drawing([f, a]), drawing([f, b]), {}, size=600, zoom="all"))
    assert pixels(img, cp.ADD) == [] and pixels(img, cp.DEL) == []
    assert pixels(img, cp.UNCHANGED)


def test_render_size_and_aspect():
    f = frame_obj(x1=100, y1=50)
    d = drawing([f])
    img = open_png(cp.render(d, d, {}, size=800, zoom="all"))
    assert img.width == 800
    lo, hi = 800 / 2, (800 - 2 * cp.MARGIN) / 2 + 2 * cp.MARGIN
    assert lo - 2 <= img.height <= hi + 2
    tall = drawing([frame_obj(x1=50, y1=100)])
    assert open_png(cp.render(tall, tall, {}, size=800, zoom="all")).height == 800


@pytest.mark.parametrize("size,long", [(50, 200), (199, 200), (5000, 3000), (3000, 3000)])
def test_render_size_clamped(size, long):
    d = drawing([frame_obj()])
    img = open_png(cp.render(d, d, {}, size=size, zoom="all"))
    assert max(img.size) == long


def test_render_short_side_at_least_200():
    d = drawing([seg("w", 0, 0, 1000, 1, )])
    img = open_png(cp.render(d, d, {}, size=1200, zoom="all"))
    assert img.width == 1200 and img.height >= 200


def test_render_margin_kept_free():
    d = drawing([frame_obj()])
    img = open_png(cp.render(d, d, {}, size=600, zoom="all"))
    w, h = img.size
    M = cp.MARGIN
    for x in range(w):
        for y in list(range(M)) + list(range(h - M, h)):
            assert rgb(img, x, y) == cp.BG
    for y in range(h):
        for x in list(range(M)) + list(range(w - M, w)):
            assert rgb(img, x, y) == cp.BG
    assert pixels(img, cp.UNCHANGED)


def test_render_zero_size_frame_is_square():
    d = drawing([obj("p", bbox=(5, 5, 0, 5, 5, 0), lines=[[(4.9, 5), (5.1, 5)], [(5, 4.9), (5, 5.1)]])])
    img = open_png(cp.render(d, d, {}, size=600, zoom="all"))
    assert img.size == (600, 600)
    flat = drawing([seg("f", 0, 0, 10, 0)])
    img = open_png(cp.render(flat, flat, {}, size=600, zoom="all"))
    assert img.size == (600, 600)   # zero height -> square around it (side = 10)


def _big_and_small():
    f = frame_obj(x1=1000, y1=1000)
    small = seg("s", 500, 500, 510, 500)
    old, new = drawing([f]), drawing([f, small])
    return old, new, dc.object_status(old, new)


def test_render_zoom_changes_frame():
    old, new, st = _big_and_small()
    img_all = open_png(cp.render(old, new, st, size=1000, zoom="all"))
    img_ch = open_png(cp.render(old, new, st, size=1000, zoom="changes"))
    span = lambda img: (lambda xs: max(xs) - min(xs) + 1)([x for x, _ in pixels(img, cp.ADD)])  # noqa: E731
    area = 1000 - 2 * cp.MARGIN
    assert span(img_all) < 0.03 * area
    # changes frame: 10 wide + 25% each side = 15, but at least 5% of 1000 = 50 -> line is 20% of it
    assert 0.15 * area <= span(img_ch) <= 0.25 * area
    assert img_ch.size == (1000, 1000)
    img_auto = open_png(cp.render(old, new, st, size=1000, zoom="auto"))
    assert img_auto.tobytes() == img_ch.tobytes()


def test_render_auto_uses_all_for_big_changes():
    f = frame_obj(x1=1000, y1=1000)
    big = seg("b", 0, 100, 900, 100)
    old, new = drawing([f]), drawing([f, big])
    st = dc.object_status(old, new)
    a = open_png(cp.render(old, new, st, size=600, zoom="auto"))
    b = open_png(cp.render(old, new, st, size=600, zoom="all"))
    assert a.tobytes() == b.tobytes()
    # wide but low change: auto needs BOTH narrower and lower than 50%, so still "all"


def test_render_no_change_means_all():
    d = drawing([frame_obj(x1=1000, y1=1000), seg("x", 1, 1, 2, 2)])
    a = open_png(cp.render(d, d, dc.object_status(d, d), size=500, zoom="changes"))
    b = open_png(cp.render(d, d, dc.object_status(d, d), size=500, zoom="all"))
    assert a.tobytes() == b.tobytes()


def test_render_nothing_to_draw():
    for old, new in ((drawing([]), drawing([])), (None, drawing([])), (drawing([]), None),
                     (drawing([obj(1, bbox=None)]), None)):
        with pytest.raises(CompareError) as e:
            cp.render(old, new, {})
        assert str(e.value) == "There's nothing to draw in this drawing."


def test_render_added_file_only_new():
    new = drawing([seg("a", 0, 0, 10, 10)])
    img = open_png(cp.render(None, new, dc.object_status(None, new), size=400))
    assert pixels(img, cp.ADD)


def test_render_without_pillow(monkeypatch):
    for m in [m for m in sys.modules if m == "PIL" or m.startswith("PIL.")]:
        monkeypatch.setitem(sys.modules, m, None)
    d = drawing([frame_obj()])
    with pytest.raises(CompareError) as e:
        cp.render(d, d, {})
    assert str(e.value) == dc.NOTE_NO_LIBRARY


def test_render_real_drawings(tmp_path):
    L = [{"id": gid(900), "name": "W"}]
    a = dc.load("rhino", rhino_bytes(tmp_path, [{"id": gid(1), "geom": r_line(0, 0, 100, 0)},
                                                {"id": gid(2), "geom": r_line(0, 0, 0, 100)}], L))
    b = dc.load("rhino", rhino_bytes(tmp_path, [{"id": gid(1), "geom": r_line(0, 50, 100, 50)},
                                                {"id": gid(2), "geom": r_line(0, 0, 0, 100)}], L))
    img = open_png(cp.render(a, b, dc.object_status(a, b), size=400, zoom="all"))
    assert pixels(img, cp.ADD) and pixels(img, cp.DEL) and pixels(img, cp.UNCHANGED)


# =============================================================== pixel_diff()

def _panels(img, w, h, n):
    M = cp.MARGIN
    if img.width == n * w + (n + 1) * M:
        xs = [M + i * (w + M) for i in range(n)]
    else:
        assert img.width == n * w + (n - 1) * M, img.size
        xs = [i * (w + M) for i in range(n)]
    y0 = M if img.height == h + 2 * M else 0
    assert img.height in (h, h + 2 * M)
    return xs, y0


def test_pixel_diff_three_panels():
    a, b = dwg_picture(0), dwg_picture(40)
    img = open_png(cp.pixel_diff(a, b))
    xs, y0 = _panels(img, 120, 80, 3)
    ox, nx, cx = xs
    assert rgb(img, ox + 25, y0 + 25) == (0, 0, 0)      # old panel: the old square
    assert rgb(img, nx + 65, y0 + 25) == (0, 0, 0)      # new panel: the moved square
    assert rgb(img, cx + 65, y0 + 30) == cp.DEL          # changed pixel
    assert rgb(img, cx + 25, y0 + 30) == cp.DEL          # removed pixel also differs
    assert rgb(img, cx + 100, y0 + 70) == (255, 255, 255)  # same white -> stays white
    gap = (ox + 120 + nx) // 2
    assert rgb(img, gap, y0 + 30) == cp.BG


def test_pixel_diff_light_grey_and_grow():
    base = Image.new("RGB", (100, 60), (255, 255, 255))
    for x in range(10, 30):
        for y in range(10, 30):
            base.putpixel((x, y), (0, 0, 0))
    changed = base.copy()
    changed.putpixel((70, 40), (0, 0, 0))     # one differing pixel
    changed.putpixel((80, 40), (230, 230, 230))  # differs by 25: not a change
    img = open_png(cp.pixel_diff(png_of(base), png_of(changed)))
    xs, y0 = _panels(img, 100, 60, 3)
    cx = xs[2]
    grey = rgb(img, cx + 20, y0 + 20)
    assert near(grey, (178, 178, 178), 2)       # black blended 70% towards white
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            assert rgb(img, cx + 70 + dx, y0 + 40 + dy) == cp.DEL
    assert rgb(img, cx + 72, y0 + 40) != cp.DEL
    assert rgb(img, cx + 80, y0 + 40) != cp.DEL


def test_pixel_diff_different_sizes_two_panels():
    img = open_png(cp.pixel_diff(dwg_picture(0, 120, 80), dwg_picture(0, 120, 90)))
    assert img.width in (2 * 120 + cp.MARGIN, 2 * 120 + 3 * cp.MARGIN)
    assert pixels(img, cp.DEL) == []


def test_pixel_diff_scaled_down_never_up():
    big = Image.new("RGB", (2000, 1000), (255, 255, 255))
    img = open_png(cp.pixel_diff(png_of(big), png_of(big), size=500))
    assert max(img.size) <= 3 * 500 + 4 * cp.MARGIN
    assert img.height in (250, 250 + 2 * cp.MARGIN)
    small = open_png(cp.pixel_diff(dwg_picture(), dwg_picture(), size=1200))
    _panels(small, 120, 80, 3)


def test_pixel_diff_jpeg_input():
    im = Image.new("RGB", (64, 48), (255, 255, 255))
    b = io.BytesIO()
    im.save(b, "JPEG")
    img = open_png(cp.pixel_diff(b.getvalue(), png_of(im)))
    _panels(img, 64, 48, 3)


def test_pixel_diff_bad_input():
    with pytest.raises(CompareError):
        cp.pixel_diff(b"not a picture", dwg_picture())
    with pytest.raises(CompareError):
        cp.pixel_diff(dwg_picture(), b"")


# =============================================================== picture()

@pytest.fixture
def rhino_proj(proj):
    L = [{"id": gid(900), "name": "W"}]
    proj.write("model.3dm", rhino_bytes(proj.tmp, [{"id": gid(1), "geom": r_line(0, 0, 100, 0)},
                                                   {"id": gid(2), "geom": r_line(0, 0, 0, 100)}], L))
    v1 = proj.commit("v1")
    proj.write("model.3dm", rhino_bytes(proj.tmp, [{"id": gid(1), "geom": r_line(0, 50, 100, 50)},
                                                   {"id": gid(2), "geom": r_line(0, 0, 0, 100)}], L))
    v2 = proj.commit("v2")
    return proj, v1, v2


def test_picture_from_objects(rhino_proj):
    proj, v1, v2 = rhino_proj
    data = cp.picture(proj.p, v1["short"], v2["short"], "model.3dm", size=500, zoom="all")
    img = open_png(data)
    assert max(img.size) == 500 and pixels(img, cp.ADD) and pixels(img, cp.DEL)
    o, n = proj.sha_at(v1["short"], "model.3dm"), proj.sha_at(v2["short"], "model.3dm")
    f = proj.root / ".archgit" / "compare" / f"{o}-{n}-all-500.png"
    assert f.is_file() and f.read_bytes()[:8] == PNG_SIG


def test_picture_defaults_and_single_drawing(rhino_proj):
    proj, v1, v2 = rhino_proj
    proj.write("model.3dm", rhino_bytes(proj.tmp, [{"id": gid(1), "geom": r_line(0, 70, 100, 70)}],
                                        [{"id": gid(900), "name": "W"}]))
    img = open_png(cp.picture(proj.p))     # HEAD vs disk, the only drawing that differs
    assert max(img.size) == 1200
    o, n = proj.sha_at("HEAD", "model.3dm"), proj.sha_at("", "model.3dm")
    assert (proj.root / ".archgit" / "compare" / f"{o}-{n}-auto-1200.png").is_file()


def test_picture_needs_file_when_several_differ(rhino_proj):
    proj, v1, v2 = rhino_proj
    proj.write("other.dxf", plan_dxf_v1(proj.tmp))
    v3 = proj.commit("v3")
    with pytest.raises(CompareError):
        cp.picture(proj.p, v1["short"], v3["short"])
    assert open_png(cp.picture(proj.p, v1["short"], v3["short"], "other.dxf"))


def test_picture_cache_cannot_be_written(rhino_proj):
    proj, v1, v2 = rhino_proj
    (proj.root / ".archgit" / "compare").write_bytes(b"x")
    assert open_png(cp.picture(proj.p, v1["short"], v2["short"], "model.3dm"))


def test_picture_dwg_falls_back_to_saved_pictures(proj):
    proj.write("plan.dwg", b"dwg v1")
    v1 = proj.commit("v1")
    proj.write("plan.dwg", b"dwg v2")
    v2 = proj.commit("v2")
    _store_picture(proj.root, v1["id"], "plan.dwg", dwg_picture(0))
    _store_picture(proj.root, v2["id"], "plan.dwg", dwg_picture(40))
    img = open_png(cp.picture(proj.p, v1["short"], v2["short"], "plan.dwg"))
    _panels(img, 120, 80, 3)
    assert pixels(img, cp.DEL)
    # cached with "pix" for zoom, named from the sha1 of the two saved pictures
    o, n = hashlib.sha1(dwg_picture(0)).hexdigest(), hashlib.sha1(dwg_picture(40)).hexdigest()
    assert (proj.root / ".archgit" / "compare" / f"{o}-{n}-pix-1200.png").is_file()


def test_picture_dwg_without_pictures(proj):
    proj.write("plan.dwg", b"dwg v1")
    v1 = proj.commit("v1")
    proj.write("plan.dwg", b"dwg v2")
    v2 = proj.commit("v2")
    with pytest.raises(CompareError) as e:
        cp.picture(proj.p, v1["short"], v2["short"], "plan.dwg")
    assert str(e.value) == cp.NO_PICTURE
    _store_picture(proj.root, v1["id"], "plan.dwg", dwg_picture(0))
    with pytest.raises(CompareError) as e:
        cp.picture(proj.p, v1["short"], v2["short"], "plan.dwg")
    assert str(e.value) == cp.NO_PICTURE
    _store_picture(proj.root, v2["id"], "plan.dwg", dwg_picture(10))
    proj.write("plan.dwg", b"dwg v3")
    with pytest.raises(CompareError) as e:
        cp.picture(proj.p, v2["short"], "", "plan.dwg")
    assert str(e.value) == cp.NO_PICTURE


def test_picture_unreadable_falls_back(proj):
    proj.write("bad.3dm", b"broken 1" * 40)
    v1 = proj.commit("v1")
    proj.write("bad.3dm", b"broken 2" * 40)
    v2 = proj.commit("v2")
    with pytest.raises(CompareError) as e:
        cp.picture(proj.p, v1["short"], v2["short"], "bad.3dm")
    assert str(e.value) == cp.NO_PICTURE
    _store_picture(proj.root, v1["id"], "bad.3dm", dwg_picture(0))
    _store_picture(proj.root, v2["id"], "bad.3dm", dwg_picture(5))
    assert open_png(cp.picture(proj.p, v1["short"], v2["short"], "bad.3dm"))


def test_picture_unknown_version(rhino_proj):
    proj, _, _ = rhino_proj
    with pytest.raises(ProjectError):
        cp.picture(proj.p, "nosuchversion", "", "model.3dm")


def test_diff_renamed_layer_objects_are_not_changed():
    old = drawing([obj(1, layer="WALLS"), obj(2, layer="WALLS")], layers=[lay(1, "WALLS")])
    new = drawing([obj(1, layer="A-WALL")], layers=[lay(1, "A-WALL")])
    r = dc.diff_drawings(old, new)
    assert r["counts"] == {"added": 0, "removed": 1, "changed": 0, "moved": 0, "unchanged": 1}
    assert r["objects"]["removed"][0]["layer"] == "A-WALL"
    assert r["by_layer"] == [{"layer": "A-WALL", "added": 0, "removed": 1, "changed": 0, "moved": 0}]
    # a real move to another layer is still a layer change
    old = drawing([obj(1, layer="A")], layers=[lay(1, "A"), lay(2, "B")])
    new = drawing([obj(1, layer="B")], layers=[lay(1, "A"), lay(2, "B")])
    assert dc.diff_drawings(old, new)["objects"]["changed"][0]["what"] == ["layer"]


def test_picture_no_drawing_changed(rhino_proj):
    proj, v1, v2 = rhino_proj
    with pytest.raises(CompareError):
        cp.picture(proj.p, v2["short"], "")


def test_render_bad_zoom():
    d = drawing([frame_obj()])
    with pytest.raises(CompareError):
        cp.render(d, d, {}, zoom="sideways")
