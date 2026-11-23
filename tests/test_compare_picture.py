"""Tests for the drawing-compare picture (compare_picture.py): real pixels from hand-made
drawings, and picture() on a real temporary project with drawing_compare faked."""
from __future__ import annotations

import builtins
import io
import json
from pathlib import Path

import pytest
from PIL import Image

from arch_apps_mcp import compare_picture as cp
from arch_apps_mcp import drawing_compare as dc
from arch_apps_mcp import project
from arch_apps_mcp import version_pictures as vp
from arch_apps_mcp.drawing_compare import CompareError, Drawing, Obj


# ------------------------------------------------------------------ helpers

def ob(oid, lines=None, bbox=None, shape="s"):
    lines = lines or []
    if bbox is None and lines:
        xs = [p[0] for line in lines for p in line]
        ys = [p[1] for line in lines for p in line]
        bbox = (min(xs), min(ys), 0.0, max(xs), max(ys), 0.0)
    return Obj(oid, "line", "L", "", shape, bbox, lines)


def dr(*objs):
    return Drawing("dxf", "cm", {o.id: o for o in objs}, {})


def img(data: bytes) -> Image.Image:
    im = Image.open(io.BytesIO(data))
    assert im.format == "PNG"
    return im.convert("RGB")


def _pixels(im, box):
    region = im.crop(box) if box else im
    return list(region.get_flattened_data())


def colours(im, box=None):
    return set(_pixels(im, box))


def count(im, colour, box=None):
    return _pixels(im, box).count(colour)


def border_free(im):
    w, h = im.size
    m = cp.MARGIN
    for box in ((0, 0, w, m), (0, h - m, w, h), (0, 0, m, h), (w - m, 0, w, h)):
        assert colours(im, box) == {cp.BG}, box


# ------------------------------------------------------------------ render: colours

def test_added_line_is_green_solid():
    old = dr(ob("a", [[(0, 0), (100, 0)]]))
    new = dr(ob("a", [[(0, 0), (100, 0)]]), ob("b", [[(0, 100), (100, 100)]]))
    im = img(cp.render(old, new, {"a": "unchanged", "b": "added"}, size=400, zoom="all"))
    assert im.size == (400, 400)
    # the added line is at the top (high y), drawn solid ADD along its whole length
    row = [y for y in range(im.size[1]) if count(im, cp.ADD, (0, y, im.size[0], y + 1)) > 200]
    assert row and max(row) < im.size[1] / 2
    y = row[0]
    xs = [x for x in range(im.size[0]) if im.getpixel((x, y)) == cp.ADD]
    assert max(xs) - min(xs) + 1 == len(xs)          # no gaps: solid
    # the unchanged line is grey at the bottom
    assert count(im, cp.UNCHANGED, (0, im.size[1] // 2, im.size[0], im.size[1])) > 200
    border_free(im)


def test_removed_line_is_red_dashed_and_long_gets_no_halo():
    old = dr(ob("a", [[(0, 0), (100, 0)]]), ob("r", [[(0, 100), (100, 100)]]))
    new = dr(ob("a", [[(0, 0), (100, 0)]]))
    im = img(cp.render(old, new, {"r": "removed"}, size=400, zoom="all"))
    rows = [y for y in range(im.size[1]) if count(im, cp.DEL, (0, y, im.size[0], y + 1)) > 50]
    assert rows and max(rows) < im.size[1] / 2
    y = rows[0]
    run = [im.getpixel((x, y)) == cp.DEL for x in range(cp.MARGIN, im.size[0] - cp.MARGIN)]
    # dashed: there are gaps between red runs, each run about DASH px
    starts = [i for i in range(1, len(run)) if run[i] and not run[i - 1]]
    assert len(starts) > 10
    period = (starts[-1] - starts[0]) / (len(starts) - 1)
    assert abs(period - 2 * cp.DASH) < 1.5
    # the line is as wide as the drawing: no halo, the gaps stay plain BG
    gaps = {im.getpixel((x, y)) for x in range(150, 250) if not run[x - cp.MARGIN]}
    assert gaps == {cp.BG}
    assert set(colours(im)) <= {cp.BG, cp.DEL, cp.UNCHANGED} | _aa(cp.DEL) | _aa(cp.UNCHANGED)


def _aa(colour):
    """Shades between BG and a colour (anti-aliased curve joints): allowed, not halo."""
    return {tuple(round(c + (255 - c) * k / 20) for c in colour) for k in range(21)}


def _blend(halo):
    a = halo[3] / 255
    return tuple(round(c * a + 255 * (1 - a)) for c in halo[:3])


def _near(c, want, tol=4):
    return all(abs(x - y) <= tol for x, y in zip(c, want))


def test_small_removed_object_gets_red_halo():
    frame = ob("f", [[(0, 0), (1000, 0), (1000, 1000), (0, 1000), (0, 0)]])
    r = ob("r", [[(400, 500), (500, 500)]])           # 10% wide: small
    im = img(cp.render(dr(frame, r), dr(frame), {"r": "removed"}, size=600, zoom="all"))
    ys = [y for _, y in _where(im, cp.DEL)]
    xs = sorted(x for x, _ in _where(im, cp.DEL))
    assert _near(im.getpixel((xs[len(xs) // 2], min(ys) - 3)), _blend(cp.HALO_DEL))


def _where(im, colour):
    w = im.size[0]
    data = list(im.get_flattened_data())
    return [(i % w, i // w) for i, c in enumerate(data) if c == colour]


def _halo_rule_case(w, h, st="added"):
    """A w x h rectangle (drawing units) inside a 1000 x 1000 frame; True if it got a halo."""
    frame = ob("f", [[(0, 0), (1000, 0), (1000, 1000), (0, 1000), (0, 0)]])
    box = ob("b", [[(100, 100), (100 + w, 100), (100 + w, 100 + h), (100, 100 + h),
                    (100, 100)]])
    old = dr(frame, ob("b", [[(100, 100), (101, 100)]], shape="old")) if st != "added" \
        else dr(frame)
    im = img(cp.render(old, dr(frame, box), {"b": st}, size=600, zoom="all"))
    halo = _blend({"added": cp.HALO_ADD, "moved": cp.HALO_ADD, "changed": cp.HALO_CHG}[st])
    return any(_near(c, halo, 3) for c in colours(im))


def test_halo_only_for_objects_small_in_width_and_height():
    assert _halo_rule_case(100, 100)          # 10% x 10%: halo
    assert not _halo_rule_case(500, 50)       # wide: none
    assert not _halo_rule_case(50, 500)       # tall: none
    assert not _halo_rule_case(500, 500)
    # the limit is 15% of the drawing area (inside MARGIN, the frame maps to it less _PAD)
    assert _halo_rule_case(140, 140)
    assert not _halo_rule_case(160, 140)


def test_changed_in_place_is_orange_over_red_dashed_with_orange_halo():
    frame = ob("f", [[(0, 0), (1000, 0), (1000, 1000), (0, 1000), (0, 0)]])
    o = ob("t", [[(400, 500), (500, 500)]], shape="1")
    n = ob("t", [[(400, 500), (500, 520)]], shape="2")      # one end changed
    im = img(cp.render(dr(frame, o), dr(frame, n), {"t": "changed"}, size=600, zoom="all"))
    assert count(im, cp.CHANGED) > 50
    assert count(im, cp.ADD) == 0
    assert count(im, cp.DEL) > 10                           # old line still shows where it differs
    # its halo is orange-tinted, not green
    assert any(_near(c, _blend(cp.HALO_CHG), 3) for c in colours(im))
    assert not any(_near(c, _blend(cp.HALO_ADD), 3) for c in colours(im))
    # same lines changed in place (e.g. only a property): orange covers the red completely
    same = ob("t", [[(400, 500), (500, 500)]], shape="2")
    im = img(cp.render(dr(frame, o), dr(frame, same), {"t": "changed"}, size=600, zoom="all"))
    assert count(im, cp.DEL) == 0 and count(im, cp.CHANGED) > 80


def test_moved_stays_green_and_orange_under_green():
    assert _halo_rule_case(100, 100, "moved")
    assert _halo_rule_case(100, 100, "changed")
    frame = ob("f", [[(0, 0), (1000, 0), (1000, 1000), (0, 1000), (0, 0)]])
    c = ob("c", [[(100, 500), (900, 500)]])
    a = ob("a", [[(100, 500), (900, 500)]])
    im = img(cp.render(dr(frame, ob("c", [[(100, 500), (900, 501)]], shape="o")),
                       dr(frame, c, a), {"c": "changed", "a": "added"}, size=600, zoom="all"))
    # an added line on top of a changed one: green wins
    assert count(im, cp.ADD) > 500 and count(im, cp.CHANGED) == 0


# ------------------------------------------------------------------ the pilot case

def pilot_plan():
    """A plan whose outer wall polyline, stair outline and a text changed in place, plus 3 added
    lines (the pilot Mac finding: "everything is green, quite unclear")."""
    def rect(x0, y0, x1, y1):
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]

    inner = ob("in", [[(600, 20), (600, 500)], [(20, 450), (450, 450)]], shape="in")
    old = dr(ob("wall", [rect(0, 0, 1200, 800)], shape="w1"),
             ob("stair", [rect(800, 60, 920, 340)], shape="s1"),
             ob("text", [[(895, 600), (935, 600)], [(895, 610), (935, 610)]], shape="t1"),
             inner)
    new = dr(ob("wall", [[(0, 0), (1200, 0), (1200, 500), (1300, 500), (1300, 800), (0, 800),
                          (0, 0)]], shape="w2"),
             ob("stair", [rect(800, 60, 920, 400)], shape="s2"),
             ob("text", [[(895, 600), (960, 600)], [(895, 610), (960, 610)]], shape="t2"),
             inner,
             ob("n1", [[(100, 700), (500, 700)]]),
             ob("n2", [[(100, 650), (500, 650)]]),
             ob("n3", [[(100, 600), (500, 600)]]))
    st = {"wall": "changed", "stair": "changed", "text": "changed", "in": "unchanged",
          "n1": "added", "n2": "added", "n3": "added"}
    return old, new, st


def _to_px(im, frame, x, y):
    """Drawing point -> image pixel, by the contract's mapping (frame into the area inside
    MARGIN, less _PAD)."""
    w, h = im.size
    iw, ih = w - 2 * cp.MARGIN, h - 2 * cp.MARGIN
    fw, fh = frame[2] - frame[0], frame[3] - frame[1]
    s = min((iw - 2 * cp._PAD) / fw, (ih - 2 * cp._PAD) / fh)
    ox = (iw - fw * s) / 2 - frame[0] * s
    oy = (ih - fh * s) / 2 + frame[3] * s
    return round(cp.MARGIN + ox + x * s), round(cp.MARGIN + oy - y * s)


def test_pilot_case_is_clear():
    old, new, st = pilot_plan()
    im = img(cp.render(old, new, st, size=1300, zoom="auto"))
    frame = (0, 0, 1300, 800)

    def P(x, y):
        return _to_px(im, frame, x, y)

    # the background stays white: inside the rooms, away from every line
    for x, y in ((300, 200), (1000, 200), (300, 530), (700, 700), (1100, 650), (1250, 650),
                 (450, 250)):
        assert im.getpixel(P(x, y)) == cp.BG, (x, y)
    # no green tint anywhere: the only greens are the added lines
    greenish = [c for c in colours(im) if c[1] > c[0] + 20 and c[1] > c[2] + 20]
    assert set(greenish) <= {cp.ADD} | _aa(cp.ADD)

    def near_colour(x, y, colour, r=2):
        cx, cy = P(x, y)
        return any(im.getpixel((cx + dx, cy + dy)) == colour
                   for dx in range(-r, r + 1) for dy in range(-r, r + 1))

    # added lines are green
    for y in (700, 650, 600):
        assert all(near_colour(x, y, cp.ADD) for x in (150, 300, 450))
    # changed objects are orange: the new wall bump, the stair top, the longer text
    assert near_colour(1300, 650, cp.CHANGED) and near_colour(1250, 500, cp.CHANGED)
    assert near_colour(0, 400, cp.CHANGED)                  # unchanged part of the wall too
    assert near_colour(860, 400, cp.CHANGED)
    assert near_colour(950, 600, cp.CHANGED)
    # the old lines are red dashed where they differ: the old right wall, the old stair top
    cx, _ = P(1200, 0)
    _, y0 = P(0, 780)
    _, y1 = P(0, 520)
    col = [im.getpixel((cx + dx, y)) == cp.DEL for y in range(y0, y1) for dx in (-1, 0, 1)]
    reds = [any(im.getpixel((cx + dx, y)) == cp.DEL for dx in (-1, 0, 1)) for y in range(y0, y1)]
    assert sum(col) > 20
    assert 0.3 < sum(reds) / len(reds) < 0.75                # dashed, not solid
    assert any(near_colour(x, 340, cp.DEL) for x in (820, 840, 860, 880, 900))
    # the small text gets an orange halo, the big wall and the stair none
    assert _near(im.getpixel(P(915, 605)), _blend(cp.HALO_CHG))
    assert im.getpixel(P(860, 200)) == cp.BG                 # inside the stair: no halo
    assert not any(_near(c, _blend(cp.HALO_ADD), 3) for c in colours(im))
    border_free(im)


def test_changed_shows_old_dashed_and_new_solid():
    old = dr(ob("c", [[(0, 0), (100, 0)]], shape="1"))
    new = dr(ob("c", [[(0, 100), (100, 100)]], shape="2"))
    im = img(cp.render(old, new, {"c": "moved"}, size=300, zoom="all"))
    top = (0, 0, 300, 150)
    bottom = (0, 150, 300, 300)
    assert count(im, cp.ADD, top) > 200 and count(im, cp.DEL, top) == 0
    assert count(im, cp.DEL, bottom) > 100 and count(im, cp.ADD, bottom) == 0


def test_tiny_change_gets_a_visible_halo():
    walls = ob("w", [[(0, 0), (1000, 0), (1000, 1000), (0, 1000), (0, 0)]])
    dot = ob("d", [[(500, 500), (500.1, 500)]])
    im = img(cp.render(dr(walls), dr(walls, dot), {"d": "added"}, size=600, zoom="all"))
    c = 300
    tinted = [(x, y) for x in range(c - 12, c + 13) for y in range(c - 12, c + 13)
              if im.getpixel((x, y)) not in (cp.BG, cp.ADD)]
    assert len(tinted) >= 100
    r, g, b = im.getpixel(tinted[0])
    assert g > r and g > b                          # greenish
    # halo alpha is light: the background is only tinted
    assert r > 200 and b > 200


def test_y_flip_high_y_near_top():
    o = ob("a", [[(0, 0), (1, 0)]])
    hi = ob("h", [[(0, 50), (10, 50)]])
    im = img(cp.render(dr(o, hi), dr(o, hi), {}, size=400, zoom="all"))
    ys = [y for y in range(im.size[1]) if count(im, cp.UNCHANGED, (0, y, im.size[0], y + 1))]
    assert min(ys) < 60 and max(ys) > im.size[1] - 60


def test_unknown_ids_count_as_unchanged_and_only_old_unchanged_drawn():
    old = dr(ob("gone", [[(0, 0), (100, 100)]]))
    new = dr(ob("a", [[(0, 100), (100, 0)]]))
    im = img(cp.render(old, new, {}, size=300, zoom="all"))
    assert cp.ADD not in colours(im) and cp.DEL not in colours(im)
    assert count(im, cp.UNCHANGED) > 300


def test_bbox_only_objects_drawn_as_rectangles():
    box = Obj("b", "mesh", "L", "", "s", (0, 0, 0, 100, 50, 0), [])
    im = img(cp.render(None, dr(box), {"b": "added"}, size=400, zoom="all"))
    assert im.size == (400, 200)
    # the outline: left and right edges are green columns, the middle is halo only
    mid_y = 100
    xs = [x for x in range(400) if im.getpixel((x, mid_y)) == cp.ADD]
    assert len(xs) == 4 and min(xs) < 100 and max(xs) > 300
    assert im.getpixel((200, mid_y)) != cp.ADD


def test_old_none_everything_added_new_none_everything_removed():
    d = dr(ob("a", [[(0, 0), (100, 100)]]))
    im = img(cp.render(None, d, {"a": "added"}, size=300))
    assert count(im, cp.ADD) > 100 and count(im, cp.DEL) == 0
    im = img(cp.render(d, None, {"a": "removed"}, size=300))
    assert count(im, cp.DEL) > 50 and count(im, cp.ADD) == 0


def test_points_and_single_point_lines():
    pts = [ob("p", [[(5, 5)]], bbox=(5, 5, 0, 5, 5, 0)),
           ob("q", [[(0, 0)]], bbox=(0, 0, 0, 0, 0, 0)),
           ob("r", [[(10, 10)]], bbox=(10, 10, 0, 10, 10, 0))]
    old = dr(pts[0], pts[1])
    new = dr(pts[0], pts[2])
    im = img(cp.render(old, new, {"q": "removed", "r": "added"}, size=300, zoom="all"))
    assert cp.ADD in colours(im) and cp.DEL in colours(im) and cp.UNCHANGED in colours(im)


def test_object_without_lines_or_bbox_is_skipped_but_others_drawn():
    empty = Obj("e", "text", "L", "", "s", None, [])
    a = ob("a", [[(0, 0), (10, 10)]])
    im = img(cp.render(dr(a, empty), dr(a), {"e": "removed"}, size=300))
    assert cp.DEL not in colours(im)


def test_lines_without_bbox_use_line_extent():
    a = Obj("a", "line", "L", "", "s", None, [[(0, 0), (200, 100)]])
    im = img(cp.render(None, dr(a), {"a": "added"}, size=400, zoom="all"))
    assert im.size == (400, 200) and count(im, cp.ADD) > 300


def test_nothing_to_draw():
    empty = Obj("e", "text", "L", "", "s", None, [])
    with pytest.raises(CompareError, match="nothing to draw"):
        cp.render(dr(empty), dr(empty), {})
    with pytest.raises(CompareError, match="nothing to draw"):
        cp.render(None, None, {})


def test_status_says_removed_but_object_only_new_and_added_only_old():
    a = ob("a", [[(0, 0), (10, 10)]])
    b = ob("b", [[(0, 10), (10, 0)]])
    im = img(cp.render(dr(b), dr(a), {"a": "removed", "b": "added"}, size=300))
    # "a" only in new but said removed: nothing; "b" only in old: drawn as removed
    assert cp.DEL in colours(im) and cp.ADD not in colours(im)


# ------------------------------------------------------------------ render: size and frame

@pytest.mark.parametrize("size,frame,expect", [
    (1200, (0, 0, 200, 100), (1200, 600)),
    (50, (0, 0, 200, 100), (200, 200)),            # clamped to 200, short side >= 200
    (9999, (0, 0, 100, 300), (1000, 3000)),        # clamped to 3000, tall
    (1000, (0, 0, 1000, 10), (1000, 200)),         # very wide: short side at least 200
    ("800", (0, 0, 100, 100), (800, 800)),
])
def test_image_size(size, frame, expect):
    x0, y0, x1, y1 = frame
    o = ob("a", [[(x0, y0), (x1, y1)]])
    im = img(cp.render(dr(o), dr(o), {}, size=size, zoom="all"))
    assert im.size == expect
    border_free(im)


def test_aspect_ratio_kept_for_drawing():
    sq = ob("s", [[(0, 0), (100, 0), (100, 100), (0, 100), (0, 0)]])
    wide = ob("w", [[(0, 0), (1000, 0)]], bbox=(0, 0, 0, 1000, 0, 0))
    im = img(cp.render(dr(sq, wide), dr(sq, wide), {}, size=1000, zoom="all"))
    assert im.size == (1000, 200)
    # the square stays square: count its grey columns and rows
    cols = [x for x in range(1000) if count(im, cp.UNCHANGED, (x, 0, x + 1, 140)) > 0]
    rows = [y for y in range(200) if count(im, cp.UNCHANGED, (0, y, 300, y + 1)) > 2]
    sq_cols = [x for x in cols if x < 300]
    assert abs((max(sq_cols) - min(sq_cols)) - (max(rows) - min(rows))) <= 2


def test_bad_zoom_and_size():
    o = ob("a", [[(0, 0), (1, 1)]])
    with pytest.raises(CompareError, match="zoom"):
        cp.render(dr(o), dr(o), {}, zoom="close")
    with pytest.raises(CompareError, match="size"):
        cp.render(dr(o), dr(o), {}, size="big")


def big_with_change(change_side: float):
    walls = ob("w", [[(0, 0), (1000, 0), (1000, 1000), (0, 1000), (0, 0)]])
    ch = ob("c", [[(400, 400), (400 + change_side, 400 + change_side)]])
    return dr(walls), dr(walls, ch), {"c": "added"}


def test_frame_auto_zooms_in_on_small_change():
    old, new, st = big_with_change(100)
    auto = img(cp.render(old, new, st, size=600))
    changes = img(cp.render(old, new, st, size=600, zoom="changes"))
    everything = img(cp.render(old, new, st, size=600, zoom="all"))
    assert auto.tobytes() == changes.tobytes()
    assert auto.tobytes() != everything.tobytes()
    # zoomed in: the green diagonal is long, the walls are out of view
    assert count(auto, cp.ADD) > 3 * count(everything, cp.ADD)
    assert cp.UNCHANGED not in colours(auto)
    border_free(auto)


def test_frame_auto_large_change_shows_all():
    old, new, st = big_with_change(600)
    auto = img(cp.render(old, new, st, size=600))
    everything = img(cp.render(old, new, st, size=600, zoom="all"))
    assert auto.tobytes() == everything.tobytes()
    zoomed = img(cp.render(old, new, st, size=600, zoom="changes"))
    assert zoomed.tobytes() != everything.tobytes()


def test_frame_no_change_means_all():
    old, new, _ = big_with_change(10)
    a = img(cp.render(old, new, {"c": "unchanged"}, size=300, zoom="changes"))
    b = img(cp.render(old, new, {"c": "unchanged"}, size=300, zoom="all"))
    assert a.tobytes() == b.tobytes()


def test_frame_rules_numbers():
    all_f = (0, 0, 1000, 1000)
    # changes: grown 25% each side
    assert cp._frame(all_f, (400, 400, 500, 500), "changes") == (375, 375, 525, 525)
    # at least 5% of the all frame
    assert cp._frame(all_f, (400, 400, 410, 410), "changes") == (380, 380, 430, 430)
    # auto: narrow AND low -> changes; wide or tall -> all
    assert cp._frame(all_f, (0, 0, 499, 499), "auto") != all_f
    assert cp._frame(all_f, (0, 0, 500, 10), "auto") == all_f
    assert cp._frame(all_f, (0, 0, 10, 600), "auto") == all_f
    assert cp._frame(all_f, None, "changes") == all_f
    assert cp._frame(all_f, (1, 1, 2, 2), "all") == all_f


def test_zero_size_frames():
    assert cp._square((5, 5, 5, 5)) == (4.5, 4.5, 5.5, 5.5)
    assert cp._square((0, 0, 10, 0)) == (0, -5, 10, 5)
    assert cp._square((0, 0, 0.2, 0)) == (-0.4, -0.5, 0.6, 0.5)
    # a single point drawing still renders, square
    p = ob("p", [[(3, 3)]], bbox=(3, 3, 0, 3, 3, 0))
    im = img(cp.render(dr(p), dr(p), {}, size=300))
    assert im.size == (300, 300)
    # a horizontal line drawing: square frame around it
    line = ob("l", [[(0, 0), (10, 0)]])
    im = img(cp.render(dr(line), dr(line), {}, size=300))
    assert im.size == (300, 300)


def test_zoomed_dashes_clipped_and_long_lines_fast():
    """A removed wall far longer than the view: only the visible part is dashed."""
    walls = ob("w", [[(0, 0), (1e6, 0), (1e6, 1e6), (0, 1e6), (0, 0)]])
    gone = ob("g", [[(-1e6, 500000), (3e6, 500001)], [(500000, 2e6), (500001, 2.1e6)]],
              bbox=(-1e6, 500000, 0, 3e6, 2.1e6, 0))
    tiny = ob("t", [[(500000, 500000), (500010, 500010)]])
    old = dr(walls, gone, tiny)
    new = dr(walls, tiny)
    st = {"g": "unchanged", "t": "removed"}
    st2 = {"g": "removed", "t": "removed"}
    im = img(cp.render(old, new, st, size=400, zoom="changes"))
    assert cp.DEL in colours(im)
    out = cp._dashes([(-1e9, 10.0), (1e9, 10.0)], (0.0, 0.0, 100.0, 100.0))
    assert 5 <= len(out) <= 12
    assert cp._dashes([(-10, -10), (-10, 200)], (0.0, 0.0, 100.0, 100.0)) == []
    im2 = img(cp.render(old, new, st2, size=400, zoom="all"))
    assert cp.DEL in colours(im2)


def test_dashes_continue_across_vertices_and_skip_zero_segments():
    pts = [(0.0, 0.0), (4.0, 0.0), (4.0, 0.0), (4.0, 8.0)]
    out = cp._dashes(pts, (-10.0, -10.0, 100.0, 100.0))
    # first dash runs 6 px: 4 along x then 2 up, as one piece through the corner
    assert out[0][0] == (0.0, 0.0) and out[0][-1] == pytest.approx((4.0, 2.0))
    assert len(out) == 1                            # 2..8 up would be off 6px: off until 12
    # a polyline that leaves the box and comes back starts a new piece
    out = cp._dashes([(0.0, 5.0), (0.0, -50.0), (3.0, 5.0), (8.0, 5.0)],
                     (0.0, 0.0, 10.0, 10.0))
    assert len(out) >= 2
    assert cp._clip(0, 0, 0, 10, 5, 0, 10, 10) is None      # parallel, outside
    assert cp._clip(0, 0, 10, 0, 20, -1, 30, 1) is None     # beyond the end
    assert cp._clip(10, 0, 0, 0, 20, -1, 30, 1) is None     # before the start


def test_many_points_render_quickly():
    import time
    lines = [[(i, j % 7) for j in range(100)] for i in range(3000)]  # 300 000 points
    old = dr(ob("a", lines, shape="1"))
    new = dr(ob("a", [[(x + 1, y) for x, y in line] for line in lines], shape="2"))
    t = time.perf_counter()
    cp.render(old, new, {"a": "changed"}, size=1200, zoom="all")
    assert time.perf_counter() - t < 20


# ------------------------------------------------------------------ pixel_diff

def picture_png(w, h, colour=(255, 255, 255), dot=None, fmt="PNG", mode="RGB"):
    im = Image.new(mode, (w, h), colour if mode == "RGB" else colour + (0,))
    if dot:
        for x in range(dot[0], dot[0] + 5):
            for y in range(dot[1], dot[1] + 5):
                im.putpixel((x, y), (0, 0, 0) if mode == "RGB" else (0, 0, 0, 255))
    buf = io.BytesIO()
    im.save(buf, fmt)
    return buf.getvalue()


def test_pixel_diff_same_size_three_panels():
    a = picture_png(100, 80, dot=(10, 10))
    b = picture_png(100, 80, dot=(60, 40))
    im = img(cp.pixel_diff(a, b, size=500))
    m = cp.MARGIN
    assert im.size == (3 * 100 + 4 * m, 80 + 2 * m)
    third = (2 * 100 + 3 * m, m, 3 * 100 + 3 * m, m + 80)
    reds = count(im, cp.DEL, third)
    assert reds >= 2 * 7 * 7 - 10                   # both dots, grown by 1 px
    # the changes panel is light: the new dot is blended towards white, not black
    assert im.getpixel((third[0] + 30, third[1] + 70)) == cp.BG
    # the first two panels are copies
    assert im.getpixel((m + 12, m + 12)) == (0, 0, 0)
    assert im.getpixel((2 * m + 100 + 62, m + 42)) == (0, 0, 0)


def test_pixel_diff_different_sizes_two_panels_and_scale_down_never_up():
    a = picture_png(100, 50)
    b = picture_png(1000, 2000, fmt="JPEG")
    im = img(cp.pixel_diff(a, b, size=400))
    m = cp.MARGIN
    assert im.size == (100 + 200 + 3 * m, 400 + 2 * m)
    assert cp.DEL not in colours(im)


def test_pixel_diff_long_side_limit():
    a = picture_png(5000, 300)
    im = img(cp.pixel_diff(a, a, size=200))
    assert im.size[0] <= 3 * 200 + 4 * cp.MARGIN
    assert cp.DEL not in colours(im)


def test_pixel_diff_transparent_pictures_on_white():
    a = picture_png(40, 40, mode="RGBA", colour=(0, 0, 0))
    im = img(cp.pixel_diff(a, a))
    assert colours(im) == {cp.BG}


@pytest.mark.parametrize("bad", [b"", b"not a picture", None, "x"])
def test_pixel_diff_bad_input(bad):
    good = picture_png(10, 10)
    with pytest.raises(CompareError, match="can't be opened"):
        cp.pixel_diff(good, bad)
    with pytest.raises(CompareError, match="can't be opened"):
        cp.pixel_diff(bad, good)


def test_pixel_diff_other_format_refused():
    gif = picture_png(10, 10, fmt="GIF")
    with pytest.raises(CompareError, match="can't be opened"):
        cp.pixel_diff(gif, gif)


def test_pillow_missing(monkeypatch):
    real = builtins.__import__

    def fake(name, *a, **k):
        if name == "PIL" or name.startswith("PIL."):
            raise ImportError(name)
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake)
    o = ob("a", [[(0, 0), (1, 1)]])
    with pytest.raises(CompareError) as e:
        cp.render(dr(o), dr(o), {})
    assert str(e.value) == dc.NOTE_NO_LIBRARY
    with pytest.raises(CompareError) as e:
        cp.pixel_diff(b"", b"")
    assert str(e.value) == dc.NOTE_NO_LIBRARY


# ------------------------------------------------------------------ picture()

@pytest.fixture
def proj(tmp_path):
    d = tmp_path / "villa"
    d.mkdir()
    (d / "plan.dxf").write_bytes(b"dxf-1")
    (d / "site.dwg").write_bytes(b"dwg-1")
    (d / "notes.txt").write_text("a")
    project.init(str(d), "Villa")
    project.commit(str(d), "first")
    return d


def commit_ids(d):
    return [e["id"] for e in project.log(str(d), limit=10)]


class FakePair:
    def __init__(self, monkeypatch, root, error=None):
        self.calls = []
        self.root = str(root)
        self.error = error
        a = ob("a", [[(0, 0), (100, 0)]])
        self.old = dr(a)
        self.new = dr(a, ob("b", [[(0, 100), (100, 100)]]))
        monkeypatch.setattr(dc, "pair", self.pair)
        monkeypatch.setattr(dc, "object_status",
                            lambda o, n: {"a": "unchanged", "b": "added"})

    def pair(self, path, old, new, file):
        self.calls.append((path, old, new, file))
        if self.error:
            raise CompareError(self.error)
        return self.old, self.new, {"root": self.root, "file": file, "kind": "dxf",
                                    "old": "abc", "new": "disk", "old_id": "x" * 40,
                                    "new_id": None, "old_sha": "s1", "new_sha": None}


def test_picture_objects_path_and_cache(proj, monkeypatch):
    fake = FakePair(monkeypatch, proj)
    data = cp.picture(str(proj), "HEAD", "", "plan.dxf", size=400)
    im = img(data)
    assert im.size == (400, 400) and cp.ADD in colours(im)
    assert fake.calls == [(str(proj), "HEAD", "", "plan.dxf")]
    cached = proj / ".archgit" / "compare" / "s1-none-auto-400.png"
    assert cached.read_bytes() == data

    def boom(*a, **k):
        raise AssertionError("rendered again")

    monkeypatch.setattr(cp, "render", boom)
    assert cp.picture(str(proj), "HEAD", "", "plan.dxf", size=400) == data
    # size is clamped before the cache name
    with pytest.raises(AssertionError):
        cp.picture(str(proj), "HEAD", "", "plan.dxf", size=5000, zoom="all")


def test_picture_cache_write_failure_ignored(proj, monkeypatch):
    FakePair(monkeypatch, proj)
    (proj / ".archgit" / "compare").write_text("not a folder")
    data = cp.picture(str(proj), "HEAD", "", "plan.dxf", size=300)
    assert img(data).size == (300, 300)
    assert not list((proj / ".archgit").glob("compare*.part"))


def test_picture_bad_zoom(proj, monkeypatch):
    FakePair(monkeypatch, proj)
    with pytest.raises(CompareError, match="zoom"):
        cp.picture(str(proj), file="plan.dxf", zoom="near")


def test_picture_choose_file(proj, monkeypatch):
    fake = FakePair(monkeypatch, proj)
    # nothing changed
    with pytest.raises(CompareError, match="No drawing changed"):
        cp.picture(str(proj))
    # only a non-drawing and one drawing changed -> that drawing
    (proj / "notes.txt").write_text("b")
    (proj / "plan.dxf").write_bytes(b"dxf-2")
    cp.picture(str(proj), size=200)
    assert fake.calls[-1][3] == "plan.dxf"
    # two drawings differ -> asks which
    (proj / "site.dwg").write_bytes(b"dwg-2")
    with pytest.raises(CompareError, match=r"2 drawings changed.*plan\.dxf, site\.dwg.*Which"):
        cp.picture(str(proj))


def test_picture_choose_file_lists_many(proj, monkeypatch):
    FakePair(monkeypatch, proj)
    for i in range(12):
        (proj / f"d{i:02}.DXF").write_bytes(b"x")
    with pytest.raises(CompareError, match="12 drawings changed.*and 2 more"):
        cp.picture(str(proj))


def store_picture(root: Path, cid: str, file: str, data: bytes):
    folder = root / ".archgit" / "pictures" / cid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "1.png").write_bytes(data)
    (folder / "index.json").write_text(json.dumps(
        [{"file": file, "app": "autocad", "png": "1.png", "width": 10, "height": 10}]))


def test_picture_fallback_uses_saved_pictures(proj, monkeypatch):
    (proj / "site.dwg").write_bytes(b"dwg-2")
    project.commit(str(proj), "second")
    new_id, old_id = commit_ids(proj)[:2]
    a = picture_png(60, 40, dot=(5, 5))
    b = picture_png(60, 40, dot=(30, 20))
    store_picture(proj, old_id, "site.dwg", a)
    store_picture(proj, new_id, "site.dwg", b)
    FakePair(monkeypatch, proj, error=dc.NOTE_DWG)
    data = cp.picture(str(proj), "HEAD~1", "HEAD", str(proj / "site.dwg"), size=300)
    assert data == cp.pixel_diff(a, b, 300)
    assert img(data).size == (3 * 60 + 4 * cp.MARGIN, 40 + 2 * cp.MARGIN)
    cached = list((proj / ".archgit" / "compare").glob("*-pix-300.png"))
    assert len(cached) == 1 and cached[0].read_bytes() == data
    monkeypatch.setattr(cp, "pixel_diff", lambda *a, **k: (_ for _ in ()).throw(AssertionError))
    assert cp.picture(str(proj), "HEAD~1", "HEAD", "site.dwg", size=300) == data


def test_picture_fallback_missing_picture(proj, monkeypatch):
    (proj / "site.dwg").write_bytes(b"dwg-2")
    project.commit(str(proj), "second")
    new_id, old_id = commit_ids(proj)[:2]
    FakePair(monkeypatch, proj, error=dc.NOTE_DWG)
    with pytest.raises(CompareError) as e:
        cp.picture(str(proj), "HEAD~1", "HEAD", "site.dwg")
    assert str(e.value) == cp.NO_PICTURE
    store_picture(proj, old_id, "site.dwg", picture_png(5, 5))
    store_picture(proj, new_id, "other.dwg", picture_png(5, 5))
    with pytest.raises(CompareError) as e:
        cp.picture(str(proj), "HEAD~1", "HEAD", "site.dwg")
    assert str(e.value) == cp.NO_PICTURE


def test_picture_fallback_unreadable_saved_picture(proj, monkeypatch):
    (proj / "site.dwg").write_bytes(b"dwg-2")
    project.commit(str(proj), "second")
    new_id, old_id = commit_ids(proj)[:2]
    store_picture(proj, old_id, "site.dwg", picture_png(5, 5))
    store_picture(proj, new_id, "site.dwg", picture_png(5, 5))
    FakePair(monkeypatch, proj, error=dc.NOTE_UNREADABLE)

    def gone(*a, **k):
        raise project.ProjectError("This version has no picture.")

    monkeypatch.setattr(vp, "picture_bytes", gone)
    with pytest.raises(CompareError) as e:
        cp.picture(str(proj), "HEAD~1", "HEAD", "site.dwg")
    assert str(e.value) == cp.NO_PICTURE


def test_picture_fallback_disk_has_no_picture(proj, monkeypatch):
    FakePair(monkeypatch, proj, error=dc.NOTE_DWG)
    with pytest.raises(CompareError) as e:
        cp.picture(str(proj), "HEAD", "", "site.dwg")
    assert str(e.value) == cp.NO_PICTURE


def test_picture_other_errors_passed_on(proj, monkeypatch):
    FakePair(monkeypatch, proj, error="'x.dxf' isn't in either version.")
    with pytest.raises(CompareError, match="either version"):
        cp.picture(str(proj), "HEAD", "", "x.dxf")


def test_picture_pillow_missing(proj, monkeypatch):
    FakePair(monkeypatch, proj)
    real = builtins.__import__

    def fake(name, *a, **k):
        if name == "PIL" or name.startswith("PIL."):
            raise ImportError(name)
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake)
    with pytest.raises(CompareError) as e:
        cp.picture(str(proj), file="plan.dxf")
    assert str(e.value) == dc.NOTE_NO_LIBRARY


def test_rel_paths(tmp_path):
    assert cp._rel(str(tmp_path), str(tmp_path / "a" / "b.dwg")) == "a/b.dwg"
    assert cp._rel(str(tmp_path), "./a\\b.dwg") == "a/b.dwg"
    outside = cp._rel(str(tmp_path / "x"), str(tmp_path / "other" / "b.dwg"))
    assert outside.endswith("other/b.dwg") and "\\" not in outside
