"""Black-box tests of the FIX ROUND contract (Nov 2026).

Written from the contracts only (commit 3bc7fa0: the "FIX ROUND" sections of drawing_compare.py
and compare_picture.py, dwg_copies.py's docstring; commit a2328cb: project._full_name, the
project_history / project_timeline descriptions and the "Show, don't list" guide line), with real
DXF files made with ezdxf inside real projects (project.init / project.commit).
"""
from __future__ import annotations

import asyncio
import io
import re
import subprocess
import sys
import types
import unicodedata
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import compare_picture as cp  # noqa: E402
from arch_apps_mcp import drawing_compare as dc  # noqa: E402
from arch_apps_mcp import dwg_copies  # noqa: E402
from arch_apps_mcp import project  # noqa: E402
from arch_apps_mcp import project as pj  # noqa: E402
from arch_apps_mcp.drawing_compare import CompareError, Drawing, Obj  # noqa: E402

ezdxf = pytest.importorskip("ezdxf")
pytest.importorskip("PIL")
from PIL import Image  # noqa: E402

PNG_SIG = b"\x89PNG\r\n\x1a\n"
HEB_LAYER = "קירות"
HEB_TEXT = "דלת ראשית"
# the same Hebrew text in two code-point orders (dagesh/qamats): equal after NFC
HEB_A = "בָּית"
HEB_B = "בָּית"
assert HEB_A != HEB_B and unicodedata.normalize("NFC", HEB_A) == unicodedata.normalize("NFC", HEB_B)
CAFE_NFC = unicodedata.normalize("NFC", "café")
CAFE_NFD = unicodedata.normalize("NFD", "café")


# =============================================================== helpers: DXF drawings

def build(ver: str = "R2010", heb: str = HEB_A, mtext_heb: str = HEB_TEXT):
    """One drawing with every type the contract lists. Returns (doc, {key: handle}).
    Built the same way every time, so handles are the same in every DXF version."""
    doc = ezdxf.new(ver)
    doc.layers.add(HEB_LAYER, color=1)
    doc.layers.add("A-TEXT", color=3)
    blk = doc.blocks.new("DOOR")
    blk.add_lwpolyline([(0, 0), (10, 0), (10, 4), (0, 4)], close=True)
    blk.add_attdef("NUM", (1, 1), dxfattribs={"height": 1.0})
    m = doc.modelspace()
    h = {}
    h["line"] = m.add_line((0, 0), (100, 0), dxfattribs={"layer": HEB_LAYER}).dxf.handle
    h["lwpoly"] = m.add_lwpolyline([(0, 10, 0, 0, 0), (50, 10, 0, 0, 0), (50, 40, 0, 0, 0)],
                                   format="xyseb", dxfattribs={"layer": HEB_LAYER}).dxf.handle
    h["circle"] = m.add_circle((200, 200), 20).dxf.handle
    h["arc"] = m.add_arc((300, 300), 15, 0, 90).dxf.handle
    h["ellipse"] = m.add_ellipse((400, 100), major_axis=(30, 0, 0), ratio=0.5).dxf.handle
    h["spline"] = m.add_spline_control_frame([(0, 500), (20, 540), (40, 500), (60, 540)]).dxf.handle
    h["text"] = m.add_text("Hello", dxfattribs={"insert": (500, 500), "height": 5,
                                                 "layer": "A-TEXT"}).dxf.handle
    h["heb_text"] = m.add_text(heb, dxfattribs={"insert": (500, 600), "height": 5,
                                                 "layer": HEB_LAYER}).dxf.handle
    h["mtext"] = m.add_mtext("Hello World", dxfattribs={"insert": (600, 500),
                                                         "char_height": 4}).dxf.handle
    h["heb_mtext"] = m.add_mtext(mtext_heb, dxfattribs={"insert": (600, 600),
                                                         "char_height": 4}).dxf.handle
    ins = m.add_blockref("DOOR", (700, 100))
    ins.add_auto_attribs({"NUM": "A1"})
    h["insert"] = ins.dxf.handle
    ins2 = m.add_blockref("DOOR", (750, 100))
    ins2.add_auto_attribs({"NUM": "מספר"})
    h["heb_insert"] = ins2.dxf.handle
    hatch = m.add_hatch(color=2)
    hatch.paths.add_polyline_path([(800, 0), (850, 0), (850, 50), (800, 50)], is_closed=True)
    h["hatch"] = hatch.dxf.handle
    dim = m.add_linear_dim(base=(0, -20), p1=(0, 0), p2=(100, 0))
    dim.render()
    h["dim"] = dim.dimension.dxf.handle
    h["solid"] = m.add_solid([(900, 0), (950, 0), (900, 50), (950, 50)]).dxf.handle
    h["point"] = m.add_point((1000, 1000)).dxf.handle
    return doc, h


def save(doc, tmp: Path, name: str = "d.dxf", fmt: str = "asc") -> bytes:
    p = tmp / name
    doc.saveas(p, fmt=fmt)
    return p.read_bytes()


def reopen(data: bytes, tmp: Path, name: str = "re.dxf"):
    p = tmp / name
    p.write_bytes(data)
    return ezdxf.readfile(p)


def by_handle(doc, handle):
    return doc.entitydb[handle]


def statuses(a: bytes, b: bytes) -> dict:
    return dc.object_status(dc.load("dxf", a), dc.load("dxf", b))


def only_changed(st: dict) -> dict:
    return {k: v for k, v in st.items() if v != "unchanged"}


_FLOAT_CODES = set(range(10, 60)) | set(range(110, 150)) | set(range(210, 240)) | set(range(1010, 1060))


def ascii_pairs(data: bytes) -> list[list[str]]:
    lines = data.decode("utf-8").splitlines()
    return [[lines[i], lines[i + 1]] for i in range(0, len(lines) - 1, 2)]


def ascii_join(pairs) -> bytes:
    return ("\n".join(f"{c}\n{v}" for c, v in pairs) + "\n").encode("utf-8")


def rewrite_precision(data: bytes, fmt: str) -> bytes:
    """Write every float of the ENTITIES section with another precision (like AutoCAD does)."""
    out, in_ent, prev = [], False, None
    for c, v in ascii_pairs(data):
        code = int(c.strip())
        if code == 2 and prev == ("0", "SECTION"):
            in_ent = v.strip() == "ENTITIES"
        if in_ent and code in _FLOAT_CODES:
            try:
                v = fmt % float(v)
            except ValueError:
                pass
        out.append([c, v])
        prev = (c.strip(), v.strip())
    return ascii_join(out)


def add_lwpoly_vertex_defaults(data: bytes) -> bytes:
    """Write explicit 40/41/42 = 0 after every LWPOLYLINE vertex that has none (AutoCAD does)."""
    pairs = ascii_pairs(data)
    out, in_lw = [], False
    for i, (c, v) in enumerate(pairs):
        code = int(c.strip())
        if code == 0:
            in_lw = v.strip() == "LWPOLYLINE"
        out.append([c, v])
        if in_lw and code == 20:
            nxt = int(pairs[i + 1][0].strip()) if i + 1 < len(pairs) else 0
            if nxt not in (40, 41, 42):
                out += [[" 40", "0.0"], [" 41", "0.0"], [" 42", "0.0"]]
    return ascii_join(out)


def explicit_defaults(doc) -> None:
    """Write the default values the contract names explicitly on every entity that has them."""
    for e in doc.modelspace():
        for attr, val in (("extrusion", (0.0, 0.0, 1.0)), ("thickness", 0.0)):
            if e.dxf.is_supported(attr):
                e.dxf.set(attr, val)
        if e.dxftype() == "LWPOLYLINE":
            e.dxf.elevation = 0.0
            e.dxf.const_width = 0.0


# =============================================================== DXF: rewrites are unchanged

def test_ezdxf_roundtrip_is_unchanged(tmp_path):
    doc, h = build()
    a = save(doc, tmp_path, "a.dxf")
    b = save(reopen(a, tmp_path), tmp_path, "b.dxf")
    st = statuses(a, b)
    assert set(h.values()) <= set(st)
    assert only_changed(st) == {}


def test_explicit_default_codes_are_unchanged(tmp_path):
    doc, h = build()
    a = save(doc, tmp_path, "a.dxf")
    d2 = reopen(a, tmp_path)
    explicit_defaults(d2)
    b = save(d2, tmp_path, "b.dxf")
    assert b != a
    b = add_lwpoly_vertex_defaults(b)
    assert only_changed(statuses(a, b)) == {}


@pytest.mark.parametrize("fmt", ["%.12f", "%.16g", "%.9f"])
def test_other_float_precision_is_unchanged(tmp_path, fmt):
    doc, h = build()
    # numbers that aren't short in binary: 1/3, 2/3
    doc.modelspace().add_line((1 / 3, 2 / 3), (100 / 3, 7 / 3))
    a = save(doc, tmp_path, "a.dxf")
    b = rewrite_precision(a, fmt)
    assert b != a
    assert only_changed(statuses(a, b)) == {}


@pytest.mark.parametrize("ver", ["R2013", "R2018"])
def test_other_dxf_version_is_unchanged(tmp_path, ver):
    a = save(build("R2010")[0], tmp_path, "a.dxf")
    b = save(build(ver)[0], tmp_path, "b.dxf")
    assert b != a
    assert only_changed(statuses(a, b)) == {}


def test_binary_vs_ascii_is_unchanged(tmp_path):
    doc, h = build()
    a = save(doc, tmp_path, "a.dxf")
    b = save(doc, tmp_path, "b.dxf", fmt="bin")
    assert b.startswith(b"AutoCAD Binary DXF")
    st = statuses(a, b)
    assert set(h.values()) <= set(st)
    assert only_changed(st) == {}


def test_mtext_formatting_codes_are_unchanged(tmp_path):
    doc, h = build()
    a = save(doc, tmp_path, "a.dxf")
    d2 = reopen(a, tmp_path)
    by_handle(d2, h["mtext"]).text = "{\\fArial|b0|i0|c0|p34;Hello} \\A1;World"
    by_handle(d2, h["heb_mtext"]).text = "{\\fArial|b0|i0;" + HEB_TEXT + "}"
    b = save(d2, tmp_path, "b.dxf")
    assert only_changed(statuses(a, b)) == {}


def test_all_rewrites_together_are_unchanged(tmp_path):
    a = save(build("R2010")[0], tmp_path, "a.dxf")
    d2, h = build("R2018")
    explicit_defaults(d2)
    by_handle(d2, h["mtext"]).text = "{\\fArial|b0|i0;Hello World}"
    b = add_lwpoly_vertex_defaults(rewrite_precision(save(d2, tmp_path, "b.dxf"), "%.14f"))
    assert only_changed(statuses(a, b)) == {}


def test_hebrew_nfc_nfd_text_is_unchanged(tmp_path):
    a = save(build(heb=HEB_A, mtext_heb=CAFE_NFC + " " + HEB_A)[0], tmp_path, "a.dxf")
    b = save(build(heb=HEB_B, mtext_heb=CAFE_NFD + " " + HEB_B)[0], tmp_path, "b.dxf")
    assert a != b
    assert only_changed(statuses(a, b)) == {}


def test_hebrew_attrib_nfc_nfd_is_unchanged(tmp_path):
    doc, h = build()
    a = save(doc, tmp_path, "a.dxf")
    d2 = reopen(a, tmp_path)
    by_handle(d2, h["heb_insert"]).get_attrib("NUM").dxf.text = unicodedata.normalize("NFD", "מספר") + CAFE_NFD
    d3 = reopen(a, tmp_path, "c.dxf")
    by_handle(d3, h["heb_insert"]).get_attrib("NUM").dxf.text = "מספר" + CAFE_NFC
    b = save(d2, tmp_path, "b.dxf")
    c = save(d3, tmp_path, "c2.dxf")
    assert only_changed(statuses(c, b)) == {}


# =============================================================== DXF: real changes still found

def _set_pt(e, attr, pt):
    e.dxf.set(attr, pt)


def _lw_vertex(e):
    pts = list(e.get_points("xyseb"))
    pts[1] = (55, 10, 0, 0, 0)
    e.set_points(pts, format="xyseb")


def _lw_bulge(e):
    pts = list(e.get_points("xyseb"))
    pts[0] = (0, 10, 0, 0, 0.5)
    e.set_points(pts, format="xyseb")


def _lw_width(e):
    pts = list(e.get_points("xyseb"))
    pts[1] = (50, 10, 1.0, 2.0, 0)
    e.set_points(pts, format="xyseb")


def _spline(e):
    cps = [tuple(p) for p in e.control_points]
    cps[1] = (20, 547, 0)
    e.control_points = cps


def _hatch(e):
    e.paths.clear()
    e.paths.add_polyline_path([(800, 0), (860, 0), (850, 50), (800, 50)], is_closed=True)


def _attrib(e):
    e.get_attrib("NUM").dxf.text = "B2"


def _heb_attrib(e):
    e.get_attrib("NUM").dxf.text = "מספק"


CHANGES = {
    "line end": ("line", lambda e: _set_pt(e, "end", (120, 0, 0))),
    "lwpolyline vertex": ("lwpoly", _lw_vertex),
    "lwpolyline bulge": ("lwpoly", _lw_bulge),
    "lwpolyline width": ("lwpoly", _lw_width),
    "circle radius": ("circle", lambda e: setattr(e.dxf, "radius", 25)),
    "circle center": ("circle", lambda e: _set_pt(e, "center", (200, 200.5, 0)) or setattr(e.dxf, "radius", 21)),
    "arc end angle": ("arc", lambda e: setattr(e.dxf, "end_angle", 120)),
    "ellipse ratio": ("ellipse", lambda e: setattr(e.dxf, "ratio", 0.4)),
    "spline control point": ("spline", _spline),
    "text content": ("text", lambda e: setattr(e.dxf, "text", "Hallo")),
    "text height": ("text", lambda e: setattr(e.dxf, "height", 7)),
    "hebrew text content": ("heb_text", lambda e: setattr(e.dxf, "text", "בית")),
    "mtext content": ("mtext", lambda e: setattr(e, "text", "Hello Earth")),
    "hebrew mtext content": ("heb_mtext", lambda e: setattr(e, "text", "דלת אחורית")),
    "insert scale": ("insert", lambda e: setattr(e.dxf, "xscale", 2.0)),
    "insert rotation": ("insert", lambda e: setattr(e.dxf, "rotation", 30.0)),
    "attrib text": ("insert", _attrib),
    "hebrew attrib text": ("heb_insert", _heb_attrib),
    "hatch boundary": ("hatch", _hatch),
    "dimension defpoint": ("dim", lambda e: _set_pt(e, "defpoint2", (0, 5, 0))),
    "solid vertex": ("solid", lambda e: _set_pt(e, "vtx1", (960, 0, 0))),
}


@pytest.mark.parametrize("what", sorted(CHANGES))
def test_real_change_is_found(tmp_path, what):
    key, mutate = CHANGES[what]
    doc, h = build()
    a = save(doc, tmp_path, "a.dxf")
    d2 = reopen(a, tmp_path)
    mutate(by_handle(d2, h[key]))
    b = save(d2, tmp_path, "b.dxf")
    st = statuses(a, b)
    assert only_changed(st) == {h[key]: "changed"}, what


@pytest.mark.parametrize("what", ["line end", "circle radius", "text content", "insert rotation",
                                  "lwpolyline bulge"])
def test_real_change_found_after_rewrite(tmp_path, what):
    """An AutoCAD-style rewrite (other version, defaults, precision) plus one real change."""
    key, mutate = CHANGES[what]
    a = save(build("R2010")[0], tmp_path, "a.dxf")
    d2, h = build("R2018")
    explicit_defaults(d2)
    mutate(by_handle(d2, h[key]))
    b = rewrite_precision(save(d2, tmp_path, "b.dxf"), "%.12f")
    assert only_changed(statuses(a, b)) == {h[key]: "changed"}


def test_layer_and_colour_stay_out_of_shape(tmp_path):
    doc, h = build()
    a = save(doc, tmp_path, "a.dxf")
    d2 = reopen(a, tmp_path)
    by_handle(d2, h["circle"]).dxf.color = 5
    by_handle(d2, h["circle"]).dxf.lineweight = 50
    by_handle(d2, h["line"]).dxf.layer = "A-TEXT"
    b = save(d2, tmp_path, "b.dxf")
    old, new = dc.load("dxf", a), dc.load("dxf", b)
    assert old.objects[h["circle"]].shape == new.objects[h["circle"]].shape
    assert old.objects[h["line"]].shape == new.objects[h["line"]].shape
    d = dc.diff_drawings(old, new)
    changed = {c["id"]: c for c in d["objects"]["changed"]}
    assert changed[h["line"]]["what"] == ["layer"]


def test_hebrew_layer_names_in_diff(tmp_path):
    doc, h = build()
    a = save(doc, tmp_path, "a.dxf")
    d2 = reopen(a, tmp_path)
    _set_pt(by_handle(d2, h["line"]), "end", (150, 0, 0))
    b = save(d2, tmp_path, "b.dxf")
    d = dc.diff_drawings(dc.load("dxf", a), dc.load("dxf", b))
    assert d["counts"]["changed"] == 1
    assert d["by_layer"] == [{"layer": HEB_LAYER, "added": 0, "removed": 0, "changed": 1, "moved": 0}]
    assert d["objects"]["changed"][0]["layer"] == HEB_LAYER
    assert any(line.startswith(HEB_LAYER + ":") for line in d["summary"])


def test_moved_still_moved(tmp_path):
    doc, h = build()
    a = save(doc, tmp_path, "a.dxf")
    d2 = reopen(a, tmp_path)
    e = by_handle(d2, h["circle"])
    e.dxf.center = (210, 200, 0)
    b = rewrite_precision(save(d2, tmp_path, "b.dxf"), "%.12f")
    assert only_changed(statuses(a, b)) == {h["circle"]: "moved"}


# =============================================================== projects (compare / pair)

def lines_doc(n: int, change: int = 0, move: int = 0, remove: int = 0, ver: str = "R2010"):
    """n lines (same handles every time); the first `change` get a longer end, the next `move`
    are moved, the next `remove` are deleted."""
    doc = ezdxf.new(ver)
    m = doc.modelspace()
    ents = [m.add_line((0, 10 * i), (100, 10 * i)) for i in range(n)]
    k = 0
    for e in ents[k:k + change]:
        e.dxf.end = (130, e.dxf.end.y, 0)
    k += change
    for e in ents[k:k + move]:
        e.dxf.start = (e.dxf.start.x + 500, e.dxf.start.y, 0)
        e.dxf.end = (e.dxf.end.x + 500, e.dxf.end.y, 0)
    k += move
    for e in ents[k:k + remove]:
        m.delete_entity(e)
    return doc


def make_project(tmp_path: Path, name: str, first: bytes, second: bytes) -> Path:
    proj = tmp_path / "פרויקט"
    proj.mkdir(exist_ok=True)
    (proj / name).write_bytes(first)
    project.init(str(proj), "P")
    project.commit(str(proj), "one")
    (proj / name).write_bytes(second)
    project.commit(str(proj), "two")
    return proj


def entry_for(tmp_path, first_doc, second_doc, name="plan.dxf"):
    a = save(first_doc, tmp_path, "a.dxf")
    b = save(second_doc, tmp_path, "b.dxf")
    proj = make_project(tmp_path, name, a, b)
    res = dc.compare(str(proj), "HEAD~1", "HEAD")
    entries = [e for e in res["drawings"] if e["file"] == name]
    assert len(entries) == 1
    return entries[0], res


MOST = " Most of the drawing changed."


@pytest.mark.parametrize("n,change,move,remove,expected", [
    (5, 3, 0, 0, True),       # 60% of 5
    (5, 5, 0, 0, True),
    (10, 6, 0, 0, True),
    (10, 7, 3, 0, True),
    (5, 2, 0, 0, False),      # 40%
    (10, 5, 0, 0, False),     # 50%
    (4, 4, 0, 0, False),      # fewer than 5 objects
    (10, 0, 10, 0, False),    # moved don't count
    (10, 0, 0, 10, False),    # removed don't count
    (10, 5, 3, 2, False),     # 50% changed
    (10, 0, 0, 0, False),     # nothing changed
])
def test_rewritten_flag(tmp_path, n, change, move, remove, expected):
    e, res = entry_for(tmp_path, lines_doc(n), lines_doc(n, change, move, remove))
    assert e["compared"] == "objects"
    assert e["counts"]["changed"] == change and e["counts"]["moved"] == move
    assert e["rewritten"] is expected
    first = e["summary"][0]
    if expected:
        assert first.endswith(MOST), first
    else:
        assert MOST.strip() not in " ".join(e["summary"])


def test_rewritten_whole_file_conversion(tmp_path):
    # 8 lines: everything changed - the kind of file a conversion produces
    e, res = entry_for(tmp_path, lines_doc(8), lines_doc(8, change=8))
    assert e["rewritten"] is True
    assert e["summary"][0].startswith("8 changed")
    assert e["summary"][0].endswith(MOST)


def test_rewrite_by_autocad_not_flagged(tmp_path):
    """The pilot case: an AutoCAD re-save of an unchanged drawing compares as nothing changed."""
    a_doc = build("R2010")[0]
    b_doc, h = build("R2018")
    explicit_defaults(b_doc)
    e, res = entry_for(tmp_path, a_doc, b_doc)
    assert e["counts"]["changed"] == 0 and e["counts"]["moved"] == 0
    assert e["rewritten"] is False
    assert e["summary"][0].startswith("Nothing changed in the drawing")


def test_added_drawing_not_rewritten(tmp_path):
    proj = tmp_path / "p"
    proj.mkdir()
    (proj / "x.txt").write_text("x")
    project.init(str(proj), "P")
    project.commit(str(proj), "one")
    save(lines_doc(8), proj, "new.dxf")
    project.commit(str(proj), "two")
    res = dc.compare(str(proj), "HEAD~1", "HEAD")
    e = res["drawings"][0]
    assert e["status"] == "added" and e["compared"] == "objects"
    assert e["rewritten"] is False


# =============================================================== DWG through hidden copies

def dwg_project(tmp_path: Path, v1=b"AC1032 fake dwg one", v2=b"AC1032 fake dwg two", name="plan.dwg"):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / name).write_bytes(v1)
    project.init(str(proj), "P")
    project.commit(str(proj), "one")
    sha1 = project.files_at(str(proj), "HEAD")["files"][name]
    (proj / name).write_bytes(v2)
    project.commit(str(proj), "two")
    sha2 = project.files_at(str(proj), "HEAD")["files"][name]
    assert sha1 != sha2
    return proj, sha1, sha2


def fake_copies(monkeypatch, copies: dict):
    calls = []

    def dxf_for(root, sha):
        calls.append((root, sha))
        return copies.get(sha)
    monkeypatch.setattr(dwg_copies, "dxf_for", dxf_for)
    monkeypatch.setattr(dwg_copies, "has_copy", lambda root, sha: sha in copies)
    return calls


def test_dwg_with_copies_compares_objects(tmp_path, monkeypatch):
    proj, s1, s2 = dwg_project(tmp_path)
    a = save(lines_doc(6), tmp_path, "a.dxf")
    b = save(lines_doc(6, change=1, move=1), tmp_path, "b.dxf")
    calls = fake_copies(monkeypatch, {s1: a, s2: b})
    res = dc.compare(str(proj), "HEAD~1", "HEAD")
    e = res["drawings"][0]
    assert e["file"] == "plan.dwg"
    assert e["kind"] == "dwg"
    assert e["via_copy"] is True
    assert e["compared"] == "objects"
    assert e["note"] is None
    assert e["picture"] is True
    assert e["counts"]["changed"] == 1 and e["counts"]["moved"] == 1
    assert e["counts"]["unchanged"] == 4
    assert e["rewritten"] is False
    assert {c[1] for c in calls} >= {s1, s2}
    assert any(Path(c[0]).resolve() == proj.resolve() for c in calls)
    assert any(line.startswith("plan.dwg:") for line in res["summary"])


def test_dwg_copy_missing_on_one_side_is_file_level(tmp_path, monkeypatch):
    proj, s1, s2 = dwg_project(tmp_path)
    fake_copies(monkeypatch, {s2: save(lines_doc(3), tmp_path, "b.dxf")})
    e = dc.compare(str(proj), "HEAD~1", "HEAD")["drawings"][0]
    assert e["kind"] == "dwg"
    assert e["compared"] == "file"
    assert e["note"] == dc.NOTE_DWG_NO_COPY
    assert e.get("via_copy") in (None, False)
    assert "counts" not in e


def test_dwg_copy_missing_new_side_is_file_level(tmp_path, monkeypatch):
    proj, s1, s2 = dwg_project(tmp_path)
    fake_copies(monkeypatch, {s1: save(lines_doc(3), tmp_path, "a.dxf")})
    e = dc.compare(str(proj), "HEAD~1", "HEAD")["drawings"][0]
    assert e["compared"] == "file"
    assert e["note"] == dc.NOTE_DWG_NO_COPY


def test_dwg_without_any_copy_is_file_level(tmp_path, monkeypatch):
    proj, s1, s2 = dwg_project(tmp_path)
    fake_copies(monkeypatch, {})
    e = dc.compare(str(proj), "HEAD~1", "HEAD")["drawings"][0]
    assert e["compared"] == "file"
    assert e["note"] in (dc.NOTE_DWG_NO_COPY, dc.NOTE_DWG)


def test_added_dwg_needs_only_new_copy(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "a.txt").write_text("x")
    project.init(str(proj), "P")
    project.commit(str(proj), "one")
    (proj / "תוכנית.dwg").write_bytes(b"AC1032 new dwg")
    project.commit(str(proj), "two")
    sha = project.files_at(str(proj), "HEAD")["files"]["תוכנית.dwg"]
    fake_copies(monkeypatch, {sha: save(lines_doc(3), tmp_path, "n.dxf")})
    e = dc.compare(str(proj), "HEAD~1", "HEAD")["drawings"][0]
    assert e["status"] == "added"
    assert e["kind"] == "dwg" and e["via_copy"] is True and e["compared"] == "objects"
    assert e["counts"]["added"] == 3


def test_added_dwg_without_copy_is_file_level(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "a.txt").write_text("x")
    project.init(str(proj), "P")
    project.commit(str(proj), "one")
    (proj / "new.dwg").write_bytes(b"AC1032 new dwg")
    project.commit(str(proj), "two")
    fake_copies(monkeypatch, {})
    e = dc.compare(str(proj), "HEAD~1", "HEAD")["drawings"][0]
    assert e["status"] == "added" and e["compared"] == "file"
    assert e["note"] == dc.NOTE_DWG_NO_COPY


def test_deleted_dwg_needs_only_old_copy(tmp_path, monkeypatch):
    proj, s1, s2 = dwg_project(tmp_path)
    (proj / "plan.dwg").unlink()
    project.commit(str(proj), "three")
    fake_copies(monkeypatch, {s2: save(lines_doc(4), tmp_path, "o.dxf")})
    e = dc.compare(str(proj), "HEAD~1", "HEAD")["drawings"][0]
    assert e["status"] == "deleted"
    assert e["via_copy"] is True and e["compared"] == "objects"
    assert e["counts"]["removed"] == 4


def test_dwg_on_disk_with_copy(tmp_path, monkeypatch):
    proj, s1, s2 = dwg_project(tmp_path)
    (proj / "plan.dwg").write_bytes(b"AC1032 fake dwg three")
    s3 = project.files_at(str(proj), "")["files"]["plan.dwg"]
    fake_copies(monkeypatch, {s2: save(lines_doc(5), tmp_path, "a.dxf"),
                              s3: save(lines_doc(5, change=1), tmp_path, "b.dxf")})
    res = dc.compare(str(proj), "HEAD", "")
    e = res["drawings"][0]
    assert res["new"] == "disk"
    assert e["compared"] == "objects" and e["counts"]["changed"] == 1


def test_pair_dwg_with_copies(tmp_path, monkeypatch):
    proj, s1, s2 = dwg_project(tmp_path)
    fake_copies(monkeypatch, {s1: save(lines_doc(5), tmp_path, "a.dxf"),
                              s2: save(lines_doc(5, change=2), tmp_path, "b.dxf")})
    old, new, info = dc.pair(str(proj), "HEAD~1", "HEAD", "plan.dwg")
    assert isinstance(old, Drawing) and isinstance(new, Drawing)
    assert len(old.objects) == 5 and len(new.objects) == 5
    assert info["kind"] == "dwg"
    assert info["old_sha"] == s1 and info["new_sha"] == s2
    st = dc.object_status(old, new)
    assert sorted(st.values()).count("changed") == 2


def test_pair_dwg_missing_copy_raises(tmp_path, monkeypatch):
    proj, s1, s2 = dwg_project(tmp_path)
    fake_copies(monkeypatch, {s1: save(lines_doc(5), tmp_path, "a.dxf")})
    with pytest.raises(CompareError):
        dc.pair(str(proj), "HEAD~1", "HEAD", "plan.dwg")


def test_picture_of_dwg_with_copies(tmp_path, monkeypatch):
    proj, s1, s2 = dwg_project(tmp_path)
    fake_copies(monkeypatch, {s1: save(lines_doc(5), tmp_path, "a.dxf"),
                              s2: save(lines_doc(5, change=2), tmp_path, "b.dxf")})
    png = cp.picture(str(proj), "HEAD~1", "HEAD", file="plan.dwg", size=400)
    assert png.startswith(PNG_SIG)
    img = Image.open(io.BytesIO(png)).convert("RGB")
    assert count(img, cp.CHANGED) > 0


# =============================================================== picture

def O(oid, x0, y0, x1, y1, typ="polyline"):
    """A rectangle object (x0,y0)-(x1,y1); a zero-height one is a single line."""
    if y0 == y1 or x0 == x1:
        lines = [[(x0, y0), (x1, y1)]]
    else:
        lines = [[(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]]
    return Obj(id=oid, type=typ, layer="0", name="", shape=f"{oid}{x0}{y0}{x1}{y1}",
               bbox=(x0, y0, 0.0, x1, y1, 0.0), lines=lines)


def D(*objs):
    return Drawing(kind="dxf", units="cm", objects={o.id: o for o in objs}, layers={})


def img_of(old, new, status, size=800, zoom="all"):
    return Image.open(io.BytesIO(cp.render(old, new, status, size=size, zoom=zoom))).convert("RGB")


def pixels(img) -> list:
    flat = getattr(img, "get_flattened_data", None)
    return list(flat() if flat else img.getdata())


def count(img, colour) -> int:
    return sum(1 for p in pixels(img) if p == tuple(colour))


def where(img, colour):
    w, h = img.size
    px = img.load()
    pts = [(x, y) for y in range(h) for x in range(w) if px[x, y] == tuple(colour)]
    if not pts:
        return None
    return (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))


def blend(rgba):
    a = rgba[3] / 255
    return tuple(255 + (c - 255) * a for c in rgba[:3])


def near(p, q, tol=4):
    return all(abs(a - b) <= tol for a, b in zip(p, q))


WHITE = (255, 255, 255)


def test_constants():
    assert cp.CHANGED == (234, 88, 12)
    assert cp.HALO_CHG == (234, 88, 12, 38)
    assert cp.ADD == (22, 163, 74) and cp.DEL == (220, 38, 38)


def test_big_wall_changed_has_no_halo():
    old = D(O("wall", 0, 0, 1000, 790))
    new = D(O("wall", 0, 0, 1000, 800))
    img = img_of(old, new, {"wall": "changed"})
    bb = where(img, cp.CHANGED)
    assert bb is not None
    px = img.load()
    cx, cy = (bb[0] + bb[2]) // 2, (bb[1] + bb[3]) // 2
    assert px[cx, cy] == WHITE
    # the whole inside of the wall is background (no tint)
    inner = [px[x, y] for x in range(bb[0] + 10, bb[2] - 10, 7) for y in range(bb[1] + 20, bb[3] - 20, 7)]
    white = sum(1 for p in inner if p == WHITE)
    assert white / len(inner) > 0.97


def test_long_thin_wall_has_no_halo():
    frame = O("frame", 0, 0, 1000, 800)
    old = D(frame, O("wall", 0, 400, 1000, 400))
    new = D(frame, O("wall", 0, 400, 990, 400))
    img = img_of(old, new, {"frame": "unchanged", "wall": "changed"})
    bb = where(img, cp.CHANGED)
    assert bb is not None
    px = img.load()
    mid = (bb[0] + bb[2]) // 2
    for d in (4, 6):
        assert px[mid, bb[1] - d] == WHITE and px[mid, bb[3] + d] == WHITE


def test_small_changed_object_has_orange_halo_and_red_dashed_old_lines():
    frame = O("frame", 0, 0, 1000, 1000)
    old = D(frame, O("box", 100, 100, 160, 160))
    new = D(frame, O("box", 100, 100, 150, 150))
    img = img_of(old, new, {"frame": "unchanged", "box": "changed"})
    bb = where(img, cp.CHANGED)
    assert bb is not None
    assert count(img, cp.ADD) == 0          # changed in place is not green any more
    assert count(img, cp.DEL) > 0           # the old lines, red
    px = img.load()
    midy = (bb[1] + bb[3]) // 2
    halo = px[bb[0] - 3, midy]
    assert near(halo, blend(cp.HALO_CHG)), halo
    # the new lines lie over the old ones where they coincide (left edge: orange, not red)
    left = [px[bb[0], y] for y in range(bb[1] + 2, bb[3] - 2)]
    assert sum(1 for p in left if p == tuple(cp.CHANGED)) > 0.9 * len(left)
    # the old right edge (x=160) is dashed: red and gaps along it
    red = where(img, cp.DEL)
    col = [px[red[2], y] for y in range(red[1] + 2, red[3] - 2)]
    assert any(p == tuple(cp.DEL) for p in col) and any(p != tuple(cp.DEL) for p in col)


def test_small_moved_object_is_green_with_green_halo():
    frame = O("frame", 0, 0, 1000, 1000)
    old = D(frame, O("box", 100, 100, 150, 150))
    new = D(frame, O("box", 300, 100, 350, 150))
    img = img_of(old, new, {"frame": "unchanged", "box": "moved"})
    assert count(img, cp.CHANGED) == 0
    assert count(img, cp.ADD) > 0 and count(img, cp.DEL) > 0
    bb = where(img, cp.ADD)
    px = img.load()
    assert near(px[bb[0] - 3, (bb[1] + bb[3]) // 2], blend(cp.HALO_ADD)), px[bb[0] - 3, (bb[1] + bb[3]) // 2]


def test_small_added_object_is_green_with_halo():
    frame = O("frame", 0, 0, 1000, 1000)
    old = D(frame)
    new = D(frame, O("box", 500, 500, 540, 540))
    img = img_of(old, new, {"frame": "unchanged", "box": "added"})
    assert count(img, cp.CHANGED) == 0 and count(img, cp.DEL) == 0
    bb = where(img, cp.ADD)
    px = img.load()
    assert near(px[bb[0] - 3, (bb[1] + bb[3]) // 2], blend(cp.HALO_ADD))


def test_big_added_object_has_no_halo():
    old = D(O("dot", 0, 0, 1, 1))
    new = D(O("dot", 0, 0, 1, 1), O("slab", 0, 0, 1000, 1000))
    img = img_of(old, new, {"dot": "unchanged", "slab": "added"})
    bb = where(img, cp.ADD)
    px = img.load()
    assert px[(bb[0] + bb[2]) // 2, (bb[1] + bb[3]) // 2] == WHITE


def test_small_removed_object_has_red_halo():
    frame = O("frame", 0, 0, 1000, 1000)
    old = D(frame, O("box", 500, 500, 540, 540))
    new = D(frame)
    img = img_of(old, new, {"frame": "unchanged", "box": "removed"})
    bb = where(img, cp.DEL)
    px = img.load()
    assert near(px[bb[0] - 3, (bb[1] + bb[3]) // 2], blend(cp.HALO_DEL))


def test_pilot_case_mostly_white():
    """Outer wall + stair outline + a text changed in place, 3 short lines added."""
    old = D(O("wall", 0, 0, 1000, 800), O("stair", 600, 100, 800, 400),
            Obj("text", "text", "0", "", "t1", (300, 300, 0, 300, 300, 0), []))
    new = D(O("wall", 0, 0, 1000, 810), O("stair", 600, 100, 810, 400),
            Obj("text", "text", "0", "", "t2", (300, 300, 0, 300, 300, 0), []),
            O("l1", 100, 600, 150, 600), O("l2", 100, 650, 150, 650), O("l3", 100, 700, 150, 700))
    st = {"wall": "changed", "stair": "changed", "text": "changed",
          "l1": "added", "l2": "added", "l3": "added"}
    for zoom in ("auto", "all"):
        img = img_of(old, new, st, size=1000, zoom=zoom)
        data = pixels(img)
        white = sum(1 for p in data if p == WHITE) / len(data)
        assert white > 0.85, (zoom, white)
        assert count(img, cp.CHANGED) > 0 and count(img, cp.ADD) > 0


# =============================================================== dwg_copies

def _project(tmp_path: Path, name="פרויקט") -> Path:
    proj = tmp_path / name
    proj.mkdir()
    (proj / "a.txt").write_text("x")
    project.init(str(proj), "P")
    return proj


def test_folder_and_naming(tmp_path):
    assert dwg_copies.FOLDER == "dwg"
    proj = _project(tmp_path)
    sha = "ab" * 20
    folder = proj / ".archgit" / "dwg"
    folder.mkdir(parents=True, exist_ok=True)
    data = save(lines_doc(2), tmp_path, "c.dxf")
    (folder / f"{sha}.dxf").write_bytes(data)
    assert dwg_copies.has_copy(str(proj), sha) is True
    assert dwg_copies.dxf_for(str(proj), sha) == data
    other = "cd" * 20
    assert dwg_copies.has_copy(str(proj), other) is False
    assert dwg_copies.dxf_for(str(proj), other) is None


def test_dxf_for_without_folder(tmp_path):
    proj = _project(tmp_path, "plain")
    assert dwg_copies.dxf_for(str(proj), "ef" * 20) is None
    assert dwg_copies.has_copy(str(proj), "ef" * 20) is False


def test_copies_used_by_compare_from_folder(tmp_path):
    """No monkeypatching: copies placed in FOLDER under the DWG content ids are read by compare."""
    proj, s1, s2 = dwg_project(tmp_path)
    folder = proj / ".archgit" / dwg_copies.FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{s1}.dxf").write_bytes(save(lines_doc(5), tmp_path, "a.dxf"))
    (folder / f"{s2}.dxf").write_bytes(save(lines_doc(5, change=1), tmp_path, "b.dxf"))
    e = dc.compare(str(proj), "HEAD~1", "HEAD")["drawings"][0]
    assert e["via_copy"] is True and e["counts"]["changed"] == 1


def _check_result(r, files):
    assert isinstance(r, dict)
    assert isinstance(r["made"], list) and isinstance(r["skipped"], list)
    for s in r["skipped"]:
        assert set(s) >= {"file", "reason"}
        assert isinstance(s["reason"], str) and s["reason"].strip()
    named = set(r["made"]) | {s["file"] for s in r["skipped"]}
    for f in files:
        if not f.lower().endswith(".dwg"):
            assert f not in named, f


@pytest.mark.parametrize("platform", ["linux", "win32", "darwin"])
def test_make_copies_never_raises_without_autocad(tmp_path, monkeypatch, platform):
    proj = _project(tmp_path)
    (proj / "תוכנית.dwg").write_bytes(b"AC1032 x")
    (proj / "PLAN.DWG").write_bytes(b"AC1032 y")
    (proj / "notes.txt").write_text("n")
    (proj / "model.3dm").write_bytes(b"3dm")
    files = ["תוכנית.dwg", "PLAN.DWG", "notes.txt", "model.3dm", "missing.dwg"]
    monkeypatch.setattr(sys, "platform", platform)
    r = dwg_copies.make_copies(str(proj), files)
    _check_result(r, files)
    # without AutoCAD nothing can be made
    assert r["made"] == [] or all(f.lower().endswith(".dwg") for f in r["made"])
    folder = proj / ".archgit" / "dwg"
    made_files = list(folder.glob("*.dxf")) if folder.exists() else []
    assert len(made_files) <= len(r["made"])


def test_make_copies_empty_and_odd_input(tmp_path):
    proj = _project(tmp_path)
    _check_result(dwg_copies.make_copies(str(proj), []), [])
    _check_result(dwg_copies.make_copies(str(proj), ["a.txt", "dir/b.pdf"]), ["a.txt", "dir/b.pdf"])
    r = dwg_copies.make_copies(str(tmp_path / "no such folder"), ["x.dwg"])
    assert isinstance(r, dict) and "made" in r and "skipped" in r


def test_make_copies_survives_broken_autocad(tmp_path, monkeypatch):
    """Whatever the AutoCAD bridges do, make_copies never raises."""
    from arch_apps_mcp import autocad
    proj = _project(tmp_path)
    (proj / "plan.dwg").write_bytes(b"AC1032")

    def boom(*a, **k):
        raise RuntimeError("COM exploded")
    for name in dir(autocad):
        obj = getattr(autocad, name)
        if callable(obj) and not name.startswith("__") and isinstance(obj, types.FunctionType) \
                and obj.__module__ == autocad.__name__:
            monkeypatch.setattr(autocad, name, boom)
    for platform in ("win32", "darwin"):
        monkeypatch.setattr(sys, "platform", platform)
        r = dwg_copies.make_copies(str(proj), ["plan.dwg"])
        _check_result(r, ["plan.dwg"])
        assert "plan.dwg" not in r["made"]


def test_to_dwg_without_autocad_raises_and_leaves_dest(tmp_path):
    proj = _project(tmp_path)
    (proj / "plan.dwg").write_bytes(b"ORIGINAL")
    with pytest.raises(CompareError) as ei:
        dwg_copies.to_dwg(str(proj), save(lines_doc(2), tmp_path, "c.dxf"), "plan.dwg")
    assert str(ei.value).strip()
    assert (proj / "plan.dwg").read_bytes() == b"ORIGINAL"


def test_needs_autocad_message_is_plain():
    assert "AutoCAD" in dwg_copies.NEEDS_AUTOCAD
    for word in ("COM", "DXF", "commit", "blob", "sha"):
        assert word not in dwg_copies.NEEDS_AUTOCAD


def test_note_dwg_no_copy_is_plain():
    assert "AutoCAD" in dc.NOTE_DWG_NO_COPY
    for word in ("DXF", "commit", "blob", "copy id", "sha"):
        assert word not in dc.NOTE_DWG_NO_COPY


# =============================================================== full name, descriptions, guide

def test_full_name_mac_hebrew(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    seen = []

    def run(cmd, *a, **k):
        seen.append(cmd)
        return types.SimpleNamespace(returncode=0, stdout="נועם אשכנזי\n", stderr="")
    monkeypatch.setattr(subprocess, "run", run)
    assert pj._full_name() == "נועם אשכנזי"
    assert seen and list(seen[0])[:2] == ["id", "-F"]


@pytest.mark.parametrize("stdout,code", [("   \n", 0), ("", 0), ("Someone", 1)])
def test_full_name_mac_fallback(monkeypatch, stdout, code):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: types.SimpleNamespace(returncode=code, stdout=stdout, stderr=""))
    monkeypatch.setattr(pj, "_user", lambda: "noam")
    assert pj._full_name() == "noam"


def test_full_name_strips_angle_brackets(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: types.SimpleNamespace(returncode=0, stdout="Noam <A>\n", stderr=""))
    name = pj._full_name()
    assert "<" not in name and ">" not in name and name.startswith("Noam")


@pytest.mark.skipif(sys.platform == "win32", reason="pwd is POSIX")
def test_full_name_linux_empty_gecos(monkeypatch):
    import pwd
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: types.SimpleNamespace(pw_gecos=",,,"))
    monkeypatch.setattr(pj, "_user", lambda: "noam")
    assert pj._full_name() == "noam"


def test_new_version_author_full_name_and_explicit(tmp_path, monkeypatch):
    monkeypatch.setattr(pj, "_full_name", lambda: "נועם אשכנזי")
    (tmp_path / "a.txt").write_text("x")
    pj.init(str(tmp_path), "P")
    pj.commit(str(tmp_path), "first")
    (tmp_path / "a.txt").write_text("y")
    pj.commit(str(tmp_path), "second", author="Dana")
    log = pj.log(str(tmp_path))
    assert log[0]["author"] == "Dana"
    assert log[1]["author"] == "נועם אשכנזי"


def _tools():
    from arch_apps_mcp import server
    return {t.name: t for t in asyncio.run(server.mcp.list_tools())}


def test_history_description_points_to_timeline():
    t = _tools()
    hist = t["project_history"].description
    assert "project_timeline" in hist
    assert "תראה לי את הגרסאות" in hist
    tl = t["project_timeline"].description
    assert "תראה לי" in tl and "חלופות" in tl and "היסטוריה" in tl


def test_core_guide_show_dont_list():
    core = (ROOT / "server" / "src" / "arch_apps_mcp" / "guides" / "core.md").read_text(encoding="utf-8")
    line = next(ln for ln in core.splitlines() if "Show, don't list" in ln)
    assert "project_timeline" in line
    assert "never only `project_history`" in line
    for phrase in ("show me the versions", "תראה לי את הגרסאות", "מה ההיסטוריה של הפרויקט", "אילו חלופות יש"):
        assert phrase in line
    assert re.search(r"history", line)
