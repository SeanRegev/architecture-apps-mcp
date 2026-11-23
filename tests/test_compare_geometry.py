"""Fix round: DXF shapes are canonical geometry (an AutoCAD re-save is not a change), the merge
uses the same state, the "rewritten" flag, and DWG compared through hidden DXF copies."""
from __future__ import annotations

import json
import math
import unicodedata
from pathlib import Path

import ezdxf
import pytest
from ezdxf.math import Vec3

from arch_apps_mcp import drawing_compare as dc
from arch_apps_mcp import drawing_merge as dm
from arch_apps_mcp import dwg_copies
from arch_apps_mcp import project as pj
from arch_apps_mcp.drawing_compare import CompareError

EPS = 1e-10


# ------------------------------------------------------------------ builders

def save(doc, tmp: Path, name: str, fmt: str = "asc") -> bytes:
    p = tmp / name
    doc.saveas(str(p), fmt=fmt)
    return p.read_bytes()


def reload(data: bytes, tmp: Path):
    p = tmp / "reload.dxf"
    p.write_bytes(data)
    return ezdxf.readfile(str(p)) if not data.startswith(b"AutoCAD Binary") else \
        ezdxf.readfile(str(p))


def drawing():
    """A drawing with every kind of entity that has a geometry rule (+ one without)."""
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 4
    doc.layers.add("קירות", color=1)
    doc.layers.add("A-TEXT", color=2)
    blk = doc.blocks.new("DOOR")
    blk.add_line((0, 0), (90, 0))
    blk.add_attdef("NUM", (0, 10), dxfattribs={"height": 5})
    msp = doc.modelspace()
    h = {}
    h["line"] = msp.add_line((0, 0), (100, 0), dxfattribs={"layer": "קירות"})
    h["lw"] = msp.add_lwpolyline([(0, 0, 0, 0, 0.5), (100, 0), (100, 50, 2, 3, 0)],
                                 close=True, dxfattribs={"layer": "קירות"})
    h["p2d"] = msp.add_polyline2d([(0, 0), (10, 0), (10, 10)], dxfattribs={"elevation": (0, 0, 5)})
    h["p3d"] = msp.add_polyline3d([(0, 0, 0), (10, 0, 3), (10, 10, 6)])
    pf = msp.add_polyface()
    pf.append_face([(0, 0, 0), (1, 0, 0), (1, 1, 0)])
    h["mesh"] = pf
    h["circle"] = msp.add_circle((50, 50), 10)
    h["arc"] = msp.add_arc((50, 50), 20, 0, 90)
    h["ellipse"] = msp.add_ellipse((0, 0), (10, 0, 0), 0.5)
    h["half"] = msp.add_ellipse((0, 0), (10, 0, 0), 0.5, 0, math.pi)
    h["spline"] = msp.add_spline([(0, 0), (10, 10), (20, 0), (30, 5)])
    h["rspline"] = msp.add_rational_spline([(0, 0), (10, 10), (20, 0), (30, 5)], [1, 2, 2, 1])
    h["text"] = msp.add_text("שלום עולם", dxfattribs={"insert": (5, 5), "height": 2.5,
                                                      "layer": "A-TEXT"})
    c = msp.add_text("center", dxfattribs={"height": 2})
    c.set_placement((20, 20), align=ezdxf.enums.TextEntityAlignment.MIDDLE_CENTER)
    h["ctext"] = c
    f = msp.add_text("fit", dxfattribs={"height": 2})
    f.set_placement((0, 30), (10, 30), align=ezdxf.enums.TextEntityAlignment.FIT)
    h["fit"] = f
    h["mtext"] = msp.add_mtext("קיר חיצוני", dxfattribs={"insert": (0, 60), "char_height": 3,
                                                          "rotation": 30, "width": 40})
    ins = msp.add_blockref("DOOR", (200, 0))
    ins.add_auto_attribs({"NUM": "דלת 1"})
    h["insert"] = ins
    hatch = msp.add_hatch(color=3)
    hatch.paths.add_polyline_path([(0, 0), (10, 0), (10, 10)], is_closed=True)
    h["hatch"] = hatch
    eh = msp.add_hatch()
    eh.set_pattern_fill("ANSI31", scale=2)
    ep = eh.paths.add_edge_path()
    ep.add_line((0, 0), (10, 0))
    ep.add_arc((10, 5), 5, -90, 90)
    ep.add_ellipse((5, 10), (5, 0), 0.5, 0, 180)
    ep.add_spline(control_points=[(0, 10), (0, 5), (0, 0)], degree=2)
    h["ehatch"] = eh
    dim = msp.add_linear_dim(base=(0, -10), p1=(0, 0), p2=(100, 0))
    dim.render()
    h["dim"] = dim.dimension
    h["leader"] = msp.add_leader([(0, 0), (10, 10), (20, 10)])
    ml = msp.add_multileader_mtext("Standard")
    ml.set_content("הערה")
    ml.add_leader_line(ezdxf.render.mleader.ConnectionSide.left, [ezdxf.math.Vec2(-20, -20)])
    ml.build(insert=ezdxf.math.Vec2(50, 50))
    h["mleader"] = ml.multileader
    h["solid"] = msp.add_solid([(0, 0), (1, 0), (0, 1)])
    h["face"] = msp.add_3dface([(0, 0, 0), (1, 0, 0), (1, 1, 1), (0, 1, 1)])
    h["point"] = msp.add_point((3, 3))
    h["ray"] = msp.add_ray((0, 0), (1, 1))
    h["xline"] = msp.add_xline((0, 0), (1, 0))
    m = msp.add_mesh()
    with m.edit_data() as md:
        md.vertices = [(0, 0, 0), (1, 0, 0), (1, 1, 0)]
        md.faces = [(0, 1, 2)]
    h["omesh"] = m
    return doc, {k: (e.dxf.handle if hasattr(e, "dxf") else e) for k, e in h.items()}


def autocad_rewrite(doc) -> None:
    """What AutoCAD does when it saves: explicit default codes, other precision, MTEXT
    formatting codes, a direction vector instead of a rotation, the insert of aligned text
    worked out again."""
    for e in doc.modelspace():
        t = e.dxftype()
        for attr in ("extrusion", "thickness"):
            if e.dxf.is_supported(attr):
                e.dxf.set(attr, (0.0, 0.0, 1.0 + EPS) if attr == "extrusion" else EPS / 10)
        for attr in ("start", "end", "center", "location", "vtx0", "vtx1"):
            if e.dxf.hasattr(attr):
                e.dxf.set(attr, Vec3(e.dxf.get(attr)) + Vec3(EPS, -EPS, 0))
        if e.dxf.hasattr("radius"):
            e.dxf.radius += EPS
        if t == "LWPOLYLINE":
            e.dxf.elevation = 0.0
            e.dxf.const_width = 0.0
            e.set_points([(x + EPS, y, s, w, b) for x, y, s, w, b in e.get_points("xyseb")],
                         format="xyseb")
        if t == "TEXT":
            if e.dxf.get("halign", 0) == 0:
                e.dxf.halign = 0
                e.dxf.valign = 0
            elif e.dxf.halign not in (3, 5):
                e.dxf.insert = Vec3(e.dxf.insert) + Vec3(0.37, 0.11, 0)   # from the font
            e.dxf.width = 1.0
            e.dxf.oblique = 360.0
            e.dxf.style = "STANDARD"
        if t == "MTEXT":
            rot = e.get_rotation()
            e.dxf.discard("rotation")
            e.dxf.text_direction = (math.cos(math.radians(rot)), math.sin(math.radians(rot)), 0)
            e.text = "{\\fArial|b0|i0|c177|p34;\\A1;" + e.text + "}"
        if t == "INSERT":
            e.dxf.xscale = e.dxf.get("xscale", 1.0) + EPS
            e.dxf.rotation = 360.0
        if t == "ARC":
            e.dxf.end_angle = e.dxf.end_angle + 360
        if t == "DIMENSION":
            e.dxf.dimtype = e.dxf.dimtype | 32 | 128
            e.dxf.text_midpoint = (1234, 5, 0)
        if t == "SPLINE" and not e.weights:
            e.weights = [1.0] * len(e.control_points)
    for la in doc.layers:
        la.dxf.plot = 1
        la.dxf.lineweight = -3
        la.dxf.linetype = la.dxf.get("linetype", "Continuous").upper()


def unchanged(a: bytes, b: bytes) -> dict:
    st = dc.object_status(dc.load("dxf", a), dc.load("dxf", b))
    return {k: v for k, v in st.items() if v != "unchanged"}


# ------------------------------------------------------------------ AutoCAD re-save = unchanged

@pytest.mark.parametrize("ver,fmt", [("R2018", "asc"), ("R2013", "asc"), ("R2018", "bin"),
                                     ("R2010", "bin")])
def test_autocad_rewrite_is_unchanged(tmp_path, ver, fmt):
    doc, _h = drawing()
    a = save(doc, tmp_path, "a.dxf")
    doc2 = ezdxf.readfile(str(tmp_path / "a.dxf"))
    autocad_rewrite(doc2)
    doc2.dxfversion = ezdxf.const.acad_release_to_dxf_version[ver]
    b = save(doc2, tmp_path, "b.dxf", fmt)
    assert unchanged(a, b) == {}
    d = dc.diff_drawings(dc.load("dxf", a), dc.load("dxf", b))
    assert d["summary"][0].startswith("Nothing changed in the drawing")


def test_lwpolyline_and_2d_polyline_same_vertices_same_shape(tmp_path):
    doc = ezdxf.new("R2018")
    msp = doc.modelspace()
    a = msp.add_lwpolyline([(0, 0), (10, 0)], dxfattribs={"elevation": 5})
    b = msp.add_polyline2d([(0, 0), (10, 0)], dxfattribs={"elevation": (0, 0, 5)})
    assert dc.dxf_shape(a, doc.dxfversion) == dc.dxf_shape(b, doc.dxfversion)
    c = msp.add_lwpolyline([(0, 0), (10, 0)], dxfattribs={"const_width": 2})
    d = msp.add_lwpolyline([(0, 0, 2, 2), (10, 0, 2, 2)])
    assert dc.dxf_shape(c, doc.dxfversion) == dc.dxf_shape(d, doc.dxfversion)


def test_hebrew_escapes_and_nfd_are_the_same_text():
    doc = ezdxf.new("R2018")
    msp = doc.modelspace()
    word = "שָׁלוֹם"
    a = msp.add_text(unicodedata.normalize("NFC", word))
    b = msp.add_text(unicodedata.normalize("NFD", word))
    c = msp.add_text("".join(f"\\U+{ord(ch):04X}" for ch in unicodedata.normalize("NFC", word)))
    s = {dc.dxf_shape(x, doc.dxfversion) for x in (a, b, c)}
    assert len(s) == 1
    assert dc._txt("\\U+05E9") == "ש"


def test_ellipse_params_and_angles():
    assert dc._params(0, math.tau) == dc._params(1, 1 + math.tau) == [0.0, dc._n(math.tau)]
    assert dc._params(0, 1) == dc._params(math.tau, math.tau + 1)
    assert dc._ang(360) == dc._ang(-360) == 0.0 and dc._ang(359.99999999) == 0.0
    assert dc._ang(-90) == 270.0 and dc._n(-1e-12) == 0.0
    assert dc._p((1, 2)) == (1.0, 2.0, 0.0)


# ------------------------------------------------------------------ real changes are found

def _edit(doc, h, what):
    db = doc.entitydb
    if what == "vertex":
        e = db[h["lw"]]
        pts = e.get_points("xyseb")
        pts[1] = (pts[1][0] + 1, *pts[1][1:])
        e.set_points(pts, format="xyseb")
    elif what == "text":
        db[h["text"]].dxf.text = "שלום עולם!"
    elif what == "mtext":
        db[h["mtext"]].text = "קיר פנימי"
    elif what == "attrib":
        db[h["insert"]].attribs[0].dxf.text = "דלת 2"
    elif what == "scale":
        db[h["insert"]].dxf.xscale = 2
    elif what == "hatch":
        db[h["hatch"]].paths.paths[0].vertices[1] = (11, 0, 0)
    elif what == "ehatch":
        db[h["ehatch"]].paths.paths[0].edges[1].radius = 6
    elif what == "dim":
        db[h["dim"]].dxf.defpoint3 = (100, 1, 0)
    elif what == "arc":
        db[h["arc"]].dxf.end_angle = 91
    elif what == "spline":
        e = db[h["spline"]]
        e.fit_points[1] = (10, 11, 0)
    elif what == "rspline":
        e = db[h["rspline"]]
        e.weights[1] = 3
    elif what == "p3d":
        db[h["p3d"]].vertices[1].dxf.location = (10, 0, 4)
    elif what == "p2d":
        db[h["p2d"]].dxf.elevation = (0, 0, 6)
    elif what == "mesh":
        db[h["mesh"]].vertices[0].dxf.location = (0, 0, 1)
    elif what == "leader":
        db[h["leader"]].vertices[2] = (21, 10, 0)
    elif what == "mleader":
        db[h["mleader"]].context.leaders[0].lines[0].vertices[0] = Vec3(-21, -20, 0)
    elif what == "face":
        db[h["face"]].dxf.vtx2 = (1, 1, 2)
    elif what == "solid":
        db[h["solid"]].dxf.vtx1 = (2, 0, 0)
    elif what == "ctext":
        db[h["ctext"]].dxf.align_point = (21, 20, 0)
    elif what == "fit":
        db[h["fit"]].dxf.align_point = (11, 30, 0)
    elif what == "ellipse":
        db[h["half"]].dxf.end_param = 3
    elif what == "ray":
        db[h["ray"]].dxf.unit_vector = (0, 1, 0)
    elif what == "omesh":
        with db[h["omesh"]].edit_data() as md:
            md.vertices[2] = (1, 2, 0)
    return {"vertex": "lw", "mtext": "mtext", "attrib": "insert", "scale": "insert",
            "ellipse": "half"}.get(what, what)


@pytest.mark.parametrize("what", ["vertex", "text", "mtext", "attrib", "scale", "hatch", "ehatch",
                                  "dim", "arc", "spline", "rspline", "p3d", "p2d", "mesh",
                                  "leader", "mleader", "face", "solid", "ctext", "fit", "ellipse",
                                  "ray", "omesh"])
def test_real_change_found_even_with_rewrite(tmp_path, what):
    doc, h = drawing()
    a = save(doc, tmp_path, "a.dxf")
    doc2 = ezdxf.readfile(str(tmp_path / "a.dxf"))
    key = _edit(doc2, h, what)
    autocad_rewrite(doc2)
    b = save(doc2, tmp_path, "b.dxf")
    got = unchanged(a, b)
    assert set(got) == {h[key]} and got[h[key]] in ("changed", "moved")


def test_hebrew_layer_rename_is_not_a_change(tmp_path):
    doc, h = drawing()
    a = save(doc, tmp_path, "a.dxf")
    doc.layers.get("קירות").rename("קירות חוץ")
    b = save(doc, tmp_path, "b.dxf")
    d = dc.diff_drawings(dc.load("dxf", a), dc.load("dxf", b))
    assert d["counts"]["changed"] == 0 and d["layers"]["renamed"] == [
        {"from": "קירות", "to": "קירות חוץ"}]


def test_geometry_failure_falls_back_to_tags(tmp_path, monkeypatch):
    doc = ezdxf.new("R2018")
    line = doc.modelspace().add_line((0, 0), (1, 0))
    good = dc.dxf_shape(line, doc.dxfversion)
    monkeypatch.setitem(dc._GEOM, "LINE", lambda e: 1 / 0)
    fallback = dc.dxf_shape(line, doc.dxfversion)
    assert fallback != good and fallback == dc.dxf_shape(line, doc.dxfversion)
    assert dc.dxf_geometry(doc.modelspace().add_mesh()) is None


def test_tag_values_are_rounded():
    assert dc._shape_text([(10, 100.0000000001), (100, "AcDbLine"), (11, (1.00000000001, 2)),
                           (1, "a"), (340, "1F")]) == "10\t100.0\n11\t(1.0, 2.0)\n1\ta"
    assert dc._tag_value(["x"]) == "['x']"


# ------------------------------------------------------------------ rewritten flag

def _lines(n, shift=0.0):
    doc = ezdxf.new("R2018")
    for i in range(n):
        doc.modelspace().add_line((0, i), (10 + (shift if i < 4 else 0) * i, i))
    return doc


@pytest.fixture
def project_dir(tmp_path):
    d = tmp_path / "פרויקט"
    d.mkdir()
    return d


def test_rewritten_flag_and_summary(project_dir):
    doc = _lines(6)
    doc.saveas(str(project_dir / "plan.dxf"))
    pj.init(str(project_dir), "T")
    pj.commit(str(project_dir), "one")
    doc2 = ezdxf.readfile(str(project_dir / "plan.dxf"))
    for i, e in enumerate(doc2.modelspace()):
        if i < 4:
            e.dxf.end = (20 + i, i, 0)
    doc2.saveas(str(project_dir / "plan.dxf"))
    for _ in range(2):              # second time from the cache
        r = dc.compare(str(project_dir))
        (e,) = r["drawings"]
        assert e["rewritten"] is True and e["counts"]["changed"] == 4
        assert e["summary"][0] == "4 changed (6 objects now). Most of the drawing changed."
        assert r["summary"][0] == "plan.dxf: 4 changed (6 objects now). Most of the drawing changed."
    cached = json.loads(next((project_dir / ".archgit" / "compare").glob("*.json")).read_text())
    assert cached["format"] == dc.CACHE_FORMAT == 2
    assert "Most of" not in cached["diff"]["summary"][0]


def test_not_rewritten():
    assert dc._rewritten({"objects_before": 4, "counts": {"changed": 4}}) is False
    assert dc._rewritten({"objects_before": 10, "counts": {"changed": 5}}) is False
    assert dc._rewritten({"objects_before": 5, "counts": {"changed": 3}}) is True


# ------------------------------------------------------------------ DWG through copies

@pytest.fixture
def dwg_project(project_dir, tmp_path, monkeypatch):
    """plan.dwg in two versions, with hidden copies served by a fake dxf_for."""
    copies: dict[str, bytes] = {}
    calls = []

    def fake(root, sha):
        calls.append(sha)
        return copies.get(sha)
    monkeypatch.setattr(dwg_copies, "dxf_for", fake)
    doc = _lines(3)
    (project_dir / "plan.dwg").write_bytes(b"AC1032 one")
    pj.init(str(project_dir), "T")
    pj.commit(str(project_dir), "one")
    v1 = save(doc, tmp_path, "c1.dxf")
    doc.modelspace().add_circle((0, 0), 2)
    v2 = save(doc, tmp_path, "c2.dxf")
    (project_dir / "plan.dwg").write_bytes(b"AC1032 two")
    pj.commit(str(project_dir), "two")
    s1 = pj.files_at(str(project_dir), "HEAD~1")["files"]["plan.dwg"]
    s2 = pj.files_at(str(project_dir), "HEAD")["files"]["plan.dwg"]
    return project_dir, copies, (s1, v1), (s2, v2), calls


def test_dwg_with_copies_objects_and_cache(dwg_project):
    d, copies, (s1, v1), (s2, v2), calls = dwg_project
    copies.update({s1: v1, s2: v2})
    for _ in range(2):
        r = dc.compare(str(d), "HEAD~1", "HEAD")
        (e,) = r["drawings"]
        assert e["kind"] == "dwg" and e["via_copy"] is True and e["compared"] == "objects"
        assert e["counts"]["added"] == 1 and e["picture"] is True and e["rewritten"] is False
        assert r["summary"] == ["plan.dwg: 1 added (4 objects now)."]
    assert len(calls) == 2              # the second compare came from the cache
    assert list((d / ".archgit" / "compare").glob("*-dwg.json"))
    od, nd, info = dc.pair(str(d), "HEAD~1", "HEAD", "plan.dwg")
    assert info["kind"] == "dwg" and info["via_copy"] is True
    assert len(od.objects) == 3 and len(nd.objects) == 4


def test_dwg_missing_copy_file_level(dwg_project):
    d, copies, (s1, v1), (s2, v2), _calls = dwg_project
    copies[s2] = v2
    r = dc.compare(str(d), "HEAD~1", "HEAD")
    (e,) = r["drawings"]
    assert e["compared"] == "file" and e["note"] == dc.NOTE_DWG_NO_COPY and "via_copy" not in e
    assert r["summary"] == ["plan.dwg: changed (only the file can be compared for this DWG: it "
                            "wasn't open in AutoCAD when the version was saved)."]
    with pytest.raises(CompareError) as ei:
        dc.pair(str(d), "HEAD~1", "HEAD", "plan.dwg")
    assert str(ei.value) == dc.NOTE_DWG_NO_COPY


def test_dwg_deleted_needs_only_old_copy(dwg_project):
    d, copies, (s1, v1), (s2, v2), _calls = dwg_project
    copies[s2] = v2
    (d / "plan.dwg").unlink()
    (e,) = dc.compare(str(d))["drawings"]
    assert e["status"] == "deleted" and e["compared"] == "objects" and e["counts"]["removed"] == 4


def test_dwg_copy_problems(dwg_project, monkeypatch):
    d, copies, (s1, v1), (s2, v2), _calls = dwg_project
    copies.update({s1: v1, s2: b"not a drawing"})
    (e,) = dc.compare(str(d), "HEAD~1", "HEAD")["drawings"]
    assert e["note"] == dc.NOTE_UNREADABLE
    monkeypatch.setattr(dc, "MAX_BYTES", 10)
    (e,) = dc.compare(str(d), "HEAD~1", "HEAD")["drawings"]
    assert e["note"] == dc.NOTE_TOO_BIG
    monkeypatch.setattr(dwg_copies, "dxf_for", lambda root, sha: (_ for _ in ()).throw(
        NotImplementedError()))
    assert dc._dwg_copy(str(d), s1) is None
    monkeypatch.setattr(dwg_copies, "dxf_for", lambda root, sha: bytearray(b"x"))
    assert dc._dwg_copy(str(d), s1) == b"x"


# ------------------------------------------------------------------ merge: a re-save isn't a change

def _merge_base(tmp):
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 4
    doc.layers.add("A-WALL", color=1)
    doc.layers.add("טקסט", color=2)
    blk = doc.blocks.new("DOOR")
    blk.add_line((0, 0), (90, 0))
    msp = doc.modelspace()
    h = {"w1": msp.add_line((0, 0), (100, 0), dxfattribs={"layer": "A-WALL"}).dxf.handle,
         "w2": msp.add_lwpolyline([(0, 10), (100, 10)], dxfattribs={"layer": "A-WALL"}).dxf.handle,
         "t": msp.add_text("שלום", dxfattribs={"layer": "טקסט", "insert": (1, 1)}).dxf.handle,
         "door": msp.add_blockref("DOOR", (200, 0)).dxf.handle,
         "c": msp.add_circle((50, 50), 5, dxfattribs={"linetype": "BYLAYER"}).dxf.handle}
    return doc, save(doc, tmp, "base.dxf"), h


def _autocad(data: bytes, tmp: Path, edit=None, fmt="asc") -> bytes:
    p = tmp / "edit.dxf"
    p.write_bytes(data)
    doc = ezdxf.readfile(str(p))
    if edit:
        edit(doc)
    autocad_rewrite(doc)
    for e in doc.blocks.get("DOOR"):
        e.dxf.thickness = 0.0
        e.dxf.end = Vec3(e.dxf.end) + Vec3(EPS, 0, 0)
    for e in doc.modelspace():
        if e.dxf.is_supported("linetype"):
            e.dxf.linetype = "ByLayer"
        if e.dxf.is_supported("color"):
            e.dxf.color = 256
    for st in doc.styles:
        st.dxf.width = 1.0
    doc.dxfversion = "AC1027"
    return save(doc, tmp, "ac.dxf", fmt)


def _dl(doc):
    return doc


def test_merge_autocad_resave_on_ours_takes_theirs_change(tmp_path):
    _doc, base, h = _merge_base(tmp_path)
    ours = _autocad(base, tmp_path)

    def move(doc):
        doc.entitydb[h["w1"]].translate(0, 30, 0)
    p = tmp_path / "t.dxf"
    p.write_bytes(base)
    tdoc = ezdxf.readfile(str(p))
    move(tdoc)
    theirs = save(tdoc, tmp_path, "theirs.dxf")
    res = dm.merge3("dxf", base, ours, theirs)
    assert res["status"] == "merged", res["note"]
    assert res["conflicts"] == [] and res["applied"]["moved"] == 1
    assert res["applied"]["changed"] == 0 and res["layers"]["changed"] == []


@pytest.mark.parametrize("fmt", ["asc", "bin"])
def test_merge_both_sides_resaved_by_autocad(tmp_path, fmt):
    _doc, base, h = _merge_base(tmp_path)

    def ours_edit(doc):
        doc.entitydb[h["w2"]].dxf.color = 5
    ours = _autocad(base, tmp_path, ours_edit, fmt)

    def theirs_edit(doc):
        doc.entitydb[h["c"]].dxf.radius = 7
    theirs = _autocad(base, tmp_path, theirs_edit)
    res = dm.merge3("dxf", base, ours, theirs)
    assert res["status"] == "merged", res["note"]
    assert res["conflicts"] == [] and res["applied"]["changed"] == 1
    got = dc.load("dxf", res["data"]).objects
    assert got[h["c"]].shape == dc.load("dxf", theirs).objects[h["c"]].shape


def test_merge_real_conflict_still_found_after_resave(tmp_path):
    _doc, base, h = _merge_base(tmp_path)
    ours = _autocad(base, tmp_path, lambda d: d.entitydb[h["w1"]].translate(0, 5, 0))
    theirs = _autocad(base, tmp_path, lambda d: d.entitydb[h["w1"]].translate(0, 9, 0))
    res = dm.merge3("dxf", base, ours, theirs)
    assert res["status"] == "conflicts" and [c["id"] for c in res["conflicts"]] == [f"obj:{h['w1']}"]


def test_merge_state_helpers():
    assert dm._norm(True) == 1 and dm._norm(None) is None and dm._norm(3) == 3
    assert dm._norm("ByLayer") == "bylayer" and dm._norm(1.0000000001) == 1.0
    assert dm._norm((1, 2.00000001)) == (1.0, 2.0)
    assert dm._norm(object()).startswith("<object")
    doc = ezdxf.new("R2018")
    la = doc.layers.add("X")
    plain = dm._dxf_attr_state(la, ("name",))
    la.dxf.plot = 1
    la.dxf.lineweight = -3
    assert dm._dxf_attr_state(la, ("name",)) == plain
    la.dxf.lineweight = 50
    assert dm._dxf_attr_state(la, ("name",)) != plain
    lt = doc.linetypes.get("DASHED") if "DASHED" in doc.linetypes else doc.linetypes.add(
        "DASHED", [0.75, 0.5, -0.25])
    assert "dashed" in dm._dxf_table_state(lt)
