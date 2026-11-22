"""The picture of what changed between two versions of a drawing (Phase 4).

Drawn from the geometry itself (drawing_compare.Drawing.lines, a plan view from the top), so it
doesn't depend on how the user's screen was zoomed and needs no app. No words are drawn in the
picture (it works the same in Hebrew and English); the screen and the AI give the legend.

CONTRACT
render(old, new, status, size=1200, zoom="auto") -> PNG bytes   (pure: no files, no project)
  old/new: drawing_compare.Drawing or None (None = the file didn't exist in that version).
  status: drawing_compare.object_status(old, new) ({id: "added"|"removed"|"changed"|"moved"|
          "unchanged"}); an id missing from status counts as "unchanged".
  Colours (RGB) and strokes, drawn in this order (later on top):
    1. HALO: under every added/changed/moved object a filled rectangle around its NEW bbox, and
       under every removed object one around its OLD bbox, inflated by 6 px (at least 12 x 12
       px, so a tiny change is still visible), colour HALO_ADD (added/changed/moved) or
       HALO_DEL (removed), drawn with the given alpha.
    2. unchanged objects: the NEW drawing's lines, 1 px, UNCHANGED.
    3. removed objects, and the OLD lines of changed/moved objects: 2 px, DEL, DASHED
       (dash DASH px on, DASH px off, the pattern runs along each polyline).
    4. added objects, and the NEW lines of changed/moved objects: 2 px, ADD, solid.
  Objects with no lines but with a bbox are drawn as their bbox rectangle.
  Background BG. Y points up in the drawing and down in the image (flip). Aspect ratio kept.
  Frame (the drawing area shown):
    all      = union of the bboxes of all objects of both drawings;
    changes  = union of the bboxes of every non-unchanged object (old and new bboxes), grown by
               25% on each side, and at least 5% of the "all" frame's width/height (centred);
    auto     = "changes" when that frame (before growing) is narrower than 50% of the "all"
               frame's width AND lower than 50% of its height; otherwise "all".
    With no change at all, auto and changes mean all. A zero-width or zero-height frame is
    grown to a square around it (side = 1 drawing unit, or the other side if larger).
  Image size: the long side is `size` px (clamped to 200..3000), the short side by the frame's
  aspect ratio but at least 200 px; a MARGIN px border on each side is kept free.
  Raises CompareError("There's nothing to draw in this drawing.") if both drawings have no
  object with lines or a bbox. CompareError(drawing_compare.NOTE_NO_LIBRARY) if Pillow is
  missing.

pixel_diff(png_old, png_new, size=1200) -> PNG bytes   (pure)
  The fallback for drawings that can't be read (DWG): from the two pictures saved with the
  versions. Panels side by side, separated by MARGIN px of BG: old | new | changes, where
  "changes" is the new picture in light grey (blended 70% towards white) with every pixel that
  differs from the old one (any channel differs by more than 40, then grown by 1 px) in DEL red.
  The changes panel is only made when both pictures have the same size; otherwise old | new.
  Each panel is scaled down (never up) to fit `size` x `size`; the long side of the result is
  at most 3 * size + 4 * MARGIN.
  Raises CompareError if either input isn't a PNG/JPEG that Pillow can open.

picture(path, old="HEAD", new="", file="", size=1200, zoom="auto") -> PNG bytes
  The picture for one drawing file between two versions (new="" = on disk now). `file` may be
  "" only when exactly one drawing differs (then that one); otherwise CompareError asks which.
  1. drawing_compare.pair() -> render(old, new, object_status(old, new), size, zoom).
  2. If pair raises CompareError for a file that can't be read as objects (DWG, too big,
     unreadable, library missing): use version_pictures.stored(root, commit id) of the two
     versions (the entry whose "file" equals `file`) and
     version_pictures.picture_bytes(...) -> pixel_diff. If new="" (disk) or either version
     has no saved picture of that file: CompareError(NO_PICTURE).
  Results are cached as <root>/.archgit/compare/<old sha or none>-<new sha or none>-<zoom>-
  <size>.png (content ids from pair()'s info; the fallback is cached with "pix" for zoom);
  a cache that can't be written is ignored.

READINGS OF THE CONTRACT (decisions made while implementing)
  - render(): an object's outline is its `lines`, or its bbox rectangle when it has none. Frame
    extents are 2D (x, y) from the bbox, or from the lines when an object has no bbox. The
    frame is mapped into the free area (inside MARGIN) shrunk by a further 8 px, so the halos
    and 2 px strokes of objects on the frame's edge still fit; everything is clipped to the
    area inside MARGIN, so the border always stays BG even when zoomed in. "changed"/"moved"
    objects get a HALO_ADD halo around their new bbox (their old bbox when only the old one
    exists). An "unchanged" id that exists only in the old drawing is drawn from the old one.
    A zoom other than auto/all/changes, or a size that isn't a number, raises CompareError.
    A zero-size "all" frame is fixed (squared) before the 5% minimum is taken from it.
  - pixel_diff(): `size` is clamped to 200..3000 like render(). Panels sit on a BG canvas with
    MARGIN px around and between them, vertically centred. Transparent pictures are put on
    white first.
  - picture() with file="": the differing drawings are found with project.diff(path, old, new)
    (added, changed or deleted files whose extension is in drawing_compare.KINDS). None ->
    CompareError("No drawing changed between these two versions."); more than one ->
    CompareError naming them and asking which one.
  - picture() falls back to the saved pictures only when pair() raises one of NOTE_DWG,
    NOTE_TOO_BIG, NOTE_NO_LIBRARY, NOTE_UNREADABLE or project.CONTENT_THINNED; other
    CompareErrors (file in neither version, ...) are passed on. The two versions' commit ids
    come from project.log(path, limit=1, ref=...). The fallback cache file is named from the
    sha1 of the two saved pictures (pair() gives no content ids when it fails):
    <sha1 old picture>-<sha1 new picture>-pix-<size>.png.
  - The cache name uses the clamped size, so size=5000 and size=3000 share one file.

FIX ROUND (Nov 2026), from the pilot Mac ("everything is green"):
  - HALO only for objects whose bbox in the image is smaller than 15% of the drawing area's width
    AND 15% of its height (small changes stay findable; a wall the size of the plan gets no halo).
  - Objects with status "changed" (changed in place, not moved): OLD lines 2 px DEL dashed, NEW
    lines 2 px CHANGED (orange), drawn after the old ones; their halo (if small) is HALO_CHG.
    "moved" keeps ADD green for the new place. "added" stays ADD green.
  - Reading: "the drawing area" is the free area inside MARGIN; the bbox tested is the one the
    halo would be drawn around (new bbox, the old one for removed objects), in pixels. Orange
    (changed) lines are drawn before green ones, so a green line wins where they overlap.
  - Nothing else changes (no words in the picture; the screen shows the legend and, when the
    compare entry says "rewritten", a note).
"""
from __future__ import annotations

import hashlib
import io
import itertools
import math
import os
from pathlib import Path

from . import drawing_compare, project, version_pictures
from .drawing_compare import CompareError, Drawing  # noqa: F401  (re-exported for callers)

BG = (255, 255, 255)
UNCHANGED = (176, 176, 176)
ADD = (22, 163, 74)        # green: new, or the new place
DEL = (220, 38, 38)        # red, dashed: removed, or the old place
HALO_ADD = (22, 163, 74, 38)
HALO_DEL = (220, 38, 38, 38)
INK = (40, 40, 40)         # drawing-only pictures
CHANGED = (234, 88, 12)    # orange: changed in place
HALO_CHG = (234, 88, 12, 38)
DASH = 6
MARGIN = 24
NO_PICTURE = ("There's no picture of this change: the drawing can't be read here, and the "
              "versions don't both have a saved picture of it.")

NOTHING = "There's nothing to draw in this drawing."
_BAD_ZOOM = 'The zoom can only be "auto", "all" or "changes".'
_BAD_SIZE = "The picture size has to be a number of pixels."
_BAD_PICTURE = "One of the saved pictures can't be opened."
_MIN, _MAX = 200, 3000
_HALO = 6            # px the halo reaches past the bbox
_HALO_MIN = 2 * _HALO  # px, smallest halo side (comes from the inflation)
_HALO_SMALL = 0.15   # halo only when the bbox is under 15% of the area's width AND height
_PAD = 8             # px inside the free area kept for halos/strokes on the frame's edge
_DIFF_LEVEL = 40
_FALLBACK = (drawing_compare.NOTE_DWG, drawing_compare.NOTE_DWG_NO_COPY, drawing_compare.NOTE_TOO_BIG,
             drawing_compare.NOTE_NO_LIBRARY, drawing_compare.NOTE_UNREADABLE,
             project.CONTENT_THINNED)
_CACHE_DIR = "compare"


# ------------------------------------------------------------------ helpers

def _pil():
    try:
        from PIL import Image, ImageChops, ImageDraw, ImageFilter
    except ImportError:
        raise CompareError(drawing_compare.NOTE_NO_LIBRARY) from None
    return Image, ImageDraw, ImageChops, ImageFilter


def _size(size) -> int:
    try:
        n = int(size)
    except (TypeError, ValueError):
        raise CompareError(_BAD_SIZE) from None
    return max(_MIN, min(_MAX, n))


def _png(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=False)
    return buf.getvalue()


def _outline(o) -> list:
    """The object's polylines, or its bbox rectangle when it has none."""
    if o.lines:
        return o.lines
    if o.bbox:
        x0, y0, _, x1, y1, _ = o.bbox
        return [[(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]]
    return []


def _extent(o):
    """(xmin, ymin, xmax, ymax) of an object, or None."""
    if o.bbox:
        return (o.bbox[0], o.bbox[1], o.bbox[3], o.bbox[4])
    pts = [p for line in o.lines for p in line]
    if not pts:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _union(boxes):
    boxes = [b for b in boxes if b is not None]
    if not boxes:
        return None
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def _square(f):
    """A zero-width or zero-height frame grown to a square around its centre."""
    x0, y0, x1, y1 = f
    w, h = x1 - x0, y1 - y0
    if w > 0 and h > 0:
        return f
    side = max(1.0, w, h)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    return (cx - side / 2, cy - side / 2, cx + side / 2, cy + side / 2)


def _frame(all_f, ch_f, zoom: str):
    all_f = _square(all_f)
    if ch_f is None or zoom == "all":
        return all_f
    aw, ah = all_f[2] - all_f[0], all_f[3] - all_f[1]
    cw, ch = ch_f[2] - ch_f[0], ch_f[3] - ch_f[1]
    if zoom == "auto" and not (cw < 0.5 * aw and ch < 0.5 * ah):
        return all_f
    w = max(cw * 1.5, 0.05 * aw)
    h = max(ch * 1.5, 0.05 * ah)
    cx, cy = (ch_f[0] + ch_f[2]) / 2, (ch_f[1] + ch_f[3]) / 2
    return _square((cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2))


def _clip(x0, y0, x1, y1, lo_x, lo_y, hi_x, hi_y):
    """Liang-Barsky: (t0, t1) of the part of the segment inside the box, or None."""
    dx, dy = x1 - x0, y1 - y0
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x0 - lo_x), (dx, hi_x - x0), (-dy, y0 - lo_y), (dy, hi_y - y0)):
        if p == 0:
            if q < 0:
                return None
            continue
        r = q / p
        if p < 0:
            if r > t1:
                return None
            t0 = max(t0, r)
        else:
            if r < t0:
                return None
            t1 = min(t1, r)
    return t0, t1


def _dashes(pts, box):
    """The "on" pieces of a dashed polyline in pixel coordinates (DASH on, DASH off, the
    pattern running on across vertices). Parts outside `box` are skipped (pattern kept)."""
    out = []
    cur = []
    pos = 0.0           # distance along the polyline
    period = 2 * DASH
    for (ax, ay), (bx, by) in itertools.pairwise(pts):
        seg = math.hypot(bx - ax, by - ay)
        if seg == 0:
            continue
        c = _clip(ax, ay, bx, by, *box)
        if c is None:
            if cur:  # pragma: no cover - only when a vertex lies exactly on the box edge
                out.append(cur)
                cur = []
            pos += seg
            continue
        t0, t1 = c
        if t0 > 0 and cur:  # pragma: no cover - as above
            out.append(cur)
            cur = []
        d = seg * t0
        end = seg * t1
        while d < end:
            phase = (pos + d) % period
            on = phase < DASH
            step = (DASH - phase) if on else (period - phase)
            nd = min(end, d + max(step, 1e-9))
            if on:
                p0 = (ax + (bx - ax) * d / seg, ay + (by - ay) * d / seg)
                p1 = (ax + (bx - ax) * nd / seg, ay + (by - ay) * nd / seg)
                if not cur:
                    cur = [p0]
                cur.append(p1)
            elif cur:
                out.append(cur)
                cur = []
            d = nd
        if t1 < 1 and cur:
            out.append(cur)
            cur = []
        pos += seg
    if cur:
        out.append(cur)
    return out


# ------------------------------------------------------------------ render

def render(old: Drawing | None, new: Drawing | None, status: dict[str, str],
           size: int = 1200, zoom: str = "auto") -> bytes:
    """See the module docstring."""
    zoom = (zoom or "auto").strip().lower()
    if zoom not in ("auto", "all", "changes"):
        raise CompareError(_BAD_ZOOM)
    long_side = _size(size)
    Image, ImageDraw, _, _ = _pil()
    status = status or {}
    olds = old.objects if old is not None else {}
    news = new.objects if new is not None else {}

    halos_del, halos_add, halos_chg, grey, red, green, orange = [], [], [], [], [], [], []
    all_boxes, ch_boxes = [], []
    for oid in list(news) + [k for k in olds if k not in news]:
        o, n = olds.get(oid), news.get(oid)
        st = status.get(oid, "unchanged")
        eo = _extent(o) if o is not None else None
        en = _extent(n) if n is not None else None
        all_boxes += [eo, en]
        if st == "unchanged":
            grey.append(n if n is not None else o)
            continue
        ch_boxes += [eo, en]
        if st == "removed" or n is None:
            if o is not None:
                red.append(o)
                halos_del.append(eo)
            continue
        if st in ("changed", "moved") and o is not None:
            red.append(o)
        if st == "changed":
            orange.append(n)
            halos_chg.append(en if en is not None else eo)
        else:
            green.append(n)
            halos_add.append(en if en is not None else eo)

    all_f = _union(all_boxes)
    if all_f is None:
        raise CompareError(NOTHING)
    f = _frame(all_f, _union(ch_boxes), zoom)
    fw, fh = f[2] - f[0], f[3] - f[1]
    if fw >= fh:
        W, H = long_side, max(_MIN, round(long_side * fh / fw))
    else:
        W, H = max(_MIN, round(long_side * fw / fh)), long_side
    # draw on the free area only (inside MARGIN), so the border is always kept free
    iw, ih = W - 2 * MARGIN, H - 2 * MARGIN
    s = min((iw - 2 * _PAD) / fw, (ih - 2 * _PAD) / fh)
    ox = (iw - fw * s) / 2 - f[0] * s
    oy = (ih - fh * s) / 2 + f[3] * s

    def px(line):
        return [(ox + x * s, oy - y * s) for x, y in line]

    def small(b):
        # only objects small in the image get a halo (a wall the size of the plan would tint
        # the whole picture): bbox under _HALO_SMALL of the drawing area's width AND height
        return b is not None and (b[2] - b[0]) * s < _HALO_SMALL * iw \
            and (b[3] - b[1]) * s < _HALO_SMALL * ih

    canvas = Image.new("RGB", (iw, ih), BG)
    halos = [(HALO_DEL, [b for b in halos_del if small(b)]),
             (HALO_ADD, [b for b in halos_add if small(b)]),
             (HALO_CHG, [b for b in halos_chg if small(b)])]
    if any(boxes for _, boxes in halos):
        overlay = Image.new("RGBA", (iw, ih), (0, 0, 0, 0))
        hd = ImageDraw.Draw(overlay)
        for colour, boxes in halos:
            for b in boxes:
                # inflating by _HALO on each side makes it at least _HALO_MIN px; every
                # changed bbox is inside the frame, so halos are always (partly) in view
                x0, x1 = ox + b[0] * s - _HALO, ox + b[2] * s + _HALO
                y0, y1 = oy - b[3] * s - _HALO, oy - b[1] * s + _HALO
                hd.rectangle((max(-1, x0), max(-1, y0), min(iw, x1), min(ih, y1)), fill=colour)
        canvas = Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")

    box = (-4.0, -4.0, iw + 4.0, ih + 4.0)
    d = ImageDraw.Draw(canvas)
    for o in grey:
        for line in _outline(o):
            p = px(line)
            if len(p) == 1:
                d.point(p, fill=UNCHANGED)
            elif p:
                d.line(p, fill=UNCHANGED, width=1)
    d = ImageDraw.Draw(canvas)
    for o in red:
        for line in _outline(o):
            p = px(line)
            if len(p) == 1:
                d.point(p, fill=DEL)
                continue
            for piece in _dashes(p, box):
                d.line(piece, fill=DEL, width=2, joint="curve")
    d = ImageDraw.Draw(canvas)
    for objs, colour in ((orange, CHANGED), (green, ADD)):
        for o in objs:
            for line in _outline(o):
                p = px(line)
                if len(p) == 1:
                    d.point(p, fill=colour)
                elif p:
                    d.line(p, fill=colour, width=2, joint="curve")

    img = Image.new("RGB", (W, H), BG)
    img.paste(canvas, (MARGIN, MARGIN))
    return _png(img)


# ------------------------------------------------------------------ pixel_diff

def _open_picture(Image, data):
    try:
        img = Image.open(io.BytesIO(bytes(data)))
        if img.format not in ("PNG", "JPEG"):
            raise ValueError(img.format)
        img.load()
    except Exception:  # noqa: BLE001 - anything Pillow can't open is "can't be opened"
        raise CompareError(_BAD_PICTURE) from None
    if img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info):
        img = img.convert("RGBA")
        white = Image.new("RGBA", img.size, BG + (255,))
        img = Image.alpha_composite(white, img)
    return img.convert("RGB")


def pixel_diff(png_old: bytes, png_new: bytes, size: int = 1200) -> bytes:
    """See the module docstring."""
    limit = _size(size)
    Image, _, ImageChops, ImageFilter = _pil()
    a = _open_picture(Image, png_old)
    b = _open_picture(Image, png_new)
    panels = [a, b]
    if a.size == b.size:
        diff = ImageChops.difference(a, b)
        mask = None
        for band in diff.split():
            m = band.point(lambda v: 255 if v > _DIFF_LEVEL else 0)
            mask = m if mask is None else ImageChops.lighter(mask, m)
        mask = mask.filter(ImageFilter.MaxFilter(3))
        light = Image.blend(b, Image.new("RGB", b.size, BG), 0.7)
        light.paste(DEL, (0, 0, b.size[0], b.size[1]), mask)
        panels.append(light)
    out = []
    for p in panels:
        k = min(1.0, limit / p.size[0], limit / p.size[1])
        if k < 1.0:
            p = p.resize((max(1, round(p.size[0] * k)), max(1, round(p.size[1] * k))),
                         Image.LANCZOS)
        out.append(p)
    W = sum(p.size[0] for p in out) + MARGIN * (len(out) + 1)
    H = max(p.size[1] for p in out) + 2 * MARGIN
    img = Image.new("RGB", (W, H), BG)
    x = MARGIN
    for p in out:
        img.paste(p, (x, MARGIN + (H - 2 * MARGIN - p.size[1]) // 2))
        x += p.size[0] + MARGIN
    return _png(img)


# ------------------------------------------------------------------ picture

def _cache_path(root: str, name: str) -> Path:
    return Path(root) / project.REPO_DIR / _CACHE_DIR / name


def _cache_read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


def _cache_write(path: Path, data: bytes) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.part")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(data)
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


def _is_drawing(f: str) -> bool:
    return os.path.splitext(f)[1].lower() in drawing_compare.KINDS


def _choose_file(path: str, old: str, new: str) -> str:
    ch = project.diff(path, old, new)
    found = sorted({f for k in ("added", "changed", "deleted") for f in ch.get(k, [])
                    if _is_drawing(f)})
    if not found:
        raise CompareError("No drawing changed between these two versions.")
    if len(found) > 1:
        shown = ", ".join(found[:10]) + (f" and {len(found) - 10} more" if len(found) > 10 else "")
        raise CompareError(f"{len(found)} drawings changed between these versions ({shown}). "
                           "Which one should I show?")
    return found[0]


def _rel(root: str, file: str) -> str:
    f = file.strip()
    if os.path.isabs(f):
        try:
            return Path(f).resolve().relative_to(Path(root).resolve()).as_posix()
        except ValueError:
            return f.replace("\\", "/")
    return "/".join(x for x in f.replace("\\", "/").split("/") if x not in ("", "."))


def _commit_id(path: str, ref: str) -> str:
    entries = project.log(path, limit=1, ref=(ref or "").strip() or "HEAD")
    if not entries:  # pragma: no cover - log raises first
        raise CompareError(NO_PICTURE)
    return entries[0]["id"]


def _fallback(path: str, old: str, new: str, file: str, size: int) -> bytes:
    if not (new or "").strip():
        raise CompareError(NO_PICTURE)
    root = project.find_project(path)
    if root is None:  # pragma: no cover - pair() found the project before
        raise CompareError(NO_PICTURE)
    rel = _rel(root, file)
    data = []
    for ref in (old, new):
        cid = _commit_id(path, ref)
        if not any(e.get("file") == rel for e in version_pictures.stored(root, cid)):
            raise CompareError(NO_PICTURE)
        try:
            data.append(version_pictures.picture_bytes(path, cid, rel))
        except (project.ProjectError, OSError):
            raise CompareError(NO_PICTURE) from None
    name = "-".join(hashlib.sha1(x).hexdigest() for x in data) + f"-pix-{size}.png"
    cache = _cache_path(root, name)
    hit = _cache_read(cache)
    if hit is not None:
        return hit
    png = pixel_diff(data[0], data[1], size)
    _cache_write(cache, png)
    return png


def picture(path: str, old: str = "HEAD", new: str = "", file: str = "", size: int = 1200,
            zoom: str = "auto") -> bytes:
    """See the module docstring."""
    zoom = (zoom or "auto").strip().lower()
    if zoom not in ("auto", "all", "changes"):
        raise CompareError(_BAD_ZOOM)
    size = _size(size)
    if not (file or "").strip():
        file = _choose_file(path, old, new)
    try:
        a, b, info = drawing_compare.pair(path, old, new, file)
    except CompareError as e:
        if str(e) not in _FALLBACK:
            raise
        return _fallback(path, old, new, file, size)
    name = f"{info.get('old_sha') or 'none'}-{info.get('new_sha') or 'none'}-{zoom}-{size}.png"
    cache = _cache_path(info["root"], name)
    hit = _cache_read(cache)
    if hit is not None:
        return hit
    png = render(a, b, drawing_compare.object_status(a, b), size, zoom)
    _cache_write(cache, png)
    return png


def render_drawing(drawing: Drawing, size: int = 800) -> bytes:
    """PHASE 6a: the picture of ONE version of a drawing - the drawing only, no app window: every
    object's lines (bbox rectangle when it has none) 1 px in INK on BG, frame = all objects, same
    size/margin rules as render(). A layer colour is used instead of INK when it is dark enough to
    read on white (relative luminance < 0.6); white/light layers draw in INK.
    Raises CompareError("There's nothing to draw in this drawing.") when nothing has lines or bbox.

    Readings (decided while implementing): an object's colour is its layer's colour (Obj.layer
    matched to Layer.name; unknown layer or a colour that isn't "#rrggbb" -> INK). Relative
    luminance is the sRGB one (WCAG: channels linearised, 0.2126 R + 0.7152 G + 0.0722 B). Every
    object is in the frame (it is the union of all of them), so nothing is clipped; a `size` that
    isn't a number raises CompareError like render(). Pure: no files, no project."""
    long_side = _size(size)
    Image, ImageDraw, _, _ = _pil()
    objs = list(drawing.objects.values()) if drawing is not None else []
    f = _union(_extent(o) for o in objs)
    if f is None:
        raise CompareError(NOTHING)
    colours = {la.name: _ink(la.color) for la in (drawing.layers or {}).values()}
    f = _square(f)
    fw, fh = f[2] - f[0], f[3] - f[1]
    if fw >= fh:
        W, H = long_side, max(_MIN, round(long_side * fh / fw))
    else:
        W, H = max(_MIN, round(long_side * fw / fh)), long_side
    iw, ih = W - 2 * MARGIN, H - 2 * MARGIN
    s = min((iw - 2 * _PAD) / fw, (ih - 2 * _PAD) / fh)
    ox = MARGIN + (iw - fw * s) / 2 - f[0] * s
    oy = MARGIN + (ih - fh * s) / 2 + f[3] * s
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    for o in objs:
        colour = colours.get(o.layer, INK)
        for line in _outline(o):
            p = [(ox + x * s, oy - y * s) for x, y in line]
            if len(p) == 1:
                d.point(p, fill=colour)
            elif p:
                d.line(p, fill=colour, width=1)
    return _png(img)


def _luminance(rgb) -> float:
    def lin(c):
        c /= 255.0
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(float(c)) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _ink(color) -> tuple[int, int, int]:
    """The layer's "#rrggbb" colour when it is dark enough to read on white, otherwise INK."""
    text = str(color or "").strip().lstrip("#")
    if len(text) != 6:
        return INK
    try:
        rgb = tuple(int(text[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return INK
    return rgb if _luminance(rgb) < 0.6 else INK
