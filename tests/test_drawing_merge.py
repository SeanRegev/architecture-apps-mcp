"""Tests for drawing_merge.merge3 (Phase 5): three-way object merge of real Rhino and DXF files."""
from __future__ import annotations

import builtins
import subprocess
import sys
import textwrap
from pathlib import Path

import ezdxf
import pytest
import rhino3dm as r

from arch_apps_mcp import drawing_compare as dc
from arch_apps_mcp import drawing_merge as dm


# ------------------------------------------------------------------ Rhino builders

@pytest.fixture
def tmp(tmp_path):
    n = iter(range(10_000))

    def path(ext=".3dm") -> Path:
        return tmp_path / f"f{next(n)}{ext}"
    return path


def write(f, p: Path, version: int = 7) -> bytes:
    assert f.Write(str(p), version)
    return p.read_bytes()


def li(f, name: str) -> int:
    for la in f.Layers:
        if la.FullPath == name or la.Name == name:
            return la.Index
    raise KeyError(name)


def lid(f, name: str) -> str:
    return str(f.Layers[li(f, name)].Id)


def at(f, layer: str, name: str) -> r.ObjectAttributes:
    a = r.ObjectAttributes()
    a.LayerIndex = li(f, layer)
    a.Name = name
    return a


def obj(f, name: str):
    for o in f.Objects:
        if o.Attributes.Name == name:
            return o
    raise KeyError(name)


def rbase(tmp, version: int = 7) -> bytes:
    f = r.File3dm()
    f.Settings.ModelUnitSystem = r.UnitSystem.Centimeters
    f.Layers.AddLayer("Walls", (255, 0, 0, 255))
    f.Layers.AddLayer("קירות", (0, 0, 255, 255))
    f.Layers.AddLayer("Doors", (0, 255, 0, 255))
    f.Layers.AddLayer("Empty", (9, 9, 9, 255))
    f.Objects.AddLine(r.Point3d(0, 0, 0), r.Point3d(100, 0, 0), at(f, "Walls", "w1"))
    f.Objects.AddLine(r.Point3d(0, 50, 0), r.Point3d(100, 50, 0), at(f, "Walls", "w2"))
    f.Objects.AddCircle(r.Circle(r.Point3d(50, 50, 0), 10), at(f, "קירות", "col"))
    f.Objects.AddBrep(r.Brep.CreateFromBox(r.Box(r.BoundingBox(0, 0, 0, 10, 10, 10))),
                      at(f, "Doors", "door"))
    f.Objects.AddExtrusion(r.Extrusion.Create(r.Circle(r.Point3d(0, 0, 0), 1).ToNurbsCurve(),
                                              3, True), at(f, "Walls", "pipe"))
    return write(f, tmp(), version)


def redit(tmp, data: bytes, fn, version: int = 7) -> bytes:
    f = r.File3dm.FromByteArray(data)
    fn(f)
    return write(f, tmp(), version)


def move(f, name, dy=10.0):
    obj(f, name).Geometry.Translate(r.Vector3d(0, dy, 0))


def recolour(f, name, rgb=(1, 2, 3)):
    a = obj(f, name).Attributes
    a.ColorSource = r.ObjectColorSource.ColorFromObject
    a.ObjectColor = (*rgb, 255)


def remove(f, name):
    f.Objects.Delete(obj(f, name).Attributes.Id)


def add_line(f, layer, name, x=200.0):
    f.Objects.AddLine(r.Point3d(x, 0, 0), r.Point3d(x + 5, 5, 0), at(f, layer, name))


def resize_circle(f, name, radius):
    o = obj(f, name)
    f.Objects.Delete(o.Attributes.Id)
    a = o.Attributes
    f.Objects.Add(r.Circle(r.Point3d(50, 50, 0), radius).ToNurbsCurve(), a)


def by_name(data: bytes, kind="rhino") -> dict:
    return {o.name: o for o in dc.load(kind, data).objects.values()}


def layers_by_name(data: bytes, kind="rhino") -> dict:
    return {la.name: la for la in dc.load(kind, data).layers.values()}


def ok(res) -> bytes:
    assert res["status"] == "merged", res
    assert res["note"] is None and isinstance(res["data"], bytes)
    return res["data"]


def archive(tmp, data: bytes) -> int:
    p = tmp()
    p.write_bytes(data)
    return r.File3dm.ReadArchiveVersion(str(p))


# ------------------------------------------------------------------ Rhino: merging

def test_rhino_non_overlapping_changes_merged(tmp):
    base = rbase(tmp)

    def ours_edit(f):
        f.Layers.AddLayer("Ours only", (5, 5, 5, 255))          # shifts layer indexes
        move(f, "w1", 20)
        add_line(f, "Doors", "ours new")
    ours = redit(tmp, base, ours_edit)

    def theirs_edit(f):
        f.Layers.AddLayer("ריהוט", (7, 7, 7, 255))               # same index as "Ours only"
        f.Layers.AddLayer("Sub", (8, 8, 8, 255))
        sub = f.Layers[li(f, "Sub")]
        sub.ParentLayerId = f.Layers[li(f, "ריהוט")].Id
        resize_circle(f, "col", 20)
        remove(f, "w2")
        add_line(f, "ריהוט::Sub", "chair")
        move(f, "door", 5)
        f.Layers[li(f, "Doors")].Name = "דלתות"
        f.Layers[li(f, "Walls")].Color = (1, 1, 1, 255)
        recolour(f, "pipe")
    theirs = redit(tmp, base, theirs_edit)
    res = dm.merge3("rhino", base, ours, theirs)
    data = ok(res)
    assert res["conflicts"] == [] and res["renumbered"] == []
    assert res["applied"] == {"added": 1, "removed": 1, "changed": 2, "moved": 1}
    assert res["layers"] == {"added": ["ריהוט", "ריהוט::Sub"], "removed": [],
                             "changed": ["Walls", "דלתות"]}
    got = by_name(data)
    t = by_name(theirs)
    assert "w2" not in got
    assert got["chair"].id == t["chair"].id and got["chair"].layer == "ריהוט::Sub"
    assert got["w1"].shape == by_name(ours)["w1"].shape
    assert got["col"].shape == t["col"].shape and got["door"].shape == t["door"].shape
    assert got["ours new"].layer == "דלתות"
    layers = layers_by_name(data)
    assert layers["Walls"].color == "#010101" and "Ours only" in layers
    assert layers["ריהוט::Sub"].id == layers_by_name(theirs)["ריהוט::Sub"].id
    f = r.File3dm.FromByteArray(data)
    assert obj(f, "pipe").Attributes.ObjectColor[:3] == (1, 2, 3)
    assert archive(tmp, data) == 70


def test_rhino_same_change_on_both_sides(tmp):
    base = rbase(tmp)
    edit = lambda f: (move(f, "w1", 7), remove(f, "w2"))  # noqa: E731
    ours, theirs = redit(tmp, base, edit), redit(tmp, base, edit)
    res = dm.merge3("rhino", base, ours, theirs)
    assert ok(res) == ours                         # nothing new: ours untouched
    assert res["applied"] == {"added": 0, "removed": 0, "changed": 0, "moved": 0}


def test_rhino_conflicts_and_choices(tmp):
    base = rbase(tmp)

    def ours_edit(f):
        resize_circle(f, "col", 12)
        move(f, "door", 3)
        f.Layers[li(f, "Walls")].Name = "Walls A"
    ours = redit(tmp, base, ours_edit)

    def theirs_edit(f):
        resize_circle(f, "col", 14)
        remove(f, "door")
        f.Layers[li(f, "Walls")].Name = "Walls B"
    theirs = redit(tmp, base, theirs_edit)
    res = dm.merge3("rhino", base, ours, theirs)
    assert res["status"] == "conflicts" and res["data"] is None
    cs = {c["name"]: c for c in res["conflicts"]}
    assert [c["id"] for c in res["conflicts"]] == sorted(c["id"] for c in res["conflicts"])
    door = cs["door"]
    assert door["description"] == "Polysurface on Doors: moved in this option, removed in the " \
                                  "other."
    assert (door["ours"], door["theirs"], door["chosen"]) == ("moved", "removed", None)
    assert cs["col"]["ours"] == cs["col"]["theirs"] == "changed"
    assert cs["col"]["layer"] == "קירות"
    wall = cs["Walls A"]
    assert wall["what"] == "layer" and wall["type"] == "layer" and wall["id"].startswith("layer:")
    assert wall["description"] == "Layer Walls A: changed in this option, changed in the other."
    # partly decided, and a wrong word, is still "conflicts"
    res2 = dm.merge3("rhino", base, ours, theirs, {cs["col"]["id"]: "theirs",
                                                   door["id"]: "maybe"})
    assert res2["status"] == "conflicts"
    choices = {cs["col"]["id"]: "theirs", door["id"]: "theirs", wall["id"]: "theirs"}
    res3 = dm.merge3("rhino", base, ours, theirs, choices)
    data = ok(res3)
    assert all(c["chosen"] == "theirs" for c in res3["conflicts"])
    got = by_name(data)
    assert "door" not in got and got["col"].shape == by_name(theirs)["col"].shape
    assert "Walls B" in layers_by_name(data)
    assert res3["applied"] == {"added": 0, "removed": 1, "changed": 1, "moved": 0}
    assert res3["layers"]["changed"] == ["Walls B"]
    choices = {k: "ours" for k in choices}
    got = by_name(ok(dm.merge3("rhino", base, ours, theirs, choices)))
    assert got["door"].shape == by_name(ours)["door"].shape


def test_rhino_removed_vs_changed_conflict(tmp):
    base = rbase(tmp)
    ours = redit(tmp, base, lambda f: (f.Layers.__getitem__(li(f, "Doors")).__setattr__(
        "Name", "Doors 2"), remove(f, "door")))
    theirs = redit(tmp, base, lambda f: recolour(f, "door"))
    res = dm.merge3("rhino", base, ours, theirs)
    (c,) = res["conflicts"]
    assert (c["ours"], c["theirs"], c["layer"]) == ("removed", "changed", "Doors 2")
    data = ok(dm.merge3("rhino", base, ours, theirs, {c["id"]: "theirs"}))
    assert by_name(data)["door"].layer == "Doors 2"


def test_rhino_layer_removed_by_theirs(tmp):
    base = rbase(tmp)
    ours = redit(tmp, base, lambda f: add_line(f, "Doors", "ours on doors"))

    def theirs_edit(f):
        remove(f, "door")
        doors, empty = f.Layers[li(f, "Doors")].Id, f.Layers[li(f, "Empty")].Id
        f.Layers.Delete(doors)
        f.Layers.Delete(empty)
    theirs = redit(tmp, base, theirs_edit)
    res = dm.merge3("rhino", base, ours, theirs)
    data = ok(res)
    layers = layers_by_name(data)
    assert "Doors" in layers and "Empty" not in layers
    assert res["layers"]["removed"] == ["Empty"]
    assert res["conflicts"] == []
    assert by_name(data)["ours on doors"].layer == "Doors"


def test_rhino_layer_ours_removed_is_restored_for_theirs_object(tmp):
    base = rbase(tmp)
    ours = redit(tmp, base, lambda f: f.Layers.Delete(f.Layers[li(f, "Empty")].Id))
    theirs = redit(tmp, base, lambda f: add_line(f, "Empty", "late"))
    data = ok(dm.merge3("rhino", base, ours, theirs))
    assert by_name(data)["late"].layer == "Empty"


def test_rhino_both_added_same_layer_name(tmp):
    base = rbase(tmp)

    def ours_edit(f):
        f.Layers.AddLayer("Furniture", (1, 1, 1, 255))
        add_line(f, "Furniture", "o")
    ours = redit(tmp, base, ours_edit)

    def theirs_edit(f, colour=(1, 1, 1, 255)):
        f.Layers.AddLayer("Furniture", colour)
        add_line(f, "Furniture", "t", 300)
    theirs = redit(tmp, base, theirs_edit)
    data = ok(dm.merge3("rhino", base, ours, theirs))
    got = by_name(data)
    assert got["o"].layer == got["t"].layer == "Furniture"
    theirs2 = redit(tmp, base, lambda f: theirs_edit(f, (2, 2, 2, 255)))
    res = dm.merge3("rhino", base, ours, theirs2)
    assert res["status"] == "conflicts"
    (c,) = res["conflicts"]
    assert (c["ours"], c["theirs"], c["what"]) == ("added", "added", "layer")


def test_rhino8_stays_rhino8_and_rhino7_stays_7(tmp):
    for version, want in ((7, 70), (8, 80)):
        base = rbase(tmp, version)
        ours = redit(tmp, base, lambda f: move(f, "w1"), version)
        theirs = redit(tmp, base, lambda f: move(f, "door"), 8)
        assert archive(tmp, ok(dm.merge3("rhino", base, ours, theirs))) == want


def test_rhino_extrusion_heavy_model_end_to_end(tmp):
    """Like a real student model: hundreds of extrusions on a few layers."""
    f = r.File3dm()
    f.Settings.ModelUnitSystem = r.UnitSystem.Millimeters
    for n in ("קירות חוץ", "קירות פנים", "עמודים", "רצפה"):
        f.Layers.AddLayer(n, (100, 100, 100, 255))
    for i in range(240):
        layer = ("קירות חוץ", "קירות פנים", "עמודים", "רצפה")[i % 4]
        prof = r.Polyline([r.Point3d(i * 10, 0, 0), r.Point3d(i * 10 + 5, 0, 0),
                           r.Point3d(i * 10 + 5, 3, 0), r.Point3d(i * 10, 3, 0),
                           r.Point3d(i * 10, 0, 0)]).ToNurbsCurve()
        f.Objects.AddExtrusion(r.Extrusion.Create(prof, 300, True), at(f, layer, f"e{i}"))
    base = write(f, tmp())

    def ours_edit(g):
        for i in range(0, 40, 2):
            move(g, f"e{i}", 50)
    ours = redit(tmp, base, ours_edit)

    def theirs_edit(g):
        g.Layers.AddLayer("ריהוט", (3, 3, 3, 255))
        for i in range(30):
            prof = r.Circle(r.Point3d(i * 10, 500, 0), 2).ToNurbsCurve()
            g.Objects.AddExtrusion(r.Extrusion.Create(prof, 80, True), at(g, "ריהוט", f"n{i}"))
        for i in range(100, 110):
            remove(g, f"e{i}")
        g.Layers[li(g, "עמודים")].Color = (0, 0, 0, 255)
    theirs = redit(tmp, base, theirs_edit)
    res = dm.merge3("rhino", base, ours, theirs)
    data = ok(res)
    assert res["applied"] == {"added": 30, "removed": 10, "changed": 0, "moved": 0}
    assert res["layers"] == {"added": ["ריהוט"], "removed": [], "changed": ["עמודים"]}
    got = by_name(data)
    assert len(got) == 240 + 30 - 10
    assert got["e0"].shape == by_name(ours)["e0"].shape
    assert {o.type for o in got.values()} == {"extrusion"}


# ------------------------------------------------------------------ Rhino: whole file

def test_not_three_and_kind():
    assert dm.merge3("dwg", b"a", b"b", b"c")["note"] == dm.NOTE_NOT_THREE
    for args in ((None, b"x", b"x"), (b"x", None, b"x"), (b"x", b"x", None)):
        res = dm.merge3("rhino", *args)
        assert res["status"] == "file_only" and res["note"] == dm.NOTE_NOT_THREE
        assert res["data"] is None and res["conflicts"] == []


def test_unreadable_and_missing_library(tmp, monkeypatch):
    base = rbase(tmp)
    assert dm.merge3("rhino", base, b"garbage", base)["note"] == dc.NOTE_UNREADABLE
    assert dm.merge3("dxf", b"nope", b"nope", b"nope")["note"] == dc.NOTE_UNREADABLE
    real = builtins.__import__

    def no_rhino(name, *a, **k):
        if name.startswith("rhino3dm") or name.startswith("ezdxf"):
            raise ImportError(name)
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", no_rhino)
    assert dm.merge3("rhino", base, base, base)["note"] == dc.NOTE_NO_LIBRARY
    assert dm.merge3("dxf", b"0", b"0", b"0")["note"] == dc.NOTE_NO_LIBRARY


def test_side_reader_failure_is_unreadable(tmp, monkeypatch):
    base = rbase(tmp)
    monkeypatch.setattr(dm, "_rhino_side", lambda *a: 1 / 0)
    assert dm.merge3("rhino", base, base, base)["note"] == dc.NOTE_UNREADABLE


def test_units_differ(tmp):
    base = rbase(tmp)
    mm = redit(tmp, base, lambda f: setattr(f.Settings, "ModelUnitSystem",
                                            r.UnitSystem.Millimeters))
    assert dm.merge3("rhino", base, base, mm)["note"] == dm.NOTE_UNITS


@pytest.mark.parametrize("change", ["material", "view", "tolerance", "group"])
def test_rhino_unsupported(tmp, change):
    base = rbase(tmp)

    def edit(f):
        if change == "material":
            m = r.Material()
            m.Name = "Concrete"
            f.Materials.Add(m)
        elif change == "view":
            v = r.ViewInfo()
            v.Name = "Front door"
            f.NamedViews.Add(v)
        elif change == "tolerance":
            f.Settings.ModelAbsoluteTolerance = 0.5
        else:
            g = r.Group()
            g.Name = "g"
            f.Groups.Add(g)
        move(f, "w1")
    odd = redit(tmp, base, edit)
    plain = redit(tmp, base, lambda f: move(f, "door"))
    assert dm.merge3("rhino", base, plain, odd)["note"] == dm.NOTE_UNSUPPORTED
    assert dm.merge3("rhino", base, odd, plain)["note"] == dm.NOTE_UNSUPPORTED


def test_rhino_unsupported_type_by_object_type(tmp, monkeypatch):
    """A text object (rhino3dm can't create one) is caught by its drawing_compare type."""
    base = rbase(tmp)
    theirs = redit(tmp, base, lambda f: add_line(f, "Walls", "note"))
    real = dc.load

    def as_text(kind, data):
        d = real(kind, data)
        for o in d.objects.values():
            if o.name == "note":
                o.type = "text"
        return d
    monkeypatch.setattr(dc, "load", as_text)
    assert dm.merge3("rhino", base, base, theirs)["note"] == dm.NOTE_UNSUPPORTED


BLOCK_SCRIPT = textwrap.dedent("""
    import sys
    import rhino3dm as r
    f = r.File3dm.Read(sys.argv[1])
    ln = r.LineCurve(r.Point3d(0, 0, 0), r.Point3d(1, 1, 0))
    at = r.ObjectAttributes()
    idx = f.InstanceDefinitions.Add("Door", "d", "u", "t", r.Point3d(0, 0, 0), (ln,), (at,))
    d = f.InstanceDefinitions.FindIndex(idx)
    f.Objects.AddInstanceObject(r.InstanceReference(d.Id, r.Transform.Translation(5, 5, 0)))
    assert f.Write(sys.argv[2], 7)
""")


def test_rhino_block_definition_change_is_unsupported(tmp):
    base = rbase(tmp)
    src, out = tmp(), tmp()
    src.write_bytes(base)
    for _ in range(5):   # rhino3dm's block-definition writer is flaky in a busy process
        if subprocess.run([sys.executable, "-c", BLOCK_SCRIPT, str(src), str(out)],
                          capture_output=True).returncode == 0:
            break
    theirs = out.read_bytes()
    assert dm.merge3("rhino", base, base, theirs)["note"] == dm.NOTE_UNSUPPORTED


def test_rhino_verify_failed_when_writer_drops_an_object(tmp, monkeypatch):
    base = rbase(tmp)
    ours = redit(tmp, base, lambda f: move(f, "w1"))
    theirs = redit(tmp, base, lambda f: move(f, "door"))
    real = dm._rhino_write

    def lossy(*a):
        data, ids, layers, ren = real(*a)
        f = r.File3dm.FromByteArray(data)
        remove(f, "col")
        return write(f, tmp()), ids, layers, ren
    monkeypatch.setattr(dm, "_rhino_write", lossy)
    res = dm.merge3("rhino", base, ours, theirs)
    assert res["status"] == "file_only" and res["note"] == dm.NOTE_VERIFY_FAILED
    assert res["data"] is None


def test_rhino_verify_failed_write_error_and_name_clash(tmp, monkeypatch):
    base = rbase(tmp)
    ours = redit(tmp, base, lambda f: f.Layers.AddLayer("X", (1, 1, 1, 255)))
    theirs = redit(tmp, base, lambda f: f.Layers[li(f, "Empty")].__setattr__("Name", "X"))
    assert dm.merge3("rhino", base, ours, theirs)["note"] == dm.NOTE_VERIFY_FAILED
    theirs = redit(tmp, base, lambda f: move(f, "door"))
    monkeypatch.setattr(r.File3dm, "Write", lambda *a: False)
    assert dm.merge3("rhino", base, base, theirs)["note"] == dm.NOTE_VERIFY_FAILED


def test_rhino_verify_checks_drawing_compare(tmp, monkeypatch):
    base = rbase(tmp)
    theirs = redit(tmp, base, lambda f: move(f, "door"))
    real = dc.load
    seen = []

    def lying(kind, data):
        d = real(kind, data)
        seen.append(1)
        if len(seen) > 3:           # the merged result read back
            for la in d.layers.values():
                la.name = la.name + "?"
        return d
    monkeypatch.setattr(dc, "load", lying)
    assert dm.merge3("rhino", base, base, theirs)["note"] == dm.NOTE_VERIFY_FAILED
    seen.clear()

    def wrong_shape(kind, data):
        d = real(kind, data)
        seen.append(1)
        if len(seen) > 3:
            for o in d.objects.values():
                o.shape = "x"
        return d
    monkeypatch.setattr(dc, "load", wrong_shape)
    assert dm.merge3("rhino", base, base, theirs)["note"] == dm.NOTE_VERIFY_FAILED
    seen.clear()

    def extra_layer(kind, data):
        d = real(kind, data)
        seen.append(1)
        if len(seen) > 3:
            d.layers["new"] = dc.Layer("new", "new", "#000000", True, False)
        return d
    monkeypatch.setattr(dc, "load", extra_layer)
    assert dm.merge3("rhino", base, base, theirs)["note"] == dm.NOTE_VERIFY_FAILED


def test_rhino_table_fallback():
    class Odd:
        Name = "n"

        @property
        def Broken(self):
            raise RuntimeError

        def method(self):
            return 1
    assert len(dm._rhino_table([Odd()])) == 1


# ------------------------------------------------------------------ DXF builders

def dxf_base(tmp, version="R2010", fmt="asc") -> bytes:
    doc = ezdxf.new(version)
    doc.header["$INSUNITS"] = 4
    doc.layers.add("A-WALL", color=1)
    doc.layers.add("A-DOOR", color=3)
    doc.layers.add("טקסט", color=5)
    doc.layers.add("EMPTY", color=7)
    msp = doc.modelspace()
    msp.add_line((0, 0), (10, 0), dxfattribs={"layer": "A-WALL"})
    msp.add_lwpolyline([(0, 0), (1, 0), (1, 2)], dxfattribs={"layer": "A-DOOR"})
    msp.add_circle((5, 5), 1, dxfattribs={"layer": "טקסט"})
    msp.add_polyline3d([(0, 0, 0), (1, 1, 1), (2, 0, 3)], dxfattribs={"layer": "A-WALL"})
    return dsave(doc, tmp(".dxf"), fmt)


def dsave(doc, p: Path, fmt="asc") -> bytes:
    doc.saveas(str(p), fmt=fmt)
    return p.read_bytes()


def dopen(data: bytes):
    return dm._dxf_open(data)


def dh(doc) -> dict:
    out = {}
    for e in doc.modelspace():
        out.setdefault({"LINE": "wall", "LWPOLYLINE": "door", "CIRCLE": "col",
                        "POLYLINE": "poly"}.get(e.dxftype(), e.dxftype()), e.dxf.handle)
    return out


def dedit(tmp, data: bytes, fn) -> bytes:
    doc = dopen(data)
    fn(doc, dh(doc))
    fmt = "bin" if data.startswith(b"AutoCAD Binary DXF") else "asc"
    return dsave(doc, tmp(".dxf"), fmt)


# ------------------------------------------------------------------ DXF: merging

def test_dxf_non_overlapping_changes(tmp):
    base = dxf_base(tmp)
    h = dh(dopen(base))

    def ours_edit(d, h):
        d.entitydb[h["wall"]].translate(0, 3, 0)
        d.layers.get("A-DOOR").color = 4
    ours = dedit(tmp, base, ours_edit)

    def theirs_edit(d, h):
        d.entitydb[h["door"]].translate(0, 4, 0)
        d.entitydb[h["col"]].dxf.color = 2
        d.modelspace().delete_entity(d.entitydb[h["poly"]])
        d.layers.get("A-WALL").rename("קיר")
        d.layers.add("NEW", color=6)
        p = d.modelspace().add_polyline3d([(5, 5, 0), (6, 6, 0)], dxfattribs={"layer": "NEW"})
        p.set_xdata("MYAPP", [(1000, "hi")])
        d.appids.add("MYAPP")
    theirs = dedit(tmp, base, theirs_edit)
    res = dm.merge3("dxf", base, ours, theirs)
    data = ok(res)
    assert res["applied"] == {"added": 1, "removed": 1, "changed": 1, "moved": 1}
    assert res["layers"] == {"added": ["NEW"], "removed": [], "changed": ["קיר"]}
    d = dc.load("dxf", data)
    assert d.objects[h["wall"]].bbox[1] == pytest.approx(3)
    assert d.objects[h["wall"]].layer == "קיר"
    assert d.objects[h["door"]].bbox[1] == pytest.approx(4)
    assert h["poly"] not in d.objects
    new = [o for o in d.objects.values() if o.layer == "NEW"]
    assert len(new) == 1 and new[0].type == "polyline"
    doc = ezdxf.readfile(str(_put(tmp, data)))
    assert doc.layers.get("A-DOOR").color == 4
    assert doc.entitydb[h["col"]].dxf.color == 2
    assert doc.entitydb[new[0].id].get_xdata("MYAPP")
    assert not doc.audit().has_errors


def _put(tmp, data: bytes) -> Path:
    p = tmp(".dxf")
    p.write_bytes(data)
    return p


def test_dxf_conflicts(tmp):
    base = dxf_base(tmp)
    ours = dedit(tmp, base, lambda d, h: (d.entitydb[h["wall"]].translate(0, 1, 0),
                                          d.layers.get("EMPTY").rename("E1")))

    def theirs_edit(d, h):
        d.modelspace().delete_entity(d.entitydb[h["wall"]])
        d.layers.get("EMPTY").rename("E2")
    theirs = dedit(tmp, base, theirs_edit)
    res = dm.merge3("dxf", base, ours, theirs)
    assert res["status"] == "conflicts"
    cs = {c["what"]: c for c in res["conflicts"]}
    assert cs["object"]["description"] == "Line on A-WALL: moved in this option, removed in " \
                                          "the other."
    assert cs["layer"]["name"] == "E1"
    data = ok(dm.merge3("dxf", base, ours, theirs, {c["id"]: "theirs" for c in cs.values()}))
    d = dc.load("dxf", data)
    assert "E2" in {la.name for la in d.layers.values()}
    assert not [o for o in d.objects.values() if o.type == "line"]


def test_dxf_case_only_rename_and_layer_settings(tmp):
    base = dxf_base(tmp)

    def theirs_edit(d, h):
        la = d.layers.get("A-DOOR")
        old = la.dxf.name
        la.dxf.name = "a-door"
        d.layers.replace(old, la)
        la.dxf.linetype = "CONTINUOUS"
        la.dxf.discard("lineweight")
    theirs = dedit(tmp, base, theirs_edit)
    ours = dedit(tmp, base, lambda d, h: d.layers.get("A-DOOR").dxf.set("lineweight", 50))
    res = dm.merge3("dxf", base, ours, theirs)
    assert res["status"] == "conflicts"
    data = ok(dm.merge3("dxf", base, base, theirs))
    assert "a-door" in {la.name for la in dc.load("dxf", data).layers.values()}


def test_dxf_handle_collisions_renumbered(tmp):
    base = dxf_base(tmp)
    od = dopen(base)
    c = od.modelspace().add_circle((90, 90), 3, dxfattribs={"layer": "A-DOOR"})
    od.layers.add("OURS")
    ours = dsave(od, tmp(".dxf"))
    td = dopen(base)
    ln = td.modelspace().add_line((70, 70), (80, 80), dxfattribs={"layer": "A-WALL"})
    td.layers.add("THEIRS", color=2)
    ln2 = td.modelspace().add_line((75, 75), (85, 85), dxfattribs={"layer": "THEIRS"})
    theirs = dsave(td, tmp(".dxf"))
    assert ln.dxf.handle == c.dxf.handle
    res = dm.merge3("dxf", base, ours, theirs)
    data = ok(res)
    assert res["conflicts"] == []
    assert ln.dxf.handle in res["renumbered"]
    d = dc.load("dxf", data)
    assert d.objects[c.dxf.handle].type == "circle"
    mine = [o for o in d.objects.values() if o.bbox and o.bbox[0] == pytest.approx(70)]
    assert len(mine) == 1 and mine[0].id != ln.dxf.handle and mine[0].layer == "A-WALL"
    other = [o for o in d.objects.values() if o.bbox and o.bbox[0] == pytest.approx(75)]
    assert other[0].layer == "THEIRS"
    assert {"OURS", "THEIRS"} <= {la.name for la in d.layers.values()}
    assert res["applied"]["added"] == 2
    _ = ln2
    # the same object added on both sides under the same handle: one object, not two
    same = dm.merge3("dxf", base, theirs, theirs)
    assert ok(same) == theirs


def test_dxf_binary_stays_binary_and_version_kept(tmp):
    base = dxf_base(tmp, "R2000", "bin")
    ours = dedit(tmp, base, lambda d, h: d.entitydb[h["wall"]].translate(0, 3, 0))
    theirs = dedit(tmp, base, lambda d, h: d.entitydb[h["door"]].translate(0, 3, 0))
    data = ok(dm.merge3("dxf", base, ours, theirs))
    assert data.startswith(b"AutoCAD Binary DXF")
    assert ezdxf.readfile(str(_put(tmp, data))).dxfversion == "AC1015"


def test_dxf_layer_removed_by_theirs(tmp):
    base = dxf_base(tmp)
    theirs = dedit(tmp, base, lambda d, h: (d.layers.remove("EMPTY"),
                                            d.modelspace().delete_entity(d.entitydb[h["col"]]),
                                            d.layers.remove("טקסט")))
    ours = dedit(tmp, base, lambda d, h: d.modelspace().add_line(
        (1, 1), (2, 2), dxfattribs={"layer": "טקסט"}))
    res = dm.merge3("dxf", base, ours, theirs)
    data = ok(res)
    names = {la.name for la in dc.load("dxf", data).layers.values()}
    assert "EMPTY" not in names and "טקסט" in names
    assert res["layers"]["removed"] == ["EMPTY"]


def test_dxf_layer_settings_dropped_and_new_layer_with_dictionary(tmp):
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    doc.layers.add("A", true_color=ezdxf.rgb2int((1, 2, 3)))
    doc.modelspace().add_line((0, 0), (1, 1), dxfattribs={"layer": "A"})
    base = dsave(doc, tmp(".dxf"))

    def theirs_edit(d, h):
        d.layers.get("A").dxf.discard("true_color")
        d.layers.add("B").new_extension_dict()
    theirs = dedit(tmp, base, theirs_edit)
    data = ok(dm.merge3("dxf", base, base, theirs))
    out = ezdxf.readfile(str(_put(tmp, data)))
    assert not out.layers.get("A").dxf.hasattr("true_color")
    assert out.layers.has_entry("B")


def test_dxf_fingerprint_skips_app_data():
    doc = ezdxf.new("R2010")
    e = doc.modelspace().add_line((0, 0), (1, 1))
    before = dm._dxf_fingerprint(doc, e)
    e.set_reactors([doc.modelspace().block_record.dxf.handle])
    assert dm._dxf_fingerprint(doc, e) == before


def test_dxf_object_on_undefined_layer(tmp):
    base = dxf_base(tmp)
    theirs = dedit(tmp, base, lambda d, h: d.modelspace().add_line(
        (1, 1), (2, 2), dxfattribs={"layer": "NOT-IN-TABLE"}))
    d = dc.load("dxf", ok(dm.merge3("dxf", base, base, theirs)))
    assert "NOT-IN-TABLE" in {o.layer for o in d.objects.values()}


# ------------------------------------------------------------------ DXF: whole file

@pytest.mark.parametrize("change", ["block", "paper", "linetype", "text", "xdict", "pointer",
                                    "insunits"])
def test_dxf_unsupported(tmp, change):
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    blk = doc.blocks.new("Door")
    blk.add_line((0, 0), (1, 1))
    doc.modelspace().add_line((0, 0), (10, 0))
    doc.modelspace().add_circle((0, 0), 1)
    base = dsave(doc, tmp(".dxf"))

    def edit(d, h):
        msp = d.modelspace()
        if change == "block":
            d.blocks.get("Door").add_circle((0, 0), 1)
        elif change == "paper":
            d.paperspace().add_line((0, 0), (5, 5))
        elif change == "linetype":
            d.linetypes.add("MYDASH", pattern=[0.5, 0.25, -0.25])
        elif change == "text":
            msp.add_text("שלום")
        elif change == "xdict":
            msp.add_line((3, 3), (4, 4)).new_extension_dict()
        elif change == "pointer":
            ln = msp.add_line((3, 3), (4, 4))
            ln.dxf.material_handle = "FFFF"
        else:
            d.header["$INSUNITS"] = 3       # both read as plain "units" in the compare
        d.entitydb[h["col"]].translate(1, 0, 0)
    odd = dedit(tmp, base, edit)
    if change == "insunits":
        base = dedit(tmp, base, lambda d, h: d.header.__setitem__("$INSUNITS", 0))
        odd = dedit(tmp, base, lambda d, h: d.header.__setitem__("$INSUNITS", 3))
    assert dm.merge3("dxf", base, base, odd)["note"] == dm.NOTE_UNSUPPORTED


def test_dxf_insert_rules(tmp, monkeypatch):
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    doc.blocks.new("Door").add_line((0, 0), (1, 1))
    doc.modelspace().add_blockref("Door", (1, 1))
    base = dsave(doc, tmp(".dxf"))
    theirs = dedit(tmp, base, lambda d, h: d.modelspace().add_blockref("Door", (5, 5)))
    res = dm.merge3("dxf", base, base, theirs)
    assert ok(res) and res["applied"]["added"] == 1
    # the block missing in ours (as if ours' blocks differ) -> unsupported
    monkeypatch.setattr(dm, "_dxf_side", _drop_blocks(dm._dxf_side))
    assert dm.merge3("dxf", base, base, theirs)["note"] == dm.NOTE_UNSUPPORTED


def _drop_blocks(real):
    calls = []

    def side(data, drawing):
        s = real(data, drawing)
        calls.append(1)
        if len(calls) == 2:          # ours
            s.blocks = {}
        return s
    return side


def test_dxf_uncopyable_entity(tmp, monkeypatch):
    base = dxf_base(tmp)
    theirs = dedit(tmp, base, lambda d, h: d.modelspace().add_line((7, 7), (8, 8)))
    from ezdxf.entities import Line
    monkeypatch.setattr(Line, "copy", lambda self, *a, **k: 1 / 0)
    assert dm.merge3("dxf", base, base, theirs)["note"] == dm.NOTE_UNSUPPORTED


def test_dxf_units_and_verify(tmp, monkeypatch):
    base = dxf_base(tmp)
    m = dedit(tmp, base, lambda d, h: d.header.__setitem__("$INSUNITS", 6))
    assert dm.merge3("dxf", base, base, m)["note"] == dm.NOTE_UNITS
    theirs = dedit(tmp, base, lambda d, h: d.entitydb[h["door"]].translate(0, 4, 0))
    real = dm._dxf_write

    def lossy(*a):
        data, ids, layers, ren = real(*a)
        doc = dopen(data)
        doc.modelspace().delete_entity(doc.entitydb[dh(doc)["col"]])
        return dsave(doc, tmp(".dxf")), ids, layers, ren
    monkeypatch.setattr(dm, "_dxf_write", lossy)
    assert dm.merge3("dxf", base, base, theirs)["note"] == dm.NOTE_VERIFY_FAILED


def test_notes_and_error_class():
    assert dm.CompareError is dc.CompareError
    for n in (dm.NOTE_NOT_THREE, dm.NOTE_UNITS, dm.NOTE_UNSUPPORTED, dm.NOTE_VERIFY_FAILED):
        assert n.endswith(".")
