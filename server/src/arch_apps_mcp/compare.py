"""Comparing versions: what's in each version (a short content summary and a picture), and
what changed between two of them, in words and as a side-by-side image.

When a version is kept, the app is asked for a summary of the open document (objects by type
and by layer, the layers, pages or artboards, element counts) and a picture of what is on screen.
Both are stored with the version. compare() then lists the differences and builds one image:
older | newer | the newer one faded, with everything that changed in red.
"""
from __future__ import annotations

import io
import os
from pathlib import Path
from typing import Callable

from .util import BridgeError

MAX_PANEL = 1000  # px, the longest side of each panel in the comparison image


def pictures_enabled() -> bool:
    return os.environ.get("ARCH_APPS_VERSION_PICTURES", "").strip().lower() not in ("0", "false", "no")


# ------------------------------------------------------------------ what's in the open document
_RHINO_SUMMARY = """
bt = {}
bl = {}
for o in doc.Objects:
    t = str(o.ObjectType)
    bt[t] = bt.get(t, 0) + 1
    l = doc.Layers[o.Attributes.LayerIndex].FullPath
    bl[l] = bl.get(l, 0) + 1
result = {"total": sum(bt.values()), "by_type": bt, "by_layer": bl,
          "layers": [l.FullPath for l in doc.Layers if not l.IsDeleted]}
"""


def _sum_rhino() -> dict:
    from . import rhino
    return rhino.call("python", timeout=120, code=_RHINO_SUMMARY).get("result") or {}


def _sum_autocad() -> dict:
    from . import autocad
    e = autocad.entities()
    return {"total": e.get("total_in_modelspace"), "by_type": e.get("by_type", {}),
            "by_layer": e.get("by_layer", {}), "layers": [l["name"] for l in autocad.layers()]}


def _sum_revit() -> dict:
    from . import revit
    info = revit.call("info")
    return {"by_category": info.get("counts", {}), "levels": info.get("levels", [])}


def _sum_adobe(app: str) -> Callable[[], dict]:
    def get() -> dict:
        from . import adobe
        info = adobe.info(app) or {}
        out = {"layers": info.get("layers") or info.get("top_level_layers") or []}
        if "artboards" in info:
            out["artboards"] = [a.get("name") for a in info["artboards"]]
        for k in ("pages", "page_items", "stories", "links", "width_px", "height_px"):
            if k in info:
                out[k] = info[k]
        return out
    return get


SUMMARIZERS: dict[str, Callable[[], dict]] = {
    "rhino": _sum_rhino, "autocad": _sum_autocad, "revit": _sum_revit,
    **{a: _sum_adobe(a) for a in ("illustrator", "indesign", "photoshop")},
}


def _pic_rhino() -> bytes:
    from . import rhino
    data = rhino.call("capture", timeout=60, width=1400, height=900, zoom_extents=False)
    return Path(data["path"]).read_bytes()


def _pic_autocad() -> bytes:
    from . import autocad
    return autocad.capture(False)


def _pic_revit() -> bytes:
    from . import revit, util
    data = revit.call("capture", {"view": "", "size": 1600}, timeout=180)
    return util.take_image(data["path"])


def _pic_adobe(app: str) -> Callable[[], bytes]:
    def get() -> bytes:
        from . import adobe
        return adobe.capture(app, "", 1600)[0]
    return get


PICTURERS: dict[str, Callable[[], bytes]] = {
    "rhino": _pic_rhino, "autocad": _pic_autocad, "revit": _pic_revit,
    **{a: _pic_adobe(a) for a in ("illustrator", "indesign", "photoshop")},
}


def describe_open_document(app: str) -> tuple[dict | None, bytes | None, list[str]]:
    """Summary and picture of what is open now. Problems are returned as notes, never raised."""
    notes: list[str] = []
    summary = picture = None
    try:
        summary = SUMMARIZERS[app]()
    except Exception as e:
        notes.append(f"no content summary ({e})")
    if pictures_enabled():
        try:
            picture = PICTURERS[app]()
        except Exception as e:
            notes.append(f"no picture ({e})")
    return summary, picture, notes


# ------------------------------------------------------------------ differences in words
def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def diff(a: dict | None, b: dict | None) -> list[str]:
    """Plain-language differences between two summaries, most useful first."""
    if a is None or b is None:
        return []
    lines: list[str] = []
    for key in sorted(set(a) | set(b), key=lambda k: (k not in ("total", "by_category"), k)):
        va, vb = a.get(key), b.get(key)
        if va == vb:
            continue
        name = key.replace("_", " ")
        if isinstance(va, dict) or isinstance(vb, dict):
            va, vb = va or {}, vb or {}
            for k in sorted(set(va) | set(vb), key=str):
                x, y = va.get(k, 0), vb.get(k, 0)
                if x == y:
                    continue
                if _num(x) and _num(y):
                    d = y - x
                    lines.append(f"{name} · {k}: {x} → {y} ({'+' if d > 0 else ''}{d})")
                else:
                    lines.append(f"{name} · {k}: {x} → {y}")
        elif isinstance(va, list) or isinstance(vb, list):
            sa, sb = [str(x) for x in va or []], [str(x) for x in vb or []]
            added = [x for x in sb if x not in sa]
            removed = [x for x in sa if x not in sb]
            if added:
                lines.append(f"{name} added: {', '.join(added[:15])}" + (f" (+{len(added) - 15} more)" if len(added) > 15 else ""))
            if removed:
                lines.append(f"{name} removed: {', '.join(removed[:15])}" + (f" (+{len(removed) - 15} more)" if len(removed) > 15 else ""))
            if not added and not removed:
                lines.append(f"{name}: same items, new order")
        elif _num(va) and _num(vb):
            d = vb - va
            lines.append(f"{name}: {va} → {vb} ({'+' if d > 0 else ''}{d})")
        else:
            lines.append(f"{name}: {va} → {vb}")
    return lines


# ------------------------------------------------------------------ differences as a picture
def _fit(img, size: int):
    img = img.convert("RGB")
    img.thumbnail((size, size))
    return img


def side_by_side(png_a: bytes, png_b: bytes, title_a: str, title_b: str) -> tuple[bytes, float | None]:
    """older | newer | newer faded with the changed pixels in red. Returns PNG bytes and the
    share of the picture that changed (None when the two pictures aren't framed the same)."""
    from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

    a = _fit(Image.open(io.BytesIO(png_a)), MAX_PANEL)
    b = _fit(Image.open(io.BytesIO(png_b)), MAX_PANEL)
    panels, changed = [a, b], None
    if a.size == b.size:
        mask = ImageChops.difference(a, b).convert("L").point(lambda v: 255 if v > 40 else 0)
        hist = mask.histogram()
        changed = hist[255] / float(a.size[0] * a.size[1])
        faded = Image.blend(b.convert("L").convert("RGB"), Image.new("RGB", b.size, "white"), 0.7)
        red = Image.new("RGB", b.size, (220, 30, 30))
        panels.append(Image.composite(red, faded, mask.filter(ImageFilter.MaxFilter(3))))  # thicker, easier to see
    head, gap = 44, 16
    try:
        font = ImageFont.load_default(size=20)
    except TypeError:  # older Pillow
        font = ImageFont.load_default()
    w = sum(p.size[0] for p in panels) + gap * (len(panels) + 1)
    h = max(p.size[1] for p in panels) + head + gap
    out = Image.new("RGB", (w, h), "white")
    draw = ImageDraw.Draw(out)
    titles = [title_a, title_b] + (["changes (red)"] if len(panels) == 3 else [])
    x = gap
    for p, t in zip(panels, titles):
        out.paste(p, (x, head))
        draw.rectangle([x - 1, head - 1, x + p.size[0], head + p.size[1]], outline=(180, 180, 180))
        draw.text((x, 12), t.encode("ascii", "replace").decode("ascii"), fill=(30, 30, 30), font=font)
        x += p.size[0] + gap
    buf = io.BytesIO()
    out.save(buf, "PNG", optimize=True)
    return buf.getvalue(), changed


def _title(v: dict) -> str:
    t = str(v.get("time", "")).replace("T", "  ")[:-3]  # 2026-11-16  15:43
    return f"v{v['n']}   {t}"


def compare(document: str, n_a: int, n_b: int | None = None) -> tuple[dict, bytes | None]:
    """Differences between version n_a and n_b (default: the newest)."""
    from . import versions

    items = versions.load_index(document)
    if not items:
        raise BridgeError("No versions are kept for this file yet.")
    by_n = {i["n"]: i for i in items}
    if n_b is None or n_b < 0:
        n_b = items[-1]["n"]
    for n in (n_a, n_b):
        if n not in by_n:
            raise BridgeError(f"There is no version {n}. Versions kept: {', '.join(str(i['n']) for i in items)}.")
    if n_a == n_b:
        raise BridgeError("Pick two different versions to compare.")
    if n_a > n_b:
        n_a, n_b = n_b, n_a
    va, vb = by_n[n_a], by_n[n_b]
    folder = versions.folder_for(document)
    out = {
        "older": {k: va.get(k) for k in ("n", "time", "label")},
        "newer": {k: vb.get(k) for k in ("n", "time", "label")},
        "between": [{k: i.get(k) for k in ("n", "label")} for i in items if n_a < i["n"] < n_b],
        "differences": diff(va.get("summary"), vb.get("summary")),
    }
    if va.get("summary") is None or vb.get("summary") is None:
        out["note"] = "One of the versions has no content summary, so only the pictures can be compared."
    elif not out["differences"]:
        out["differences"] = ["no difference in object counts, layers or pages (shapes or positions may still differ: see the picture)"]
    pa = folder / va["picture"] if va.get("picture") else None
    pb = folder / vb["picture"] if vb.get("picture") else None
    if not (pa and pa.is_file() and pb and pb.is_file()):
        out["picture"] = "not available: pictures are kept from this update on, for new versions"
        return out, None
    img, share = side_by_side(pa.read_bytes(), pb.read_bytes(),
                              _title(va), _title(vb))
    path = folder / f"compare_v{n_a:04d}_v{n_b:04d}.png"
    path.write_bytes(img)
    out["picture"] = str(path)
    if share is not None:
        out["changed_area"] = f"{share * 100:.1f}% of the picture"
    else:
        out["changed_area"] = "the two pictures are framed differently, so changes aren't highlighted"
    return out, img
