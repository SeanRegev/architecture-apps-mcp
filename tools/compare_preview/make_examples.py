"""Make example pictures of compare_picture (Phase 4) from a hand-made small floor plan.

Run from the repo root:
  uv run --no-project --with ./server python tools/compare_preview/make_examples.py
Writes small_change.png, whole_drawing.png, pilot_case.png, pixel_diff.png and drawing_only.png
(Phase 6a: the picture saved with a version, render_drawing) next to this script.
"""
from __future__ import annotations

import math
from pathlib import Path

from arch_apps_mcp import compare_picture as cp
from arch_apps_mcp.drawing_compare import Drawing, Layer, Obj

HERE = Path(__file__).resolve().parent


def obj(oid, lines, layer="A-WALL", typ="polyline", shape=None):
    pts = [p for line in lines for p in line]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    bbox = (min(xs), min(ys), 0.0, max(xs), max(ys), 0.0)
    return Obj(oid, typ, layer, "", shape or f"{oid}:{lines}", bbox, lines)


def rect(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]


def stair(x0, y0, steps=10, w=120, run=28):
    lines = [rect(x0, y0, x0 + w, y0 + steps * run)]
    lines += [[(x0, y0 + i * run), (x0 + w, y0 + i * run)] for i in range(1, steps)]
    return lines


def door(x, y, r=90):
    arc = [(x + r * math.cos(math.radians(a)), y + r * math.sin(math.radians(a)))
           for a in range(0, 91, 3)]
    return [[(x, y), (x, y + r)], arc]


def plan(version: int) -> Drawing:
    o = {}
    # outer walls (two lines each side) and inner walls, in cm
    o["w1"] = obj("w1", [rect(0, 0, 1200, 800), rect(20, 20, 1180, 780)])
    o["w2"] = obj("w2", [[(600, 20), (600, 500)], [(615, 20), (615, 500)]])
    o["w3"] = obj("w3", [[(20, 450), (450, 450)], [(20, 465), (450, 465)]])
    o["d1"] = obj("d1", door(615, 520), layer="A-DOOR", typ="arc")
    o["d2"] = obj("d2", door(460, 465), layer="A-DOOR", typ="arc")
    o["win2"] = obj("win2", [rect(200, 0, 380, 20)], layer="A-GLAZ")
    o["win3"] = obj("win3", [rect(1180, 300, 1200, 480)], layer="A-GLAZ")
    o["t1"] = obj("t1", [[(895, 395), (905, 405)], [(895, 405), (905, 395)]], layer="A-TEXT",
                  typ="text")
    if version == 1:
        o["s1"] = obj("s1", stair(800, 60), layer="A-STAIR", shape="stair")
        o["win1"] = obj("win1", [rect(800, 780, 1000, 800)], layer="A-GLAZ")
    else:
        o["s1"] = obj("s1", stair(840, 60), layer="A-STAIR", shape="stair-moved")
        o["w4"] = obj("w4", [[(615, 300), (1180, 300)], [(615, 315), (1180, 315)]])
    return Drawing("dxf", "cm", o, {})


def status(old: Drawing, new: Drawing) -> dict:
    st = {}
    for k in set(old.objects) | set(new.objects):
        a, b = old.objects.get(k), new.objects.get(k)
        st[k] = ("added" if a is None else "removed" if b is None
                 else "unchanged" if a.shape == b.shape
                 else "moved" if b.shape.endswith("-moved") else "changed")
    return st


def small_change() -> tuple[Drawing, Drawing]:
    """Only one door moves 30 cm along its wall: "auto" zooms in on it."""
    old = plan(1)
    new = plan(1)
    new.objects["d2"] = obj("d2", door(490, 465), layer="A-DOOR", typ="arc", shape="d2-moved")
    return old, new


def pilot_case() -> tuple[Drawing, Drawing]:
    """The pilot Mac finding ("everything is green, quite unclear"): the outer wall polyline,
    the stair outline and a text changed in place, and 3 lines were added."""
    old = plan(1)
    new = plan(1)
    # outer wall: a bay pushed out on the right side (same object, changed in place)
    new.objects["w1"] = obj("w1", [
        [(0, 0), (1200, 0), (1200, 250), (1320, 250), (1320, 550), (1200, 550), (1200, 800),
         (0, 800), (0, 0)],
        [(20, 20), (1180, 20), (1180, 780), (20, 780), (20, 20)]], shape="w1-changed")
    new.objects["s1"] = obj("s1", stair(800, 60, steps=11), layer="A-STAIR",
                            shape="stair-changed")
    new.objects["t1"] = obj("t1", [[(895, 395), (925, 405)], [(895, 405), (925, 395)]],
                            layer="A-TEXT", typ="text", shape="t1-changed")
    for i, y in enumerate((120, 220, 320)):
        new.objects[f"n{i}"] = obj(f"n{i}", [[(80, y), (520, y)]], layer="A-FURN")
    return old, new


def drawing_only() -> bytes:
    """Phase 6a: the picture saved with a version - only the drawing, no app window. Layers in
    AutoCAD's usual colours: white walls, yellow text and cyan glass draw in INK (they wouldn't
    read on white); red doors and a blue stair keep their colour."""
    d = plan(2)
    colours = {"A-WALL": "#ffffff", "A-DOOR": "#ff0000", "A-GLAZ": "#00ffff", "A-STAIR": "#0000ff",
               "A-TEXT": "#ffff00"}
    d.layers = {n: Layer(n, n, c, True, False) for n, c in colours.items()}
    return cp.render_drawing(d, 800)


def main() -> None:
    (HERE / "drawing_only.png").write_bytes(drawing_only())

    old, new = plan(1), plan(2)
    whole = cp.render(old, new, status(old, new), size=1200, zoom="auto")
    (HERE / "whole_drawing.png").write_bytes(whole)

    a, b = small_change()
    (HERE / "small_change.png").write_bytes(cp.render(a, b, status(a, b), 1200, "auto"))

    a, b = pilot_case()
    (HERE / "pilot_case.png").write_bytes(cp.render(a, b, status(a, b), 1200, "auto"))

    before = cp.render(old, old, {}, size=600, zoom="all")
    after = cp.render(new, new, {}, size=600, zoom="all")
    (HERE / "pixel_diff.png").write_bytes(cp.pixel_diff(before, after, size=600))
    print("written to", HERE)


if __name__ == "__main__":
    main()
