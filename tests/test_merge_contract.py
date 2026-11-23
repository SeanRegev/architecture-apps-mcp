"""Independent black-box tests for drawing_merge.merge3 (Phase 5), written from the contract only
(commit 0e93343, module docstring of drawing_merge.py). Real Rhino files (rhino3dm) and real DXF
files (ezdxf); the merged bytes are read back with drawing_compare.load and the libraries."""
from __future__ import annotations

import builtins
import itertools
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

r = pytest.importorskip("rhino3dm")
ezdxf = pytest.importorskip("ezdxf")

from arch_apps_mcp import drawing_compare as dc  # noqa: E402
from arch_apps_mcp import drawing_merge as dm  # noqa: E402

_TMP = Path(tempfile.mkdtemp(prefix="merge_contract_"))
_n = itertools.count()
ZERO = {"added": 0, "removed": 0, "changed": 0, "moved": 0}
NO_LAYERS = {"added": [], "removed": [], "changed": []}


# ------------------------------------------------------------------ Rhino builders

def _tmp(ext: str) -> Path:
    return _TMP / f"f{next(_n)}{ext}"


def rbytes(f, version: int = 7) -> bytes:
    p = _tmp(".3dm")
    assert f.Write(str(p), version)
    return p.read_bytes()


def rread(data: bytes):
    f = r.File3dm.FromByteArray(data)
    assert f is not None
    return f


def redit(data: bytes, fn, version: int = 7) -> bytes:
    f = rread(data)
    fn(f)
    return rbytes(f, version)


def lidx(f, name: str) -> int:
    for la in f.Layers:
        if la.Name == name:
            return la.Index
    raise KeyError(name)


def lid(f, name: str) -> str:
    for la in f.Layers:
        if la.Name == name:
            return str(la.Id)
    raise KeyError(name)


def robj(f, name: str):
    for o in f.Objects:
        if o.Attributes.Name == name:
            return o
    raise KeyError(name)


def rattrs(f, layer: str, name: str):
    a = r.ObjectAttributes()
    a.LayerIndex = lidx(f, layer)
    a.Name = name
    return a


def rhino_base(version: int = 7) -> bytes:
    f = r.File3dm()
    f.Settings.ModelUnitSystem = r.UnitSystem.Centimeters
    f.Layers.AddLayer("A-WALL", (255, 0, 0, 255))
    f.Layers.AddLayer("A-DOOR", (0, 255, 0, 255))
    f.Layers.AddLayer("EMPTY", (0, 0, 255, 255))
    f.Layers.AddLayer("קירות", (10, 20, 30, 255))
    f.Objects.AddLine(r.Point3d(0, 0, 0), r.Point3d(100, 0, 0), rattrs(f, "A-WALL", "wall"))
    f.Objects.AddLine(r.Point3d(0, 50, 0), r.Point3d(100, 50, 0), rattrs(f, "A-WALL", "wall2"))
    f.Objects.AddBrep(r.Brep.CreateFromBox(r.Box(r.BoundingBox(0, 0, 0, 10, 10, 10))),
                      rattrs(f, "A-DOOR", "door"))
    f.Objects.AddCircle(r.Circle(r.Point3d(50, 50, 0), 10), rattrs(f, "קירות", "column"))
    return rbytes(f, version)


def move(f, name: str, dy: float = 10.0):
    robj(f, name).Geometry.Translate(r.Vector3d(0, dy, 0))


def colour(f, name: str, rgb=(1, 2, 3)):
    a = robj(f, name).Attributes
    a.ColorSource = r.ObjectColorSource.ColorFromObject
    a.ObjectColor = (*rgb, 255)


def delete(f, name: str):
    f.Objects.Delete(robj(f, name).Attributes.Id)


def add_poly(f, layer: str, name: str, x: float = 0.0):
    f.Objects.AddPolyline(r.Polyline([r.Point3d(x, 0, 0), r.Point3d(x + 5, 5, 0),
                                      r.Point3d(x + 9, 1, 0)]), rattrs(f, layer, name))


def rload(data: bytes) -> dc.Drawing:
    return dc.load("rhino", data)


def names(d: dc.Drawing) -> dict[str, dc.Obj]:
    return {o.name: o for o in d.objects.values()}


def ids(data: bytes) -> dict[str, str]:
    return {o.name: o.id for o in rload(data).objects.values()}


def layer_ids(d: dc.Drawing) -> dict[str, str]:
    return {la.name: la.id for la in d.layers.values()}


def merged(res: dict) -> bytes:
    assert res["status"] == "merged", res
    assert isinstance(res["data"], (bytes, bytearray)) and res["data"]
    assert res["note"] is None
    return bytes(res["data"])


def check_shape(res: dict):
    assert set(res) >= {"status", "data", "conflicts", "applied", "layers", "renumbered", "note"}
    assert set(res["applied"]) == {"added", "removed", "changed", "moved"}
    assert set(res["layers"]) == {"added", "removed", "changed"}


# ------------------------------------------------------------------ Rhino: object rules

def test_theirs_equals_base_keeps_ours():
    base = rhino_base()
    ours = redit(base, lambda f: (move(f, "wall", 20), colour(f, "door")))
    res = dm.merge3("rhino", base, ours, base)
    check_shape(res)
    out = rload(merged(res))
    assert names(out)["wall"].bbox[1] == pytest.approx(20)
    assert res["applied"] == ZERO and res["layers"] == NO_LAYERS
    assert res["conflicts"] == [] and res["renumbered"] == []
    door = robj(rread(res["data"]), "door").Attributes
    assert tuple(door.ObjectColor)[:3] == (1, 2, 3)


def test_ours_equals_base_takes_theirs_add_replace_remove():
    base = rhino_base()
    i = ids(base)

    def edit(f):
        move(f, "door", 30)                      # moved
        colour(f, "wall2", (9, 9, 9))            # changed (attributes only)
        delete(f, "column")                      # removed
        add_poly(f, "A-WALL", "new")             # added
    theirs = redit(base, edit)
    t_ids = ids(theirs)
    res = dm.merge3("rhino", base, base, theirs)
    out = rload(merged(res))
    n = names(out)
    assert set(n) == {"wall", "wall2", "door", "new"}
    assert n["door"].bbox[1] == pytest.approx(30)
    assert n["new"].id == t_ids["new"]                       # ids kept
    for k in ("wall", "wall2", "door"):
        assert n[k].id == i[k]
    assert n["new"].layer == "A-WALL"
    assert tuple(robj(rread(res["data"]), "wall2").Attributes.ObjectColor)[:3] == (9, 9, 9)
    assert res["applied"] == {"added": 1, "removed": 1, "changed": 1, "moved": 1}
    assert res["conflicts"] == []


def test_both_sides_different_objects_combined():
    base = rhino_base()
    ours = redit(base, lambda f: (move(f, "wall", 5), add_poly(f, "A-DOOR", "ours-new")))
    theirs = redit(base, lambda f: (move(f, "door", 7), add_poly(f, "A-WALL", "theirs-new", 50)))
    res = dm.merge3("rhino", base, ours, theirs)
    out = names(rload(merged(res)))
    assert out["wall"].bbox[1] == pytest.approx(5)
    assert out["door"].bbox[1] == pytest.approx(7)
    assert {"ours-new", "theirs-new", "wall2", "column"} <= set(out)
    assert res["applied"] == {"added": 1, "removed": 0, "changed": 0, "moved": 1}


def test_ours_equals_theirs_same_change_no_conflict():
    base = rhino_base()
    ours = redit(base, lambda f: move(f, "wall", 12))
    theirs = redit(base, lambda f: move(f, "wall", 12))
    res = dm.merge3("rhino", base, ours, theirs)
    out = names(rload(merged(res)))
    assert out["wall"].bbox[1] == pytest.approx(12)
    assert res["conflicts"] == []


def test_both_removed_same_object_no_conflict():
    base = rhino_base()
    ours = redit(base, lambda f: delete(f, "column"))
    theirs = redit(base, lambda f: delete(f, "column"))
    res = dm.merge3("rhino", base, ours, theirs)
    assert "column" not in names(rload(merged(res)))


def test_object_conflict_fields_and_description():
    base = rhino_base()
    i = ids(base)
    ours = redit(base, lambda f: move(f, "wall", 8))
    theirs = redit(base, lambda f: delete(f, "wall"))
    res = dm.merge3("rhino", base, ours, theirs)
    check_shape(res)
    assert res["status"] == "conflicts" and res["data"] is None
    (c,) = res["conflicts"]
    assert c == {"id": f"obj:{i['wall']}", "what": "object", "type": "line", "layer": "A-WALL",
                 "name": "wall", "ours": "moved", "theirs": "removed",
                 "description": "Line on A-WALL: moved in this option, removed in the other.",
                 "chosen": None}


def test_conflict_choices_ours_and_theirs():
    base = rhino_base()
    i = ids(base)
    cid = f"obj:{i['wall']}"
    ours = redit(base, lambda f: move(f, "wall", 8))
    theirs = redit(base, lambda f: delete(f, "wall"))
    keep = dm.merge3("rhino", base, ours, theirs, {cid: "ours"})
    out = names(rload(merged(keep)))
    assert out["wall"].bbox[1] == pytest.approx(8)
    assert keep["conflicts"][0]["chosen"] == "ours"       # decided conflicts are still listed
    assert keep["applied"] == ZERO
    take = dm.merge3("rhino", base, ours, theirs, {cid: "theirs"})
    assert "wall" not in names(rload(merged(take)))
    assert take["conflicts"][0]["chosen"] == "theirs"
    assert take["applied"] == {"added": 0, "removed": 1, "changed": 0, "moved": 0}


def test_attribute_change_counts_as_state_changed_vs_moved():
    base = rhino_base()
    i = ids(base)
    ours = redit(base, lambda f: colour(f, "door"))
    theirs = redit(base, lambda f: move(f, "door", 3))
    res = dm.merge3("rhino", base, ours, theirs)
    (c,) = res["conflicts"]
    assert c["id"] == f"obj:{i['door']}" and c["type"] == "polysurface"
    assert c["ours"] == "changed" and c["theirs"] == "moved"
    assert c["layer"] == "A-DOOR" and c["name"] == "door"
    assert c["description"] == "Polysurface on A-DOOR: changed in this option, moved in the other."


def test_both_changed_shape_differently_conflict_and_theirs_wins():
    base = rhino_base()
    i = ids(base)
    ours = redit(base, lambda f: move(f, "column", 4))
    theirs = redit(base, lambda f: robj(f, "column").Geometry.Scale(2.0))
    res = dm.merge3("rhino", base, ours, theirs)
    (c,) = res["conflicts"]
    assert c["ours"] == "moved" and c["theirs"] == "changed" and c["layer"] == "קירות"
    out = dm.merge3("rhino", base, ours, theirs, {c["id"]: "theirs"})
    want = names(rload(theirs))["column"]
    got = names(rload(merged(out)))["column"]
    assert got.shape == want.shape and got.id == i["column"]
    assert out["applied"]["changed"] == 1


def test_conflicts_sorted_by_id_and_partial_choices():
    base = rhino_base()
    ours = redit(base, lambda f: (move(f, "wall", 1), move(f, "wall2", 1), move(f, "door", 1)))
    theirs = redit(base, lambda f: (move(f, "wall", 2), move(f, "wall2", 2), move(f, "door", 2)))
    res = dm.merge3("rhino", base, ours, theirs)
    cids = [c["id"] for c in res["conflicts"]]
    assert len(cids) == 3 and cids == sorted(cids)
    part = dm.merge3("rhino", base, ours, theirs, {cids[0]: "theirs"})
    assert part["status"] == "conflicts" and part["data"] is None
    assert [c["chosen"] for c in part["conflicts"]] == ["theirs", None, None]
    full = dm.merge3("rhino", base, ours, theirs, {c: "ours" for c in cids})
    merged(full)


def test_writing_starts_from_ours_preserves_ours_only_content():
    base = rhino_base()

    def ours_edit(f):
        a = robj(f, "wall").Attributes
        a.SetUserString("room", "סלון")
        colour(f, "wall2", (7, 8, 9))
        add_poly(f, "EMPTY", "ours-only")
        f.Layers.AddLayer("OURS-LAYER", (1, 1, 1, 255))
    ours = redit(base, ours_edit)
    theirs = redit(base, lambda f: move(f, "door", 2))
    res = dm.merge3("rhino", base, ours, theirs)
    data = merged(res)
    f = rread(data)
    assert robj(f, "wall").Attributes.GetUserString("room") == "סלון"
    assert tuple(robj(f, "wall2").Attributes.ObjectColor)[:3] == (7, 8, 9)
    out, o = rload(data), rload(ours)
    assert out.units == "cm"
    no = names(o)
    for k in ("wall", "wall2", "column", "ours-only"):
        assert names(out)[k].shape == no[k].shape and names(out)[k].id == no[k].id
    assert names(out)["ours-only"].layer == "EMPTY"
    assert layer_ids(out) == layer_ids(o)


# ------------------------------------------------------------------ Rhino: layers

def test_layer_added_in_theirs_keeps_layer_id_and_object_on_it():
    base = rhino_base()

    def edit(f):
        f.Layers.AddLayer("A-NEW", (5, 5, 5, 255))
        add_poly(f, "A-NEW", "on-new")
    theirs = redit(base, edit)
    t = rload(theirs)
    res = dm.merge3("rhino", base, base, theirs)
    out = rload(merged(res))
    assert layer_ids(out)["A-NEW"] == layer_ids(t)["A-NEW"]
    assert names(out)["on-new"].layer == "A-NEW"
    assert res["layers"] == {"added": ["A-NEW"], "removed": [], "changed": []}
    assert res["applied"]["added"] == 1


def test_layer_changed_in_theirs_taken():
    base = rhino_base()

    def edit(f):
        f.Layers[lidx(f, "A-DOOR")].Color = (200, 100, 50, 255)
    theirs = redit(base, edit)
    res = dm.merge3("rhino", base, base, theirs)
    out = rload(merged(res))
    door = [la for la in out.layers.values() if la.name == "A-DOOR"][0]
    assert door.color == "#c86432"
    assert res["layers"] == {"added": [], "removed": [], "changed": ["A-DOOR"]}


def test_layer_removed_in_theirs_is_removed_when_unused():
    base = rhino_base()
    theirs = redit(base, lambda f: f.Layers.Delete(f.Layers[lidx(f, "EMPTY")].Id))
    assert "EMPTY" not in layer_ids(rload(theirs))
    res = dm.merge3("rhino", base, base, theirs)
    out = rload(merged(res))
    assert "EMPTY" not in layer_ids(out)
    assert res["layers"]["removed"] == ["EMPTY"]


def test_layer_removed_in_theirs_but_used_in_ours_is_kept_without_conflict():
    base = rhino_base()
    ours = redit(base, lambda f: add_poly(f, "EMPTY", "now-used"))
    theirs = redit(base, lambda f: f.Layers.Delete(f.Layers[lidx(f, "EMPTY")].Id))
    res = dm.merge3("rhino", base, ours, theirs)
    out = rload(merged(res))
    assert "EMPTY" in layer_ids(out)
    assert layer_ids(out)["EMPTY"] == layer_ids(rload(base))["EMPTY"]
    assert names(out)["now-used"].layer == "EMPTY"
    assert res["conflicts"] == [] and res["layers"]["removed"] == []


def test_object_from_theirs_goes_on_layer_by_id_even_if_ours_renamed_it():
    base = rhino_base()
    door_layer = layer_ids(rload(base))["A-DOOR"]

    def ours_edit(f):
        f.Layers[lidx(f, "A-DOOR")].Name = "דלתות"
    ours = redit(base, ours_edit)
    theirs = redit(base, lambda f: add_poly(f, "A-DOOR", "frame"))
    res = dm.merge3("rhino", base, ours, theirs)
    out = rload(merged(res))
    assert names(out)["frame"].layer == "דלתות"
    assert layer_ids(out)["דלתות"] == door_layer and "A-DOOR" not in layer_ids(out)


def test_layer_conflict_fields_and_choice():
    base = rhino_base()
    wall_layer = layer_ids(rload(base))["A-WALL"]

    def rename(new):
        def edit(f):
            f.Layers[lidx(f, "A-WALL")].Name = new
        return edit
    ours = redit(base, rename("WALL-OURS"))
    theirs = redit(base, rename("WALL-THEIRS"))
    res = dm.merge3("rhino", base, ours, theirs)
    assert res["status"] == "conflicts" and res["data"] is None
    (c,) = res["conflicts"]
    assert c["id"] == f"layer:{wall_layer}" and c["what"] == "layer" and c["type"] == "layer"
    assert c["layer"] == "WALL-OURS"
    assert c["ours"] == "changed" and c["theirs"] == "changed" and c["chosen"] is None
    assert isinstance(c["description"], str) and c["description"].strip()
    assert "\n" not in c["description"]
    out = rload(merged(dm.merge3("rhino", base, ours, theirs, {c["id"]: "theirs"})))
    assert layer_ids(out).get("WALL-THEIRS") == wall_layer
    out = rload(merged(dm.merge3("rhino", base, ours, theirs, {c["id"]: "ours"})))
    assert layer_ids(out).get("WALL-OURS") == wall_layer


def test_layer_removed_in_ours_changed_in_theirs_is_conflict():
    base = rhino_base()
    ours = redit(base, lambda f: f.Layers.Delete(f.Layers[lidx(f, "EMPTY")].Id))

    def edit(f):
        f.Layers[lidx(f, "EMPTY")].Color = (1, 1, 1, 255)
    theirs = redit(base, edit)
    res = dm.merge3("rhino", base, ours, theirs)
    (c,) = res["conflicts"]
    assert c["what"] == "layer" and c["ours"] == "removed" and c["theirs"] == "changed"


# ------------------------------------------------------------------ Rhino: file version

@pytest.mark.parametrize("ours_v, theirs_v, want", [(7, 7, 70), (7, 8, 70), (8, 7, 80)])
def test_rhino_archive_version_follows_ours(ours_v, theirs_v, want):
    base = rhino_base(7)
    ours = redit(base, lambda f: move(f, "wall", 1), version=ours_v)
    theirs = redit(base, lambda f: move(f, "door", 1), version=theirs_v)
    res = dm.merge3("rhino", base, ours, theirs)
    assert rread(merged(res)).ArchiveVersion == want


# ------------------------------------------------------------------ Rhino: file_only

@pytest.mark.parametrize("kind, sides", [
    ("dwg", (b"a", b"b", b"c")), ("pdf", (b"a", b"b", b"c")),
    ("rhino", (None, b"b", b"c")), ("rhino", (b"a", None, b"c")), ("rhino", (b"a", b"b", None)),
    ("dxf", (None, b"b", b"c"))])
def test_file_only_not_three(kind, sides):
    res = dm.merge3(kind, *sides)
    assert res["status"] == "file_only" and res["data"] is None
    assert res["note"] == dm.NOTE_NOT_THREE


@pytest.mark.parametrize("which", [0, 1, 2])
def test_file_only_unreadable(which):
    base = rhino_base()
    sides = [base, redit(base, lambda f: move(f, "wall")), redit(base, lambda f: move(f, "door"))]
    sides[which] = b"this is not a drawing"
    res = dm.merge3("rhino", *sides)
    assert res["status"] == "file_only" and res["data"] is None
    assert res["note"] == dc.NOTE_UNREADABLE


def _no_libs(monkeypatch):
    real = builtins.__import__

    def fake(name, *a, **k):
        if name.startswith(("rhino3dm", "ezdxf")):
            raise ImportError(name)
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", fake)


def test_file_only_no_library(monkeypatch):
    base = rhino_base()
    ours = redit(base, lambda f: move(f, "wall"))
    theirs = redit(base, lambda f: move(f, "door"))
    dbase = dxf_base()
    dours = dedit(dbase, lambda d, h: d.entitydb[h["wall"]].translate(0, 1, 0))
    dtheirs = dedit(dbase, lambda d, h: d.entitydb[h["door"]].translate(0, 1, 0))
    _no_libs(monkeypatch)
    for kind, sides in (("rhino", (base, ours, theirs)), ("dxf", (dbase, dours, dtheirs))):
        res = dm.merge3(kind, *sides)
        assert res["status"] == "file_only" and res["note"] == dc.NOTE_NO_LIBRARY
        assert res["data"] is None


def test_file_only_units_differ():
    base = rhino_base()
    ours = redit(base, lambda f: move(f, "wall"))

    def edit(f):
        f.Settings.ModelUnitSystem = r.UnitSystem.Meters
        move(f, "door")
    theirs = redit(base, edit)
    res = dm.merge3("rhino", base, ours, theirs)
    assert res["status"] == "file_only" and res["note"] == dm.NOTE_UNITS


@pytest.mark.parametrize("side", ["ours", "theirs"])
def test_file_only_unsupported_rhino_material(side):
    base = rhino_base()
    plain = redit(base, lambda f: move(f, "wall"))

    def edit(f):
        m = r.Material()
        m.Name = "Concrete"
        f.Materials.Add(m)
        move(f, "door")
    odd = redit(base, edit)
    ours, theirs = (odd, plain) if side == "ours" else (plain, odd)
    res = dm.merge3("rhino", base, ours, theirs)
    assert res["status"] == "file_only" and res["note"] == dm.NOTE_UNSUPPORTED
    assert res["data"] is None


def test_file_only_unsupported_rhino_group():
    base = rhino_base()
    ours = redit(base, lambda f: move(f, "wall"))

    def edit(f):
        g = r.Group()
        g.Name = "G1"
        f.Groups.Add(g)
    theirs = redit(base, edit)
    res = dm.merge3("rhino", base, ours, theirs)
    assert res["status"] == "file_only" and res["note"] == dm.NOTE_UNSUPPORTED


def test_file_only_verify_failed(monkeypatch):
    base = rhino_base()
    ours = redit(base, lambda f: move(f, "wall"))
    theirs = redit(base, lambda f: move(f, "door"))
    real = dc.load

    def lying(kind, data):
        d = real(kind, data)
        if bytes(data) not in (base, ours, theirs):      # the merged result, read back
            d.objects = {}
        return d
    monkeypatch.setattr(dc, "load", lying)
    if hasattr(dm, "load"):
        monkeypatch.setattr(dm, "load", lying)
    res = dm.merge3("rhino", base, ours, theirs)
    assert res["status"] == "file_only" and res["note"] == dm.NOTE_VERIFY_FAILED
    assert res["data"] is None


def test_notes_are_plain_short_sentences():
    for note in (dm.NOTE_NOT_THREE, dm.NOTE_UNITS, dm.NOTE_UNSUPPORTED, dm.NOTE_VERIFY_FAILED):
        assert note.endswith(".") and "\n" not in note
        for word in ("merge", "commit", "branch", "git"):
            assert word not in note.lower()
    assert dm.CompareError is dc.CompareError


def test_merge3_is_pure_inputs_untouched():
    base = rhino_base()
    ours = redit(base, lambda f: move(f, "wall"))
    theirs = redit(base, lambda f: move(f, "door"))
    copies = (bytes(base), bytes(ours), bytes(theirs))
    dm.merge3("rhino", base, ours, theirs)
    assert (base, ours, theirs) == copies


# ------------------------------------------------------------------ DXF builders

def dxf_base(version: str = "R2010", fmt: str = "asc") -> bytes:
    doc = ezdxf.new(version)
    doc.header["$INSUNITS"] = 6
    doc.layers.add("A-WALL", color=1)
    doc.layers.add("A-DOOR", color=3)
    doc.layers.add("קירות", color=5)
    doc.layers.add("EMPTY", color=7)
    msp = doc.modelspace()
    msp.add_line((0, 0), (10, 0), dxfattribs={"layer": "A-WALL"})
    msp.add_lwpolyline([(0, 0), (1, 0), (1, 2)], dxfattribs={"layer": "A-DOOR"})
    msp.add_circle((5, 5), 1, dxfattribs={"layer": "קירות"})
    return dbytes(doc, fmt)


def dbytes(doc, fmt: str = "asc") -> bytes:
    p = _tmp(".dxf")
    doc.saveas(str(p), fmt=fmt)
    return p.read_bytes()


def dread(data: bytes):
    p = _tmp(".dxf")
    p.write_bytes(data)
    return ezdxf.readfile(str(p))


def handles(doc) -> dict[str, str]:
    out = {}
    for e in doc.modelspace():
        key = {"LINE": "wall", "LWPOLYLINE": "door", "CIRCLE": "column"}.get(e.dxftype())
        if key and key not in out:
            out[key] = e.dxf.handle
    return out


def dedit(data: bytes, fn, fmt: str | None = None) -> bytes:
    doc = dread(data)
    h = handles(doc)
    fn(doc, h)
    if fmt is None:
        fmt = "bin" if data.startswith(b"AutoCAD Binary DXF") else "asc"
    return dbytes(doc, fmt)


def dload(data: bytes) -> dc.Drawing:
    return dc.load("dxf", data)


# ------------------------------------------------------------------ DXF: rules and writing

def test_dxf_take_theirs_and_keep_ours():
    base = dxf_base()
    h = handles(dread(base))
    ours = dedit(base, lambda d, h: d.entitydb[h["wall"]].translate(0, 3, 0))

    def edit(d, h):
        d.entitydb[h["door"]].translate(0, 4, 0)
        d.modelspace().delete_entity(d.entitydb[h["column"]])
        d.modelspace().add_line((20, 20), (30, 30), dxfattribs={"layer": "קירות"})
    theirs = dedit(base, edit)
    res = dm.merge3("dxf", base, ours, theirs)
    check_shape(res)
    out = dload(merged(res))
    objs = out.objects
    assert objs[h["wall"]].bbox[1] == pytest.approx(3)
    assert objs[h["door"]].bbox[1] == pytest.approx(4)
    assert h["column"] not in objs
    added = [o for o in objs.values() if o.bbox and o.bbox[0] == pytest.approx(20)]
    assert len(added) == 1 and added[0].layer == "קירות" and added[0].type == "line"
    assert res["applied"] == {"added": 1, "removed": 1, "changed": 0, "moved": 1}
    assert out.units == "m"


@pytest.mark.parametrize("version, code", [("R2010", "AC1024"), ("R2018", "AC1032"),
                                           ("R2000", "AC1015")])
@pytest.mark.parametrize("fmt", ["asc", "bin"])
def test_dxf_version_and_format_kept(version, code, fmt):
    base = dxf_base(version, fmt)
    ours = dedit(base, lambda d, h: d.entitydb[h["wall"]].translate(0, 1, 0))
    theirs = dedit(base, lambda d, h: d.entitydb[h["door"]].translate(0, 1, 0))
    data = merged(dm.merge3("dxf", base, ours, theirs))
    assert data.startswith(b"AutoCAD Binary DXF") == (fmt == "bin")
    assert dread(data).dxfversion == code


def test_dxf_object_conflict_id_is_handle():
    base = dxf_base()
    h = handles(dread(base))
    ours = dedit(base, lambda d, h: d.entitydb[h["wall"]].translate(0, 1, 0))
    theirs = dedit(base, lambda d, h: d.modelspace().delete_entity(d.entitydb[h["wall"]]))
    res = dm.merge3("dxf", base, ours, theirs)
    assert res["status"] == "conflicts" and res["data"] is None
    (c,) = res["conflicts"]
    assert c["id"] == f"obj:{h['wall']}" and c["type"] == "line" and c["layer"] == "A-WALL"
    assert c["name"] == "" and c["ours"] == "moved" and c["theirs"] == "removed"
    assert c["description"] == "Line on A-WALL: moved in this option, removed in the other."
    out = dload(merged(dm.merge3("dxf", base, ours, theirs, {c["id"]: "theirs"})))
    assert h["wall"] not in out.objects


def test_dxf_colour_is_part_of_state():
    base = dxf_base()
    h = handles(dread(base))

    def ours_edit(d, h):
        d.entitydb[h["door"]].dxf.color = 4
    ours = dedit(base, ours_edit)
    theirs = dedit(base, lambda d, h: d.entitydb[h["door"]].translate(0, 1, 0))
    res = dm.merge3("dxf", base, ours, theirs)
    (c,) = res["conflicts"]
    assert c["id"] == f"obj:{h['door']}" and c["ours"] == "changed" and c["theirs"] == "moved"


def test_dxf_layer_conflict_by_layer_table_handle():
    base = dxf_base()
    wall_layer = layer_ids(dload(base))["A-WALL"]

    def col(n):
        def edit(d, h):
            d.layers.get("A-WALL").color = n
        return edit
    ours, theirs = dedit(base, col(2)), dedit(base, col(4))
    res = dm.merge3("dxf", base, ours, theirs)
    (c,) = res["conflicts"]
    assert c["id"] == f"layer:{wall_layer}" and c["what"] == "layer" and c["layer"] == "A-WALL"
    out = dread(merged(dm.merge3("dxf", base, ours, theirs, {c["id"]: "theirs"})))
    assert out.layers.get("A-WALL").color == 4


def test_dxf_layer_added_and_removed_but_used_kept():
    base = dxf_base()

    def theirs_edit(d, h):
        d.layers.remove("EMPTY")
        d.layers.add("NEW-LAYER", color=2)
        d.modelspace().add_circle((40, 40), 2, dxfattribs={"layer": "NEW-LAYER"})
    theirs = dedit(base, theirs_edit)
    ours = dedit(base, lambda d, h: d.modelspace().add_line((50, 50), (60, 60),
                                                             dxfattribs={"layer": "EMPTY"}))
    res = dm.merge3("dxf", base, ours, theirs)
    out = dload(merged(res))
    li = layer_ids(out)
    assert "EMPTY" in li and "NEW-LAYER" in li
    theirs_handle = layer_ids(dload(theirs))["NEW-LAYER"]
    ours_handles = set(dload(ours).objects) | set(layer_ids(dload(ours)).values())
    if theirs_handle in ours_handles:   # both sides counted handles from the same seed
        assert li["NEW-LAYER"] != theirs_handle and theirs_handle in res["renumbered"]
    else:
        assert li["NEW-LAYER"] == theirs_handle
    circle = [o for o in out.objects.values() if o.type == "circle" and o.layer == "NEW-LAYER"]
    assert len(circle) == 1
    assert res["layers"] == {"added": ["NEW-LAYER"], "removed": [], "changed": []}
    assert res["conflicts"] == []


def test_dxf_layer_removed_when_unused():
    base = dxf_base()
    theirs = dedit(base, lambda d, h: d.layers.remove("EMPTY"))
    res = dm.merge3("dxf", base, base, theirs)
    assert "EMPTY" not in layer_ids(dload(merged(res)))
    assert res["layers"]["removed"] == ["EMPTY"]


def test_dxf_renumbered_when_handle_used_in_ours_by_a_layer():
    base = dxf_base()
    ours_doc = dread(base)
    lay = ours_doc.layers.add("OURS-NEW")
    used = lay.dxf.handle
    ours = dbytes(ours_doc)
    theirs_doc = dread(base)
    line = theirs_doc.modelspace().add_line((70, 70), (80, 80), dxfattribs={"layer": "A-WALL"})
    assert line.dxf.handle == used                   # same handle seed on both sides
    theirs = dbytes(theirs_doc)
    res = dm.merge3("dxf", base, ours, theirs)
    out = dload(merged(res))
    assert res["renumbered"] == [used]
    mine = [o for o in out.objects.values() if o.bbox and o.bbox[0] == pytest.approx(70)]
    assert len(mine) == 1 and mine[0].id != used and mine[0].layer == "A-WALL"
    assert "OURS-NEW" in layer_ids(out)


def test_dxf_both_added_different_objects_with_same_handle():
    """Both sides add a new entity after the same version, so ezdxf gives both the same handle.
    They are different new objects (absent in base): both are kept, theirs gets a new handle."""
    base = dxf_base()
    od = dread(base)
    c = od.modelspace().add_circle((90, 90), 3, dxfattribs={"layer": "A-DOOR"})
    ours = dbytes(od)
    td = dread(base)
    ln = td.modelspace().add_line((70, 70), (80, 80), dxfattribs={"layer": "A-WALL"})
    assert c.dxf.handle == ln.dxf.handle
    theirs = dbytes(td)
    res = dm.merge3("dxf", base, ours, theirs)
    out = dload(merged(res))
    assert out.objects[c.dxf.handle].type == "circle"
    lines = [o for o in out.objects.values() if o.bbox and o.bbox[0] == pytest.approx(70)]
    assert len(lines) == 1 and lines[0].id != c.dxf.handle
    assert res["renumbered"] == [ln.dxf.handle]


def test_dxf_renumbered_empty_when_no_clash_and_rhino_never_renumbers():
    base = dxf_base()
    theirs = dedit(base, lambda d, h: d.modelspace().add_line((1, 1), (2, 2)))
    res = dm.merge3("dxf", base, base, theirs)
    merged(res)
    assert res["renumbered"] == []
    rb = rhino_base()
    rres = dm.merge3("rhino", rb, redit(rb, lambda f: add_poly(f, "A-WALL", "a")),
                     redit(rb, lambda f: add_poly(f, "A-WALL", "b", 30)))
    assert rres["renumbered"] == []


def _dxf_block(doc, name="Door"):
    blk = doc.blocks.new(name=name)
    blk.add_line((0, 0), (1, 1))
    return blk


def test_dxf_insert_of_identical_block_is_merged():
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 6
    doc.layers.add("A-WALL")
    _dxf_block(doc)
    doc.modelspace().add_line((0, 0), (10, 0), dxfattribs={"layer": "A-WALL"})
    doc.modelspace().add_blockref("Door", (1, 1))
    base = dbytes(doc)
    ours = dedit(base, lambda d, h: d.entitydb[h["wall"]].translate(0, 2, 0))
    theirs = dedit(base, lambda d, h: d.modelspace().add_blockref("Door", (5, 5)))
    res = dm.merge3("dxf", base, ours, theirs)
    out = dload(merged(res))
    assert sum(o.type == "block" for o in out.objects.values()) == 2
    assert res["applied"]["added"] == 1


@pytest.mark.parametrize("change", ["block_def", "insert_changed_block", "text", "paperspace",
                                    "linetype", "textstyle", "dimstyle"])
def test_dxf_unsupported_changes(change):
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 6
    doc.layers.add("A-WALL")
    _dxf_block(doc)
    doc.modelspace().add_line((0, 0), (10, 0), dxfattribs={"layer": "A-WALL"})
    doc.modelspace().add_lwpolyline([(0, 0), (1, 0)])
    base = dbytes(doc)
    plain = dedit(base, lambda d, h: d.entitydb[h["wall"]].translate(0, 2, 0))

    def edit(d, h):
        if change == "block_def":
            _dxf_block(d, "Window")
        elif change == "insert_changed_block":
            d.blocks.get("Door").add_circle((0, 0), 1)
            d.modelspace().add_blockref("Door", (5, 5))
        elif change == "text":
            d.modelspace().add_text("שלום", dxfattribs={"insert": (3, 3)})
        elif change == "paperspace":
            d.paperspace().add_line((0, 0), (5, 5))
        elif change == "linetype":
            d.linetypes.add("MYDASH", pattern=[0.5, 0.25, -0.25])
        elif change == "textstyle":
            d.styles.add("MYSTYLE", font="arial.ttf")
        elif change == "dimstyle":
            d.dimstyles.new("MYDIM")
        d.entitydb[h["door"]].translate(0, 1, 0)
    odd = dedit(base, edit)
    res = dm.merge3("dxf", base, plain, odd)
    assert res["status"] == "file_only" and res["note"] == dm.NOTE_UNSUPPORTED
    assert res["data"] is None
    res = dm.merge3("dxf", base, odd, plain)      # the same change on our side
    assert res["status"] == "file_only" and res["note"] == dm.NOTE_UNSUPPORTED


def test_dxf_insert_whose_block_differs_in_ours_is_unsupported():
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 6
    _dxf_block(doc)
    doc.modelspace().add_line((0, 0), (10, 0))
    base = dbytes(doc)
    ours = dedit(base, lambda d, h: d.blocks.get("Door").add_circle((0, 0), 2))
    theirs = dedit(base, lambda d, h: d.modelspace().add_blockref("Door", (5, 5)))
    res = dm.merge3("dxf", base, ours, theirs)
    assert res["status"] == "file_only" and res["note"] == dm.NOTE_UNSUPPORTED


def test_dxf_units_differ():
    base = dxf_base()

    def edit(d, h):
        d.header["$INSUNITS"] = 4
    theirs = dedit(base, edit)
    res = dm.merge3("dxf", base, base, theirs)
    assert res["status"] == "file_only" and res["note"] == dm.NOTE_UNITS


def test_dxf_unreadable_side():
    base = dxf_base()
    res = dm.merge3("dxf", base, b"0\nSECTION\nnonsense", base)
    assert res["status"] == "file_only" and res["note"] == dc.NOTE_UNREADABLE


def test_rhino_bytes_as_dxf_are_unreadable():
    rb = rhino_base()
    res = dm.merge3("dxf", rb, rb, rb)
    assert res["status"] == "file_only" and res["note"] == dc.NOTE_UNREADABLE


def test_hebrew_names_survive_rhino_merge():
    base = rhino_base()
    theirs = redit(base, lambda f: add_poly(f, "קירות", "קיר חדש"))
    out = rload(merged(dm.merge3("rhino", base, base, theirs)))
    assert names(out)["קיר חדש"].layer == "קירות"


def test_unique_tmp_dir_not_reused_between_calls():
    # two merges in a row give independent results (no shared temp file left behind)
    base = rhino_base()
    a = merged(dm.merge3("rhino", base, base, redit(base, lambda f: move(f, "wall", 1))))
    b = merged(dm.merge3("rhino", base, base, redit(base, lambda f: move(f, "wall", 2))))
    assert names(rload(a))["wall"].bbox[1] == pytest.approx(1)
    assert names(rload(b))["wall"].bbox[1] == pytest.approx(2)
