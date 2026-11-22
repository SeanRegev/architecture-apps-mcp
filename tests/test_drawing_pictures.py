"""PHASE 6a: the picture saved with a version is the drawing only (owner: "only the drawing, not
the extra stuff"). compare_picture.render_drawing pixels, and version_pictures.capture_for_version
drawing real small Rhino/DXF files (and DWGs through their hidden DXF copy) from the version's
contents, with the app capture only as a fallback that shows the drawing area only."""
from __future__ import annotations

import io
import json
import re
import struct
import uuid
import zlib
from pathlib import Path

import pytest
from PIL import Image

from arch_apps_mcp import adobe, apps_sync, autocad, dwg_copies, project, rhino, server, util
from arch_apps_mcp import compare_picture as cp
from arch_apps_mcp import version_pictures as vp
from arch_apps_mcp.drawing_compare import CompareError, Drawing, Layer, Obj

ezdxf = pytest.importorskip("ezdxf")


# ------------------------------------------------------------------ helpers

def png(w: int, h: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    raw = b"".join(b"\x00" + b"\x00\x00\x00" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def img(data: bytes) -> Image.Image:
    im = Image.open(io.BytesIO(data))
    assert im.format == "PNG"
    return im.convert("RGB")


def pixels(im, box=None):
    region = im.crop(box) if box else im
    get = getattr(region, "get_flattened_data", None) or region.getdata
    return list(get())


def count(im, colour, box=None) -> int:
    return pixels(im, box).count(colour)


def border_free(im):
    w, h = im.size
    m = cp.MARGIN
    for box in ((0, 0, w, m), (0, h - m, w, h), (0, 0, m, h), (w - m, 0, w, h)):
        assert set(pixels(im, box)) == {cp.BG}, box


def ob(oid, lines=None, bbox=None, layer="L"):
    lines = lines or []
    if bbox is None and lines:
        xs = [p[0] for line in lines for p in line]
        ys = [p[1] for line in lines for p in line]
        bbox = (min(xs), min(ys), 0.0, max(xs), max(ys), 0.0)
    return Obj(oid, "line", layer, "", "s", bbox, lines)


def dr(*objs, layers=None):
    lay = {n: Layer(f"id-{n}", n, c, True, False) for n, c in (layers or {}).items()}
    return Drawing("dxf", "cm", {o.id: o for o in objs}, lay)


def rect(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]


# ------------------------------------------------------------------ render_drawing: pixels

def test_lines_are_drawn_in_ink_on_white():
    d = dr(ob("a", [rect(0, 0, 200, 100)]), ob("b", [[(0, 50), (200, 50)]]))
    im = img(cp.render_drawing(d, 400))
    assert im.size == (400, 200)
    assert set(pixels(im)) <= {cp.BG, cp.INK}
    # the middle line runs across the whole free area, 1 px thick
    rows = [y for y in range(im.size[1]) if count(im, cp.INK, (0, y, im.size[0], y + 1)) > 250]
    assert len(rows) == 3  # top edge, middle line, bottom edge: each one row
    assert all(b - a > 1 for a, b in zip(rows, rows[1:]))
    border_free(im)


def test_dark_layer_colour_is_kept_light_layers_draw_in_ink():
    d = dr(ob("dark", [[(0, 0), (100, 0)]], layer="A-DOOR"),
           ob("white", [[(0, 30), (100, 30)]], layer="A-WALL"),
           ob("yellow", [[(0, 60), (100, 60)]], layer="A-TEXT"),
           ob("blue", [[(0, 100), (100, 100)]], layer="A-STAIR"),
           layers={"A-DOOR": "#ff0000", "A-WALL": "#ffffff", "A-TEXT": "#FFFF00",
                   "A-STAIR": "#0000ff"})
    im = img(cp.render_drawing(d, 400))
    assert count(im, (255, 0, 0)) > 200
    assert count(im, (0, 0, 255)) > 200
    assert count(im, cp.INK) > 400            # white and yellow lines: INK, not invisible
    assert count(im, (255, 255, 0)) == 0
    assert set(pixels(im)) == {cp.BG, cp.INK, (255, 0, 0), (0, 0, 255)}


@pytest.mark.parametrize("colour", ["", "#12", "zzzzzz", None, "#gg0000"])
def test_odd_layer_colours_and_unknown_layers_draw_in_ink(colour):
    d = dr(ob("a", [[(0, 0), (100, 0)]], layer="X"), ob("b", [[(0, 50), (100, 50)]], layer="nowhere"),
           layers={"X": colour})
    im = img(cp.render_drawing(d, 300))
    assert set(pixels(im)) == {cp.BG, cp.INK}


def test_luminance_threshold():
    assert cp._ink("#000000") == (0, 0, 0)
    assert cp._ink("#ff0000") == (255, 0, 0)      # 0.21
    assert cp._ink("#00ff00") == cp.INK            # 0.72: too light on white
    assert cp._ink("#00ffff") == cp.INK
    assert cp._ink("#808080") == (128, 128, 128)  # 0.22
    assert cp._ink("#c8c8c8") == (200, 200, 200)  # 0.58: just dark enough
    assert cp._ink("#d0d0d0") == cp.INK            # 0.63: too light
    assert cp._luminance((255, 255, 255)) == pytest.approx(1.0)
    assert cp._luminance((0, 0, 0)) == 0.0


def test_object_without_lines_draws_its_bbox():
    d = dr(ob("box", [], bbox=(0, 0, 0, 100, 50, 3)))
    im = img(cp.render_drawing(d, 400))
    assert im.size == (400, 200)
    x0, y0, x1, y1 = Image.eval(im.convert("L"), lambda v: 255 - v).getbbox()
    assert x1 - x0 > 250 and y1 - y0 > 120         # the whole 100 x 50 box, 2:1
    assert set(pixels(im, (x0 + 2, y0 + 2, x1 - 2, y1 - 2))) == {cp.BG}  # an outline, not filled
    assert count(im, cp.INK) > 2 * (x1 - x0)


def test_single_points_and_a_zero_size_frame():
    d = dr(ob("p", [[(5, 5)]]))
    im = img(cp.render_drawing(d, 300))
    assert im.size == (300, 300)                  # squared around the point
    assert count(im, cp.INK) == 1


def test_nothing_to_draw():
    for d in (dr(), dr(Obj("x", "text", "L", "", "s", None, [])), None):
        with pytest.raises(CompareError) as e:
            cp.render_drawing(d)
        assert str(e.value) == cp.NOTHING == "There's nothing to draw in this drawing."


def test_size_rules():
    wide = dr(ob("a", [rect(0, 0, 1000, 10)]))
    tall = dr(ob("a", [rect(0, 0, 10, 300)]))
    assert img(cp.render_drawing(wide)).size == (800, 200)       # default 800, short side >= 200
    assert img(cp.render_drawing(wide, 5000)).size == (3000, 200)
    assert img(cp.render_drawing(wide, 10)).size == (200, 200)
    assert img(cp.render_drawing(tall, "600")).size == (200, 600)
    sq = dr(ob("a", [rect(0, 0, 300, 200)]))
    assert img(cp.render_drawing(sq, 900)).size == (900, 600)
    with pytest.raises(CompareError):
        cp.render_drawing(sq, "big")


# ------------------------------------------------------------------ real drawings in a project

def dxf_bytes(tmp: Path, lines, layer_colour: int | None = None) -> bytes:
    doc = ezdxf.new()
    if layer_colour is not None:
        doc.layers.add("A-WALL", color=layer_colour)
    msp = doc.modelspace()
    for a, b in lines:
        msp.add_line(a, b, dxfattribs={"layer": "A-WALL" if layer_colour is not None else "0"})
    p = tmp / f"d{uuid.uuid4().hex}.dxf"
    doc.saveas(str(p))
    return p.read_bytes()


def rhino_bytes(tmp: Path) -> bytes:
    r3 = pytest.importorskip("rhino3dm")
    f = r3.File3dm()
    f.Objects.AddLine(r3.Point3d(0, 0, 0), r3.Point3d(300, 0, 0))
    f.Objects.AddLine(r3.Point3d(0, 0, 0), r3.Point3d(0, 100, 0))
    p = tmp / f"r{uuid.uuid4().hex}.3dm"
    f.Write(str(p), 7)
    return p.read_bytes()


class Apps:
    """Fake apps: which documents are open and active, and what a capture returns. By default
    open_documents fails, to show drawing pictures need no app at all."""

    def __init__(self, monkeypatch, root: Path, tmp: Path):
        self.root, self.tmp = root, tmp
        self.docs = None
        self.calls: list[tuple] = []
        monkeypatch.setattr(apps_sync, "open_documents", self.open_documents)
        monkeypatch.setattr(autocad, "IS_WIN", True)
        monkeypatch.setattr(autocad, "info", lambda: self.info("autocad"))
        monkeypatch.setattr(autocad, "capture", self.autocad_capture)
        monkeypatch.setattr(adobe, "info", self.info)
        monkeypatch.setattr(adobe, "capture", lambda app, which="", size=0: (self.shot(app), {}))
        monkeypatch.setattr(rhino, "call", self.rhino_call)

    def open(self, app, rel):
        self.docs = (self.docs or []) + [{"app": app, "path": rel, "unsaved": False}]

    def open_documents(self, root):
        self.calls.append(("open_documents",))
        if self.docs is None:
            raise RuntimeError("no apps here")
        return {"documents": self.docs, "skipped": []}

    def info(self, app):
        self.calls.append(("info", app))
        docs = [d for d in self.docs or [] if d["app"] == app]
        return {"path": str(self.root / docs[-1]["path"]) if docs else ""}

    def shot(self, app):
        self.calls.append(("capture", app))
        return png(10, 6)

    def autocad_capture(self, zoom_extents=False):
        assert zoom_extents is False                 # the view is never changed
        return self.shot("autocad")

    def rhino_call(self, op, timeout=0, **kw):
        if op == "info":
            return self.info("rhino")
        p = self.tmp / f"rh-{len(self.calls)}.png"
        p.write_bytes(self.shot("rhino"))
        return {"path": str(p)}


@pytest.fixture
def proj(tmp_path, monkeypatch):
    monkeypatch.setattr(util, "HOME", tmp_path / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_READ_ONLY", raising=False)
    d = tmp_path / "וילה"
    d.mkdir()
    (d / "notes.txt").write_text("v1", encoding="utf-8")
    project.init(str(d), "Villa")
    project.commit(str(d), "first")
    return d


@pytest.fixture
def apps(monkeypatch, proj, tmp_path):
    return Apps(monkeypatch, proj, tmp_path)


def index_of(proj: Path, cid: str) -> list[dict]:
    return json.loads((proj / ".archgit" / "pictures" / cid / "index.json").read_text(encoding="utf-8"))


def test_dxf_and_rhino_are_drawn_from_the_version_without_any_app(proj, apps, tmp_path):
    (proj / "plan.dxf").write_bytes(dxf_bytes(tmp_path, [((0, 0), (400, 0)), ((0, 0), (0, 100))]))
    (proj / "model.3dm").write_bytes(rhino_bytes(tmp_path))
    c = project.commit(str(proj), "plan and model")
    r = vp.capture_for_version(str(proj), c["id"], ["plan.dxf", "model.3dm", "notes.txt"])
    assert r["pictures"] == [{"file": "model.3dm", "app": "rhino"}, {"file": "plan.dxf", "app": "autocad"}]
    # notes.txt isn't a drawing: the app fallback was asked (and failed here)
    assert [s["file"] for s in r["skipped"]] == ["notes.txt"]
    assert ("capture", "autocad") not in apps.calls and ("capture", "rhino") not in apps.calls
    idx = {e["file"]: e for e in index_of(proj, c["id"])}
    assert {e["source"] for e in idx.values()} == {"drawing"}
    for p in vp.pictures(str(proj), c["id"]):
        assert p["source"] == "drawing"
        im = img(Path(p["png"]).read_bytes())
        assert max(im.size) == vp.PICTURE_SIZE and im.size == (p["width"], p["height"])
        assert count(im, cp.INK) > 300           # the lines, dark on white
        assert count(im, cp.BG) > 0.9 * im.size[0] * im.size[1]
    assert project.status(str(proj))["clean"]


def test_no_app_is_asked_when_every_file_is_a_readable_drawing(proj, apps, tmp_path):
    (proj / "plan.dxf").write_bytes(dxf_bytes(tmp_path, [((0, 0), (10, 5))]))
    c = project.commit(str(proj), "plan")
    r = vp.capture_for_version(str(proj), c["id"], ["plan.dxf"])
    assert r == {"pictures": [{"file": "plan.dxf", "app": "autocad"}], "skipped": []}
    assert apps.calls == []


def test_the_picture_shows_that_version_not_the_disk(proj, apps, tmp_path):
    (proj / "plan.dxf").write_bytes(dxf_bytes(tmp_path, [((0, 0), (400, 0)), ((0, 100), (400, 100))]))
    c1 = project.commit(str(proj), "wide")
    (proj / "plan.dxf").write_bytes(dxf_bytes(tmp_path, [((0, 0), (0, 400)), ((100, 0), (100, 400))]))
    project.commit(str(proj), "tall")
    vp.capture_for_version(str(proj), c1["id"], ["plan.dxf"])
    p = vp.pictures(str(proj), c1["id"])[0]
    assert p["width"] > p["height"]


def test_white_layer_in_a_real_dxf_is_drawn_in_ink_red_kept(proj, apps, tmp_path):
    (proj / "plan.dxf").write_bytes(dxf_bytes(tmp_path, [((0, 0), (400, 0))], layer_colour=7))
    (proj / "red.dxf").write_bytes(dxf_bytes(tmp_path, [((0, 0), (400, 0))], layer_colour=1))
    c = project.commit(str(proj), "x")
    vp.capture_for_version(str(proj), c["id"], ["plan.dxf", "red.dxf"])
    im = img(vp.picture_bytes(str(proj), c["id"], "plan.dxf"))
    assert count(im, cp.INK) > 300 and count(im, (255, 255, 255)) == count(im, cp.BG)
    im = img(vp.picture_bytes(str(proj), c["id"], "red.dxf"))
    assert count(im, (255, 0, 0)) > 300


def test_dwg_with_its_hidden_copy_is_drawn_from_the_copy(proj, apps, tmp_path):
    (proj / "plan.dwg").write_bytes(b"AC1032 fake dwg bytes")
    c = project.commit(str(proj), "dwg")
    sha = project.files_at(str(proj), c["id"])["files"]["plan.dwg"]
    dwg_copies._store(str(proj), sha, dxf_bytes(tmp_path, [((0, 0), (300, 0)), ((0, 0), (0, 200))]))
    r = vp.capture_for_version(str(proj), c["id"], ["plan.dwg"])
    assert r == {"pictures": [{"file": "plan.dwg", "app": "autocad"}], "skipped": []}
    assert index_of(proj, c["id"])[0]["source"] == "drawing"
    assert apps.calls == []


def test_dwg_without_a_copy_falls_back_to_autocad(proj, apps):
    (proj / "plan.dwg").write_bytes(b"AC1032 fake dwg bytes")
    c = project.commit(str(proj), "dwg")
    apps.open("autocad", "plan.dwg")
    r = vp.capture_for_version(str(proj), c["id"], ["plan.dwg"])
    assert r == {"pictures": [{"file": "plan.dwg", "app": "autocad"}], "skipped": []}
    assert index_of(proj, c["id"])[0]["source"] == "app"
    assert ("capture", "autocad") in apps.calls


def test_unreadable_or_empty_drawings_and_other_kinds_fall_back_to_the_app(proj, apps, tmp_path):
    (proj / "broken.dxf").write_bytes(b"this is no dxf")
    (proj / "empty.dxf").write_bytes(dxf_bytes(tmp_path, []))
    (proj / "board.ai").write_bytes(b"ai")
    c = project.commit(str(proj), "x")
    apps.open("autocad", "broken.dxf")
    apps.open("illustrator", "board.ai")
    r = vp.capture_for_version(str(proj), c["id"], ["broken.dxf", "empty.dxf", "board.ai"])
    assert sorted((p["file"], p["app"]) for p in r["pictures"]) == [("board.ai", "illustrator"),
                                                                    ("broken.dxf", "autocad")]
    assert r["skipped"] == [{"file": "empty.dxf", "reason": "not open in an app"}]
    assert {e["source"] for e in index_of(proj, c["id"])} == {"app"}


def test_several_changed_drawings_give_several_pictures_hebrew_names(proj, apps, tmp_path):
    (proj / "שרטוטים").mkdir()
    names = ["שרטוטים/תוכנית קומה א.dxf", "שרטוטים/חזית.dxf", "מודל.3dm"]
    for i, n in enumerate(names[:2]):
        (proj / n).write_bytes(dxf_bytes(tmp_path, [((0, 0), (100 + i * 50, 30))]))
    (proj / names[2]).write_bytes(rhino_bytes(tmp_path))
    c = project.commit(str(proj), "שלושה שרטוטים")
    r = vp.capture_for_version(str(proj), c["id"], names)
    assert sorted(p["file"] for p in r["pictures"]) == sorted(names) and r["skipped"] == []
    pics = vp.pictures(str(proj), c["id"])
    assert len({p["png"] for p in pics}) == 3
    for n in names:
        assert img(vp.picture_bytes(str(proj), c["id"], n)).size[0] > 0
        assert img(vp.picture_bytes(str(proj), c["id"], str(proj / n))).size[0] > 0
    # again for the same version: replaced, never duplicated
    vp.capture_for_version(str(proj), c["id"], names[:1])
    assert len(vp.pictures(str(proj), c["id"])) == 3


def test_a_drawing_picture_that_cant_be_stored_is_skipped(proj, apps, tmp_path, monkeypatch):
    (proj / "plan.dxf").write_bytes(dxf_bytes(tmp_path, [((0, 0), (10, 5))]))
    c = project.commit(str(proj), "plan")

    def no_disk(path, data):
        raise OSError("disk full")
    monkeypatch.setattr(vp, "_write", no_disk)
    r = vp.capture_for_version(str(proj), c["id"], ["plan.dxf"])
    assert r == {"pictures": [], "skipped": [
        {"file": "plan.dxf", "reason": "the picture couldn't be stored: disk full"}]}


def test_old_index_entries_without_source_read_as_app(proj, apps, tmp_path):
    folder = proj / ".archgit" / "pictures" / ("a" * 40)
    folder.mkdir(parents=True)
    (folder / "1.png").write_bytes(png(4, 3))
    (folder / "index.json").write_text(json.dumps(
        [{"file": "x.dwg", "app": "autocad", "png": "1.png", "width": 4, "height": 3}]))
    assert vp.stored(str(proj), "a" * 40)[0]["source"] == "app"


def test_project_picture_tool_returns_a_drawing_picture(proj, apps, tmp_path):
    (proj / "plan.dxf").write_bytes(dxf_bytes(tmp_path, [((0, 0), (10, 5))]))
    c = project.commit(str(proj), "plan")
    vp.capture_for_version(str(proj), c["id"], ["plan.dxf"])
    fn = getattr(server.project_picture, "fn", server.project_picture)
    out = fn(str(proj), c["short"], "plan.dxf")
    assert out.data == vp.picture_bytes(str(proj), c["id"], "plan.dxf")


# ------------------------------------------------------------------ the AutoCAD fallback on a Mac

class MacAcad:
    """Fake AutoCAD for Mac in live mode: runs the job's PNGOUT by writing a PNG to its path."""

    def __init__(self, monkeypatch, folder: Path):
        self.codes: list[str] = []
        self.result = 1
        self.write = True
        monkeypatch.setattr(autocad, "IS_WIN", False)
        monkeypatch.setattr(autocad.mac, "is_live", lambda: True)
        monkeypatch.setattr(autocad.mac, "folder", lambda: folder)
        monkeypatch.setattr(autocad, "run_lisp", self.run_lisp)

        def no_screenshots(*a, **k):
            raise AssertionError("never a picture of the AutoCAD window")
        monkeypatch.setattr(autocad, "capture", no_screenshots)
        monkeypatch.setattr(autocad.mac, "capture", no_screenshots)

    def run_lisp(self, code, timeout=60):
        self.codes.append(code)
        out = re.search(r'"_\.PNGOUT" "([^"]+)" ""', code).group(1)
        if self.write and self.result == 1:
            Path(out).write_bytes(png(30, 20))
        return {"result": self.result}


@pytest.fixture
def mac(monkeypatch, tmp_path):
    folder = tmp_path / "acad"
    folder.mkdir()
    return MacAcad(monkeypatch, folder), folder


def test_mac_fallback_exports_the_drawing_area_only(proj, apps, mac):
    m, folder = mac
    (proj / "תוכנית.dwg").write_bytes(b"AC1032 dwg")
    c = project.commit(str(proj), "dwg")
    apps.open("autocad", "תוכנית.dwg")
    r = vp.capture_for_version(str(proj), c["id"], ["תוכנית.dwg"])
    assert r == {"pictures": [{"file": "תוכנית.dwg", "app": "autocad"}], "skipped": []}
    assert vp.picture_bytes(str(proj), c["id"], "תוכנית.dwg") == png(30, 20)
    assert index_of(proj, c["id"])[0]["source"] == "app"
    code = m.codes[0]
    # plain AutoLISP: PNGOUT only when this AutoCAD has it, the view and drawing left alone
    assert '(getcname "_PNGOUT")' in code and "acad-push-dbmod" in code and "acad-pop-dbmod" in code
    for word in ("ZOOM", "VIEW", "PAN", "vla-", "vlax-", "SAVE", "screencapture"):
        assert word.upper() not in code.upper().replace("FILEDIA", ""), word
    assert not list(folder.iterdir())             # the temp picture was taken away


def test_mac_fallback_without_pngout_gives_no_picture(proj, apps, mac):
    m, folder = mac
    m.result = 0
    (proj / "plan.dwg").write_bytes(b"AC1032 dwg")
    c = project.commit(str(proj), "dwg")
    apps.open("autocad", "plan.dwg")
    r = vp.capture_for_version(str(proj), c["id"], ["plan.dwg"])
    assert r["pictures"] == []
    assert r["skipped"] == [{"file": "plan.dwg", "reason": "AutoCAD couldn't take the picture: this "
                             "AutoCAD can't export a picture of the drawing only"}]
    assert vp.pictures(str(proj), c["id"]) == []


def test_mac_fallback_when_no_file_was_written(proj, apps, mac):
    m, _ = mac
    m.write = False
    (proj / "plan.dwg").write_bytes(b"AC1032 dwg")
    c = project.commit(str(proj), "dwg")
    apps.open("autocad", "plan.dwg")
    r = vp.capture_for_version(str(proj), c["id"], ["plan.dwg"])
    assert r["skipped"][0]["reason"] == "AutoCAD couldn't take the picture: AutoCAD didn't write the picture"


# ------------------------------------------------------------------ project_save order

def test_project_save_makes_dwg_copies_before_the_pictures(proj, monkeypatch):
    order = []
    monkeypatch.setattr(server.apps_sync, "save_documents",
                        lambda root, files=None: {"saved": [], "failed": [], "skipped": []})
    monkeypatch.setattr(server.dwg_copies, "make_copies",
                        lambda root, files: order.append(("copies", files)) or {"made": files, "skipped": []})
    monkeypatch.setattr(server.version_pictures, "capture_for_version",
                        lambda root, cid, files: order.append(("pictures", files)) or {"pictures": [], "skipped": []})
    (proj / "plan.dwg").write_bytes(b"AC1032 dwg")
    fn = getattr(server.project_save, "fn", server.project_save)
    out = fn(str(proj), "קיר הוזז")
    assert order == [("copies", ["plan.dwg"]), ("pictures", ["plan.dwg"])]
    assert out["dwg_copies"] == {"made": ["plan.dwg"], "skipped": []}
