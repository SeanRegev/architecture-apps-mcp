"""Drawing compare (Phase 4): what changed INSIDE a drawing between two versions.

Reads the drawings straight from the project history (project.read_file), so no app has to be
open: Rhino .3dm files with rhino3dm, DXF files with ezdxf. Every object is followed by its
permanent id (Rhino object GUID, DXF entity handle), every layer by its id (Rhino layer GUID,
DXF layer-table handle), so a renamed layer is "renamed", not "removed + added".
DWG can't be read without AutoCAD: for DWG (and any other file) only the file-level answer is
given, and compare_picture falls back to the pictures saved with the versions.

CONTRACT. `path` = any file/folder inside the project (like project.py). `old`/`new` = any
version name project.py accepts (id prefix, option, approval, HEAD, HEAD~N); new="" means the
files on disk now. Files are relative to the project root, forward slashes. Every function
returns plain JSON-safe data. User-level problems raise CompareError (a BridgeError) with a
short plain message; unknown versions raise project.ProjectError (from project.py).

------------------------------------------------------------------------------- the model
A drawing is read into a `Drawing` (load()). Only MODEL SPACE objects are read: DXF modelspace
entities; Rhino objects that are not block-definition geometry (attributes
IsInstanceDefinitionObject) and not in a layout/page space. Block definitions and paper-space
sheets are not compared in this phase.

Obj.type is a plain lowercase word:
  Rhino: "line", "polyline", "arc", "circle", "curve" (other curves), "surface" (a one-face
  brep or a surface), "polysurface" (brep with >1 face), "extrusion", "mesh", "subd", "point",
  "point cloud", "text", "dimension", "leader", "hatch", "block" (instance reference),
  "text dot", otherwise the object type's name in lowercase.
  DXF: LINE "line", LWPOLYLINE/POLYLINE "polyline", ARC "arc", CIRCLE "circle", ELLIPSE
  "ellipse", SPLINE "spline", TEXT/MTEXT "text", DIMENSION/ARC_DIMENSION/... "dimension",
  LEADER/MULTILEADER "leader", HATCH "hatch", INSERT "block", POINT "point", SOLID/TRACE/3DFACE
  "solid", MESH/POLYFACE "mesh", 3DSOLID/BODY/REGION "solid", otherwise dxftype().lower().
Obj.name: Rhino object name ("" if none); for blocks the block (definition) name; DXF: block
  name for INSERT, "" otherwise.
Obj.layer: Rhino layer FullPath ("Walls::Exterior"); DXF layer name.
Obj.shape: a fingerprint of the geometry and its placement ONLY (not layer, name, colour or
  other attributes): two objects with equal shape strings are geometrically identical.
  Rhino: sha1 of geometry.Encode()["data"]. DXF: sha1 of the entity's exported DXF tags without
  handle (5), owner (330), 102-groups, layer (8), colour (62/420/430), linetype (6), lineweight
  (370), and for INSERT/text the same rule (their insertion point and text are part of shape).
Obj.bbox: (xmin, ymin, zmin, xmax, ymax, zmax) in drawing units, or None if it has no extent.
Obj.lines: the object as seen from the TOP (plan view, XY), as polylines [[(x, y), ...], ...]
  for drawing only. Curves sampled to <= 64 segments each (straight segments kept exact);
  breps/extrusions as their edges; meshes as their outer edges (or bbox rectangle if > 5000
  faces); text, points, dots, blocks without geometry: a short "+" cross (size 1% of the
  drawing extent) at the insertion/bbox centre; hatches as their boundary. DXF blocks are drawn
  exploded (ezdxf disassemble). A drawing keeps at most MAX_POINTS points in total; after that
  objects get their bbox rectangle only.

------------------------------------------------------------------------------- the diff
diff_drawings(old, new) matches objects by id (old=None: everything added; new=None: everything
removed). For an id in both:
  - same shape, layer and name                     -> unchanged
  - shape differs, both bboxes exist, the bbox SIZE is equal within TOL and the bbox min corner
    differs by more than TOL                          -> "moved", by = new.min - old.min
  - otherwise anything differs                        -> "changed"
  TOL = 1e-6 * max(1.0, largest bbox extent of both drawings).
  Moved and changed entries carry "what": the list of what differs, from
  ["shape", "layer", "name"] in that order ("shape" never appears for moved).
  "Same layer" means the same Layer.id when both drawings know the layer by that name (so
  objects on a renamed layer are not "changed"); otherwise the layer names are compared.
  Likewise a removed object whose layer still exists under a new name is listed and counted
  with the layer's new name.
Layers are matched by Layer.id: in both with a different name -> renamed; different colour /
visible / locked -> changed with "what" from ["colour", "visibility", "lock"] in that order;
only in new -> added; only in old -> removed (names listed).

-> {"units": new's (or old's) units,
    "objects_before": int, "objects_after": int,
    "counts": {"added", "removed", "changed", "moved", "unchanged"},
    "by_layer": [{"layer", "added", "removed", "changed", "moved"}]   only layers with a change;
                 an object is counted on its NEW layer (its old layer when removed); sorted by
                 total changes desc, then layer name,
    "by_type":  [{"type", "added", "removed", "changed", "moved"}]    same rules,
    "layers": {"added": [names], "removed": [names], "renamed": [{"from", "to"}],
               "changed": [{"layer", "what": [...]}]},     each sorted by (new) name
    "objects": {"added":   [{"id", "type", "layer", "name"}],
                "removed": [{"id", "type", "layer", "name"}],
                "changed": [{"id", "type", "layer", "name", "what": [...]}],
                "moved":   [{"id", "type", "layer", "name", "what": [...], "by": [dx, dy, dz],
                             "distance": float}]},
        each list sorted by (layer, type, id) and cut to `limit` items,
    "more": bool (true when any objects list was cut),
    "summary": [plain English lines, at most 8]}
Numbers in "by" and "distance" are rounded to 3 decimals.

Summary lines (the AI turns them into the user's language; the screen shows the numbers):
  1. totals:  "2 added, 1 moved, 3 changed, 1 removed (240 objects now)."  (only non-zero
     parts, in that order; "Nothing changed in the drawing (240 objects)." when all are zero)
  2. one line per changed layer, biggest first, until 8 lines in all:
     "A-WALL-EXT: 2 polylines added, 1 line moved 120 cm."  ("cm" = the drawing's units; if the
     moved objects on that layer moved different distances: "moved up to 120 cm")
     Plural: add "s" to the type word, except "mesh" -> "meshes", "text" -> "texts",
     "polysurface" -> "polysurfaces", "subd" -> "subds", "point cloud" -> "point clouds".
  3. layers (if any): "Layers added: A-TEXT." / "Layers removed: X." / "Layer renamed: WALLS ->
     A-WALL-EXT." / "Layer A-DOOR: colour changed."  (these come before the per-layer lines when
     space runs out: totals first, then layer table lines, then per-layer object lines)

------------------------------------------------------------------------------- compare()
compare(path, old="HEAD", new="", file="", limit=LIST_LIMIT) compares every DRAWING file
(.3dm, .dxf, .dwg, case-insensitive) that differs between the two versions (added, changed or
deleted), or only `file` when given (an error if it is in neither version). At most MAX_DRAWINGS
drawings are compared (sorted by path); the rest are counted in "more_drawings".
-> {"old": short id, "new": short id or "disk",
    "drawings": [entry, ...],
    "other_files": {"added": [...], "changed": [...], "deleted": [...]}   differing non-drawing
                   files (empty lists when `file` is given),
    "more_drawings": int,
    "summary": [plain lines: one "<file>: <totals line>" per drawing (file-level ones say
                "<file>: added" / "changed (only the file can be compared for DWG)" ...),
                then "Other files: 2 changed, 1 added." when there are any]}
entry = {"file", "kind": "rhino" | "dxf" | "dwg",
         "status": "added" | "deleted" | "changed" | "same",
         "compared": "objects" | "file",
         "note": None or a short plain reason when compared == "file":
                 DWG -> NOTE_DWG; larger than MAX_BYTES -> NOTE_TOO_BIG; the reading library
                 isn't installed -> NOTE_NO_LIBRARY; the file can't be read -> NOTE_UNREADABLE;
                 contents thinned out -> project.CONTENT_THINNED,
         "picture": bool (project_compare_picture can draw this one: compared == "objects",
                    or a DWG whose two versions both have a saved picture of it),
         **all diff_drawings() keys when compared == "objects"}
  status "same" (only possible with `file`): both versions hold identical bytes; then
  compared = "file", note = None, picture = False and nothing is read.
An added file is diffed as diff_drawings(None, new); a deleted one as (old, None).

Results are cached in <root>/.archgit/compare/<old content id or "none">-<new content id or
"none">-<limit>.json (content ids are immutable, so the cache never goes stale; CACHE_FORMAT is
written inside and a mismatch means "recompute"). A cache that can't be written is ignored.

pair(path, old, new, file) -> (old Drawing or None, new Drawing or None, info) for the picture:
  info = {"root", "file", "kind", "old": short id, "new": short id or "disk",
          "old_id": full commit id, "new_id": full commit id or None (disk),
          "old_sha": content id or None, "new_sha": content id or None}
  Raises CompareError(NOTE_...) when the file can't be read as objects (DWG, too big, missing
  library, unreadable), and CompareError when the file is in neither version.
object_status(old, new) -> {id: "added" | "removed" | "changed" | "moved" | "unchanged"} for
  every object of both drawings, by the same rules as diff_drawings (pure, no limit).

Details decided while implementing (Phase 4):
  - Summary wording: "(1 object now)" / "(1 object)" in the singular. A file-level entry says
    "<file>: <status> (<short reason>)." ("changed (only the file can be compared for DWG).");
    a "same" entry says "<file>: the same in both versions."; drawings over MAX_DRAWINGS add
    "N more drawings also changed." before the "Other files" line.
  - `file` that is not a drawing raises CompareError (compare and pair alike).
  - Only object-level results are cached (a "too big"/"no library"/"unreadable" answer is
    worked out again each time, so installing the library later helps at once).
  - Rhino hatches, SubDs, dimensions and leaders are drawn as their bbox rectangle (rhino3dm
    can't give their outlines); a closed mesh (no outer edges) too. Rhino blocks are drawn from
    their definition geometry, placed (nested blocks included); a block with no extent gets a
    zero-size bbox at its insertion point (DXF too).
  - Curves drawn as straight lines (linear / polyline curves, DXF paths without curves) keep
    their exact vertices; other curves are sampled to 64 segments.

------------------------------------------------------------------------------- FIX ROUND (Nov 2026)
Found on the pilot Mac: AutoCAD rewrites every DXF entity when it saves (extra subclass markers
and default codes, other number precision), so a raw-tag fingerprint called unchanged objects
"changed". New rules (they replace the DXF part of Obj.shape above):
  DXF Obj.shape = sha1 over a CANONICAL GEOMETRY tuple per type, numbers rounded to 6 decimals
  (drawing units), defaults normalised (extrusion (0,0,1), elevation 0, thickness 0, width 0,
  bulge 0 are the same whether written or not), never the file's tags:
    LINE start, end | POINT location | CIRCLE center, radius | ARC center, radius, start/end
    angle (degrees, mod 360) | ELLIPSE center, major axis, ratio, start/end param |
    LWPOLYLINE / POLYLINE closed flag + every vertex (x, y[, z], start width, end width, bulge) |
    SPLINE degree, closed, control points, fit points, knots, weights |
    TEXT text, insert, height, rotation, width factor, oblique, style, halign, valign, the
    alignment point only when halign/valign aren't 0 | MTEXT plain text (MText.plain_text(),
    so formatting codes AutoCAD adds don't count), insert, char height, width, rotation,
    attachment point, style | INSERT block name, insert, x/y/z scale, rotation, columns/rows
    + spacing, and every ATTRIB (tag, text, insert) | HATCH pattern name, solid fill, pattern
    scale/angle, every boundary path's vertices/edges | DIMENSION dimtype, defpoints
    (defpoint..defpoint5), text override, block name ignored | LEADER/MULTILEADER vertices +
    text | SOLID/TRACE/3DFACE the 4 vertices | anything else: the old tag fingerprint with the
    volatile codes left out (5, 330, 102 groups, 100, 360, 340, 8, 62, 420, 430, 6, 370).
  Hebrew/any text is compared exactly as stored (AutoCAD keeps it in visual order; a re-save
  doesn't change it), after Unicode NFC normalisation.
  Layer, colour, linetype, lineweight stay OUT of shape (layer is compared separately; colour etc.
  are attributes), as before. Rhino is unchanged (Encode()["data"] is stable across saves).
DWG through hidden copies (fix 2, see dwg_copies.py): a ".dwg" whose content id has a hidden DXF
  copy (dwg_copies.dxf_for(root, content id) -> bytes) is read from that copy and compared object by
  object like a DXF: entry kind stays "dwg", "via_copy": True, compared "objects". When either
  side lacks a copy: compared "file" as before, with note NOTE_DWG_NO_COPY. pair() does the same
  (so compare_picture draws DWGs that have copies). Added/deleted DWG: only the existing side
  needs a copy.
"rewritten" (every entry compared "objects"): True when the drawing had >= 5 objects on the old
  side and >= 60% of them are "changed" (not moved, not removed) - a sign the whole file was
  rewritten (e.g. converted); then the first summary line gets " Most of the drawing changed." added.

Details decided while implementing (FIX ROUND):
  - TEXT/ATTRIB placement: the insert point when the text is left-aligned (halign = valign = 0);
    "aligned"/"fit" (halign 3/5, valign 0): insert and alignment point; any other alignment:
    the alignment point only (AutoCAD works the insert out again from the font when it saves).
    Style, block, dimension style names are compared case-insensitively (as AutoCAD does).
  - Polyline vertices: a vertex without its own width has the polyline's constant / default
    width; LWPOLYLINE and 2D POLYLINE give the same fingerprint for the same vertices (z = the
    elevation). Polyface/polygon meshes: vertex locations + face indices. SPLINE weights that
    are all 1 count as no weights. ELLIPSE parameters mod 2 pi, a full ellipse is (0, 2 pi).
    Text: "\\U+05D0" escapes count as the letter. DIMENSION: dimtype without the "block is
    unique"/"text moved" bits, the empty text override = "<>", plus the rotation/oblique angle and
    dimension style. HATCH: solid fills ignore pattern scale/angle; boundary path flags and
    associativity are ignored. RAY/XLINE: start + direction. MULTILEADER: leader line vertices
    + plain text. An entity whose geometry can't be read falls back to the tag fingerprint (its
    float values rounded to 6 decimals too).
  - dxf_shape(entity, dxfversion) is public: drawing_merge uses it for block contents.
  - CACHE_FORMAT is 2 (results cached under the old raw-tag rule are worked out again).
  - DWG: dwg_copies.dxf_for raising anything (NotImplementedError while that part is missing)
    = no copy. A copy over MAX_BYTES -> NOTE_TOO_BIG. A DWG without copies keeps the saved-picture
    rule for "picture". DWG cache files end in "-dwg" ("<old>-<new>-<limit>-dwg.json").
    Summary for a DWG without copies: "<file>: changed (only the file can be compared for this
    DWG: it wasn't open in AutoCAD when the version was saved)." pair() adds "via_copy": True to
    info when it read copies and raises CompareError(NOTE_DWG_NO_COPY) without them. NOTE_DWG
    is kept (older screens/tests know it) but no longer given.
  - "rewritten" is set from the (cached) counts; the cache keeps the plain summary.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import math
import os
import re
import tempfile
import unicodedata
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import project
from .project import ProjectError
from .util import BridgeError

KINDS = {".3dm": "rhino", ".dxf": "dxf", ".dwg": "dwg"}
MAX_BYTES = 200 * 1024 * 1024
MAX_DRAWINGS = 10
LIST_LIMIT = 50
MAX_POINTS = 400_000
CACHE_FORMAT = 2         # 2: DXF shapes are geometric (FIX ROUND), old results recomputed

NOTE_DWG = ("DWG drawings can't be read without AutoCAD, so only the file is compared. "
            "The pictures saved with the versions show the difference.")
NOTE_TOO_BIG = "This drawing is too big to compare object by object (over 200 MB)."
NOTE_NO_LIBRARY = "Reading this kind of drawing isn't available on this computer."
NOTE_UNREADABLE = "This drawing couldn't be read, so only the file is compared."
NOTE_DWG_NO_COPY = ("This DWG version was saved while it wasn't open in AutoCAD, so only the file is "
                    "compared. Versions saved while it is open in AutoCAD compare object by object.")

# unit names used in Drawing.units and in summary lines
UNITS = ("mm", "cm", "m", "km", "in", "ft", "units")


class CompareError(BridgeError):
    """A plain-language problem comparing drawings, safe to show to the user."""


@dataclass
class Obj:
    id: str
    type: str
    layer: str
    name: str
    shape: str
    bbox: tuple[float, float, float, float, float, float] | None
    lines: list[list[tuple[float, float]]] = field(default_factory=list)


@dataclass
class Layer:
    id: str
    name: str
    color: str        # "#rrggbb"
    visible: bool
    locked: bool


@dataclass
class Drawing:
    kind: str                       # "rhino" | "dxf"
    units: str                      # one of UNITS
    objects: dict[str, Obj]         # by Obj.id
    layers: dict[str, Layer]        # by Layer.id


# ------------------------------------------------------------------ small helpers

_SEGMENTS = 64          # curve samples per curve
_MESH_FACES = 5000      # above this a mesh is drawn as its bbox rectangle
_STATUSES = ("added", "removed", "changed", "moved")
_PLURAL = {"mesh": "meshes", "text": "texts", "polysurface": "polysurfaces", "subd": "subds",
           "point cloud": "point clouds"}
_LAYER_WHAT = ("colour", "visibility", "lock")


def _sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "surrogatepass")).hexdigest()


def _hex(r, g, b) -> str:
    return "#%02x%02x%02x" % (int(r) & 255, int(g) & 255, int(b) & 255)


def _bbox_union(boxes):
    boxes = [b for b in boxes if b is not None]
    if not boxes:
        return None
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), min(b[2] for b in boxes),
            max(b[3] for b in boxes), max(b[4] for b in boxes), max(b[5] for b in boxes))


def _extent(boxes) -> float:
    u = _bbox_union(boxes)
    return 0.0 if u is None else max(u[3] - u[0], u[4] - u[1], u[5] - u[2])


def _rect(b) -> list[list[tuple[float, float]]]:
    return [[(b[0], b[1]), (b[3], b[1]), (b[3], b[4]), (b[0], b[4]), (b[0], b[1])]]


def _cross(b, size: float) -> list[list[tuple[float, float]]]:
    cx, cy, h = (b[0] + b[3]) / 2, (b[1] + b[4]) / 2, size / 2
    return [[(cx - h, cy), (cx + h, cy)], [(cx, cy - h), (cx, cy + h)]]


def _thin(pts: list, n: int = _SEGMENTS) -> list:
    """At most n segments, keeping both ends."""
    if len(pts) <= n + 1:
        return pts
    step = (len(pts) - 1) / n
    return [pts[round(i * step)] for i in range(n + 1)]


def _finish(objs: list[Obj], raw: dict[str, tuple[str, list]]) -> None:
    """Turn each object's raw plan lines into Obj.lines: crosses for "cross" objects (1% of the
    drawing extent), bbox rectangles for "rect" ones and after MAX_POINTS points in total."""
    size = _extent(o.bbox for o in objs) * 0.01 or 1.0
    total = 0
    for o in objs:
        how, lines = raw.get(o.id, ("rect", []))
        if o.bbox is None:
            o.lines = []
            continue
        if how == "cross":
            lines = _cross(o.bbox, size)
        elif how == "rect" or not lines:
            lines = _rect(o.bbox)
        n = sum(len(pl) for pl in lines)
        if total + n > MAX_POINTS:
            lines, n = _rect(o.bbox), 5
        total += n
        o.lines = [[(float(x), float(y)) for x, y in pl] for pl in lines]


def load(kind: str, data: bytes) -> Drawing:
    """Read a drawing's bytes (kind "rhino" or "dxf"; DXF may be ASCII or binary).
    Raises CompareError(NOTE_NO_LIBRARY) if rhino3dm/ezdxf can't be imported,
    CompareError(NOTE_UNREADABLE) if the bytes aren't a readable drawing."""
    if kind == "rhino":
        return _load_rhino(data)
    if kind == "dxf":
        return _load_dxf(data)
    raise CompareError(NOTE_UNREADABLE)


# ------------------------------------------------------------------ Rhino

_RHINO_UNITS = {"Millimeters": "mm", "Centimeters": "cm", "Meters": "m", "Kilometers": "km",
                "Inches": "in", "Feet": "ft"}


def _load_rhino(data: bytes) -> Drawing:
    try:
        import rhino3dm
    except ImportError:
        raise CompareError(NOTE_NO_LIBRARY) from None
    try:
        f = rhino3dm.File3dm.FromByteArray(bytes(data))
    except Exception:  # noqa: BLE001 - any failure of the reader = unreadable
        f = None
    if f is None:
        raise CompareError(NOTE_UNREADABLE)
    try:
        return _read_rhino(rhino3dm, f)
    except CompareError:
        raise
    except Exception:  # noqa: BLE001
        raise CompareError(NOTE_UNREADABLE) from None


def _read_rhino(r, f) -> Drawing:
    units = _RHINO_UNITS.get(getattr(f.Settings.ModelUnitSystem, "name", ""), "units")
    layers: dict[str, Layer] = {}
    by_index: dict[int, str] = {}
    for la in f.Layers:
        name = la.FullPath or la.Name or ""
        c = la.Color
        visible = getattr(la, "IsVisible", None)
        visible = la.Visible if visible is None else visible
        layers[str(la.Id)] = Layer(str(la.Id), name, _hex(c[0], c[1], c[2]), bool(visible),
                                   bool(getattr(la, "IsLocked", la.Locked)))
        by_index[la.Index] = name
    idefs = {str(d.Id): d for d in f.InstanceDefinitions}
    page = r.ActiveSpace.PageSpace
    objs: list[Obj] = []
    raw: dict[str, tuple[str, list]] = {}
    for o in f.Objects:
        a, g = o.Attributes, o.Geometry
        if g is None or a.IsInstanceDefinitionObject or a.ActiveSpace == page:
            continue
        oid = str(a.Id)
        typ = _rhino_type(r, g)
        name = a.Name or ""
        if typ == "block":
            d = idefs.get(str(g.ParentIdefId))
            name = d.Name if d is not None else name
            parts = _block_parts(r, f, idefs, g, 0)
            bbox = _bbox_union(_rhino_bbox(p) for p in parts)
            if bbox is None:
                pt = r.Point3d(0, 0, 0)
                pt.Transform(g.Xform)
                bbox = (pt.X, pt.Y, pt.Z, pt.X, pt.Y, pt.Z)
            lines = [pl for p in parts for pl in _rhino_lines(r, p, _rhino_type(r, p))[1]]
            raw[oid] = ("lines", lines) if lines else ("cross", [])
        else:
            bbox = _rhino_bbox(g)
            raw[oid] = _rhino_lines(r, g, typ)
        shape = _sha1(json.dumps(g.Encode()["data"], sort_keys=True))
        objs.append(Obj(oid, typ, by_index.get(a.LayerIndex, ""), name, shape, bbox))
    _finish(objs, raw)
    return Drawing("rhino", units, {o.id: o for o in objs}, layers)


def _cls(r, *names):
    return tuple(c for c in (getattr(r, n, None) for n in names) if isinstance(c, type))


def _rhino_type(r, g) -> str:
    def isa(*names):
        cs = _cls(r, *names)
        return bool(cs) and isinstance(g, cs)
    if isa("LineCurve"):
        return "line"
    if isa("PolylineCurve"):
        return "polyline"
    if isa("Curve"):
        if g.IsCircle():
            return "circle"
        if g.IsArc():
            return "arc"
        if g.IsLinear():
            return "line"
        if g.IsPolyline():
            return "polyline"
        return "curve"
    if isa("Brep"):
        return "surface" if len(g.Faces) <= 1 else "polysurface"
    if isa("Extrusion"):
        return "extrusion"
    if isa("Surface"):
        return "surface"
    if isa("Mesh"):
        return "mesh"
    if isa("SubD"):
        return "subd"
    if isa("PointCloud"):
        return "point cloud"
    if isa("Point"):
        return "point"
    if isa("Text"):
        return "text"
    if isa("Leader"):
        return "leader"
    if isa("Dimension", "Centermark", "DimLinear", "DimAngular", "DimRadial", "DimOrdinate"):
        return "dimension"
    if isa("Hatch"):
        return "hatch"
    if isa("InstanceReference"):
        return "block"
    if isa("TextDot"):
        return "text dot"
    return getattr(g.ObjectType, "name", type(g).__name__).lower()


def _rhino_bbox(g):
    try:
        b = g.GetBoundingBox()
    except Exception:  # noqa: BLE001
        return None
    if b is None or not b.IsValid:
        return None
    return (b.Min.X, b.Min.Y, b.Min.Z, b.Max.X, b.Max.Y, b.Max.Z)


def _block_parts(r, f, idefs, ref, depth: int) -> list:
    """The geometry of a block instance, placed (nested blocks included, 8 levels deep)."""
    d = idefs.get(str(ref.ParentIdefId))
    if d is None or depth > 8:
        return []
    out = []
    for gid in d.GetObjectIds():
        o = f.Objects.FindId(str(gid))
        if o is None or o.Geometry is None:
            continue
        g = o.Geometry
        parts = _block_parts(r, f, idefs, g, depth + 1) if _rhino_type(r, g) == "block" \
            else [g.Duplicate()]
        for p in parts:
            p.Transform(ref.Xform)
            out.append(p)
    return out


def _curve_pts(c) -> list[tuple[float, float]]:
    if c.IsLinear():
        a, b = c.PointAtStart, c.PointAtEnd
        return [(a.X, a.Y), (b.X, b.Y)]
    if c.IsPolyline():
        pl = c.TryGetPolyline()
        pts = [(pl[i].X, pl[i].Y) for i in range(len(pl))] if pl is not None else []
        if 2 <= len(pts):
            return pts
    d = c.Domain
    t0, t1 = d.T0, d.T1
    out = []
    for i in range(_SEGMENTS + 1):
        p = c.PointAt(t0 + (t1 - t0) * i / _SEGMENTS)
        out.append((p.X, p.Y))
    return out


def _brep_lines(brep) -> list:
    return [_curve_pts(e) for e in brep.Edges]


def _mesh_lines(g) -> tuple[str, list]:
    n = len(g.Faces)
    if n > _MESH_FACES:
        return "rect", []
    count: dict[tuple[int, int], int] = {}
    for i in range(n):
        f = list(g.Faces[i])
        idx = f[:3] if len(f) < 4 or f[2] == f[3] else f[:4]
        for k in range(len(idx)):
            e = tuple(sorted((idx[k], idx[(k + 1) % len(idx)])))
            count[e] = count.get(e, 0) + 1
    v = g.Vertices
    lines = [[(v[a].X, v[a].Y), (v[b].X, v[b].Y)] for (a, b), c in count.items() if c == 1]
    return ("lines", lines) if lines else ("rect", [])


def _rhino_lines(r, g, typ: str) -> tuple[str, list]:
    """("lines"|"cross"|"rect", polylines) for one geometry."""
    try:
        if typ in ("line", "polyline", "arc", "circle", "curve"):
            return "lines", [_curve_pts(g)]
        if typ in ("surface", "polysurface"):
            brep = g if isinstance(g, r.Brep) else r.Brep.CreateFromSurface(g)
            return "lines", _brep_lines(brep)
        if typ == "extrusion":
            return "lines", _brep_lines(g.ToBrep(False))
        if typ == "mesh":
            return _mesh_lines(g)
    except Exception:  # noqa: BLE001 - odd geometry: draw its bbox rectangle
        return "rect", []
    if typ in ("text", "point", "point cloud", "text dot"):
        return "cross", []
    return "rect", []      # hatch, subd, dimension, leader, ...: their bbox rectangle


# ------------------------------------------------------------------ DXF

_DXF_UNITS = {4: "mm", 5: "cm", 6: "m", 7: "km", 1: "in", 2: "ft"}
_DXF_TYPES = {"LINE": "line", "LWPOLYLINE": "polyline", "POLYLINE": "polyline", "ARC": "arc",
              "CIRCLE": "circle", "ELLIPSE": "ellipse", "SPLINE": "spline", "TEXT": "text",
              "MTEXT": "text", "LEADER": "leader", "MULTILEADER": "leader", "MLEADER": "leader",
              "HATCH": "hatch", "INSERT": "block", "POINT": "point", "SOLID": "solid",
              "TRACE": "solid", "3DFACE": "solid", "MESH": "mesh", "POLYFACE": "mesh",
              "3DSOLID": "solid", "BODY": "solid", "REGION": "solid"}
_DROP = {5, 330, 100, 360, 340, 8, 62, 420, 430, 6, 370}


def _load_dxf(data: bytes) -> Drawing:
    try:
        import ezdxf  # noqa: F401
        from ezdxf import bbox as ebbox
        from ezdxf import disassemble, recover
        from ezdxf.colors import aci2rgb
        from ezdxf.document import Drawing as DxfDoc
        from ezdxf.lldxf.tagger import binary_tags_loader
        from ezdxf.lldxf.tagwriter import TagCollector
    except ImportError:
        raise CompareError(NOTE_NO_LIBRARY) from None
    try:
        data = bytes(data)
        if data.startswith(b"AutoCAD Binary DXF"):
            doc = DxfDoc.load(binary_tags_loader(data))
        else:
            doc, _auditor = recover.read(io.BytesIO(data))
        msp = doc.modelspace()
    except Exception:  # noqa: BLE001 - anything the reader can't take = unreadable
        raise CompareError(NOTE_UNREADABLE) from None
    try:
        units = _DXF_UNITS.get(int(doc.header.get("$INSUNITS", 0) or 0), "units")
    except (TypeError, ValueError):
        units = "units"
    layers: dict[str, Layer] = {}
    for la in doc.layers:
        rgb = la.rgb if la.has_dxf_attrib("true_color") else None
        if rgb is None:
            rgb = aci2rgb(min(255, max(1, abs(int(la.dxf.get("color", 7))))))
        lid = str(la.dxf.handle)
        layers[lid] = Layer(lid, la.dxf.name, _hex(*rgb), bool(la.is_on() and not la.is_frozen()),
                            bool(la.is_locked()))
    cache = ebbox.Cache()
    objs: list[Obj] = []
    raw: dict[str, tuple[str, list]] = {}
    for e in msp:
        oid = str(e.dxf.get("handle", "") or id(e))
        typ = _dxf_type(e)
        name = str(e.dxf.get("name", "")) if e.dxftype() == "INSERT" else ""
        shape = dxf_shape(e, doc.dxfversion, TagCollector)
        try:
            bb = ebbox.extents([e], cache=cache)
            box = (bb.extmin.x, bb.extmin.y, bb.extmin.z, bb.extmax.x, bb.extmax.y,
                   bb.extmax.z) if bb.has_data else None
        except Exception:  # noqa: BLE001
            box = None
        if box is None and e.dxftype() == "INSERT":
            p = e.dxf.get("insert")
            box = None if p is None else (p[0], p[1], p[2], p[0], p[1], p[2])
        objs.append(Obj(oid, typ, str(e.dxf.get("layer", "0")), name, shape, box))
        raw[oid] = _dxf_lines(disassemble, e, typ, box)
    _finish(objs, raw)
    return Drawing("dxf", units, {o.id: o for o in objs}, layers)


def _dxf_type(e) -> str:
    t = e.dxftype()
    if t == "POLYLINE":
        try:
            if e.get_mode() in ("AcDbPolyFaceMesh", "AcDbPolygonMesh"):
                return "mesh"
        except Exception:  # noqa: BLE001
            pass
    if "DIMENSION" in t:
        return "dimension"
    return _DXF_TYPES.get(t, t.lower())


def _tag_value(value) -> str:
    """A tag value as text, numbers rounded like the geometry (other precision = same)."""
    if isinstance(value, float):
        return repr(_n(value))
    if isinstance(value, (tuple, list)) or hasattr(value, "__iter__") and not isinstance(value, str):
        try:
            return repr(tuple(_n(v) for v in value))
        except (TypeError, ValueError):
            pass
    return _txt(str(value))


def _shape_text(tags) -> str:
    """The fallback fingerprint: the entity's tags without the volatile codes (handles, owner,
    102 groups, subclass markers, pointers, layer and look)."""
    out, depth = [], 0
    for tag in tags:
        code, value = tag[0], tag[1]
        if code == 102:
            v = str(value)
            if v.startswith("{"):
                depth += 1
            elif v.startswith("}"):
                depth = max(0, depth - 1)
            continue
        if depth or code in _DROP:
            continue
        out.append(f"{code}\t{_tag_value(value)}")
    return "\n".join(out)


# --- the canonical geometry of a DXF entity (FIX ROUND): numbers rounded, defaults normalised

_UNICODE_ESC = re.compile(r"\\U\+([0-9A-Fa-f]{4})")
_Z = (0.0, 0.0, 1.0)


def _n(x) -> float:
    v = round(float(x), 6)
    return 0.0 if v == 0 else v


def _p(v) -> tuple:
    c = [float(x) for x in tuple(v)[:3]]
    return tuple(_n(x) for x in c + [0.0] * (3 - len(c)))


def _ang(a) -> float:
    v = round(float(a) % 360.0, 6)
    return 0.0 if v in (0.0, 360.0) else v


def _txt(s) -> str:
    """Text as stored, \\U+XXXX escapes decoded, Unicode NFC (Hebrew stays in its order)."""
    s = _UNICODE_ESC.sub(lambda m: chr(int(m.group(1), 16)), str(s or ""))
    return unicodedata.normalize("NFC", s)


def _g(e, name, default=0.0):
    v = e.dxf.get(name, None)
    return default if v is None else v


def _ext(e) -> tuple:
    return _p(_g(e, "extrusion", _Z))


def _thick(e) -> float:
    return _n(_g(e, "thickness", 0.0))


def _text_anchor(e) -> list:
    """TEXT/ATTRIB placement: the insert point when left-aligned, the alignment point when the
    text is aligned by it (AutoCAD recomputes the insert from the font then), both for
    "aligned"/"fit" text (halign 3/5)."""
    h, v = int(_g(e, "halign", 0)), int(_g(e, "valign", 0))
    ins = _p(_g(e, "insert", (0, 0, 0)))
    if h == 0 and v == 0:
        return [h, v, ins]
    al = _p(_g(e, "align_point", ins))
    return [h, v, ins, al] if h in (3, 5) and v == 0 else [h, v, al]


def _text_geom(e) -> list:
    return [_txt(_g(e, "text", "")), _text_anchor(e), _n(_g(e, "height", 1.0)),
            _ang(_g(e, "rotation", 0.0)), _n(_g(e, "width", 1.0)), _ang(_g(e, "oblique", 0.0)),
            str(_g(e, "style", "Standard")).casefold(), int(_g(e, "text_generation_flag", 0)),
            _thick(e), _ext(e)]


def _vertices(pts, closed: bool, default_w=(0.0, 0.0)) -> list:
    """Polyline vertices as (x, y, z, start width, end width, bulge); a vertex without its own
    width has the polyline's (constant / default) width."""
    out = []
    for x, y, z, sw, ew, b in pts:
        if not (sw or ew):
            sw, ew = default_w
        out.append((_n(x), _n(y), _n(z), _n(sw), _n(ew), _n(b)))
    return [bool(closed), out]


def _g_lwpolyline(e):
    z = float(_g(e, "elevation", 0.0))
    cw = float(_g(e, "const_width", 0.0))
    pts = [(x, y, z, s, w, b) for x, y, s, w, b in e.get_points("xyseb")]
    return _vertices(pts, e.closed, (cw, cw)) + [False, _thick(e), _ext(e)]


def _g_polyline(e):
    mode = e.get_mode()
    if mode in ("AcDbPolyFaceMesh", "AcDbPolygonMesh"):
        vs = [(int(_g(v, "flags", 0)) & 192, _p(_g(v, "location", (0, 0, 0))),
               [int(_g(v, f"vtx{i}", 0)) for i in range(4)]) for v in e.vertices]
        return ["mesh", mode, int(_g(e, "flags", 0)) & 33, int(_g(e, "m_count", 0)),
                int(_g(e, "n_count", 0)), vs]
    is3d = mode == "AcDb3dPolyline"
    z = float(_p(_g(e, "elevation", (0, 0, 0)))[2])
    pts = []
    for v in e.vertices:
        loc = _p(_g(v, "location", (0, 0, 0)))
        pts.append((loc[0], loc[1], loc[2] if is3d else z, float(_g(v, "start_width", 0.0)),
                    float(_g(v, "end_width", 0.0)), float(_g(v, "bulge", 0.0))))
    dw = (float(_g(e, "default_start_width", 0.0)), float(_g(e, "default_end_width", 0.0)))
    return _vertices(pts, e.is_closed, dw) + [is3d, _thick(e), _ext(e)]


def _g_spline(e):
    w = [_n(x) for x in e.weights]
    if all(x == 1.0 for x in w):
        w = []
    return [int(_g(e, "degree", 3)), bool(int(_g(e, "flags", 0)) & 1),
            [_p(c) for c in e.control_points], [_p(c) for c in e.fit_points],
            [_n(k) for k in e.knots], w, _ext(e)]


def _g_mtext(e):
    return [_txt(e.plain_text()), _p(_g(e, "insert", (0, 0, 0))), _n(_g(e, "char_height", 1.0)),
            _n(_g(e, "width", 0.0)), _ang(e.get_rotation()), int(_g(e, "attachment_point", 1)),
            str(_g(e, "style", "Standard")).casefold(), _ext(e)]


def _g_insert(e):
    atts = sorted([str(_g(a, "tag", "")), _txt(_g(a, "text", "")), _text_anchor(a)]
                  for a in e.attribs)
    return [str(_g(e, "name", "")).casefold(), _p(_g(e, "insert", (0, 0, 0))),
            _n(_g(e, "xscale", 1.0)), _n(_g(e, "yscale", 1.0)), _n(_g(e, "zscale", 1.0)),
            _ang(_g(e, "rotation", 0.0)), int(_g(e, "column_count", 1)),
            int(_g(e, "row_count", 1)), _n(_g(e, "column_spacing", 0.0)),
            _n(_g(e, "row_spacing", 0.0)), _ext(e), atts]


def _edge(ed) -> list:
    t = type(ed).__name__
    if t == "LineEdge":
        return ["line", _p(ed.start), _p(ed.end)]
    if t == "ArcEdge":
        return ["arc", _p(ed.center), _n(ed.radius), _ang(ed.start_angle), _ang(ed.end_angle),
                bool(ed.ccw)]
    if t == "EllipseEdge":
        return ["ellipse", _p(ed.center), _p(ed.major_axis), _n(ed.ratio), _ang(ed.start_angle),
                _ang(ed.end_angle), bool(ed.ccw)]
    return ["spline", int(ed.degree), [_p(c) for c in ed.control_points],
            [_n(k) for k in ed.knot_values], [_n(w) for w in ed.weights],
            [_p(c) for c in ed.fit_points]]


def _g_hatch(e):
    paths = []
    for path in e.paths:
        if hasattr(path, "vertices"):
            paths.append(["polyline", bool(path.is_closed),
                          [(_n(v[0]), _n(v[1]), _n(v[2] if len(v) > 2 else 0)) for v in path.vertices]])
        else:
            paths.append(["edges", [_edge(ed) for ed in path.edges]])
    solid = bool(int(_g(e, "solid_fill", 0)))
    look = [] if solid else [_n(_g(e, "pattern_scale", 1.0)), _ang(_g(e, "pattern_angle", 0.0))]
    return [str(_g(e, "pattern_name", "")).casefold(), solid, look,
            _n(_p(_g(e, "elevation", (0, 0, 0)))[2]), _ext(e), paths]


def _g_dimension(e):
    text = _txt(_g(e, "text", ""))
    pts = [_p(_g(e, "defpoint", (0, 0, 0)))] + \
          [_p(_g(e, f"defpoint{i}", (0, 0, 0))) for i in range(2, 6)]
    return [int(_g(e, "dimtype", 0)) & 0x4F, pts, text or "<>", _ang(_g(e, "angle", 0.0)),
            _ang(_g(e, "oblique_angle", 0.0)), str(_g(e, "dimstyle", "Standard")).casefold(),
            _ext(e)]


def _g_leader(e):
    return [[_p(v) for v in e.vertices], int(_g(e, "has_arrowhead", 1)), int(_g(e, "path_type", 0)),
            str(_g(e, "dimstyle", "Standard")).casefold(), _ext(e)]


def _g_multileader(e):
    from ezdxf.tools.text import plain_mtext
    lines = [[_p(v) for v in line.vertices]
             for leader in e.context.leaders for line in leader.lines]
    text = plain_mtext(e.get_mtext_content()) if e.has_mtext_content else ""
    return [lines, _txt(text)]


def _g_solid(e):
    v2 = _g(e, "vtx2", (0, 0, 0))
    pts = [_p(_g(e, "vtx0", (0, 0, 0))), _p(_g(e, "vtx1", (0, 0, 0))), _p(v2),
           _p(_g(e, "vtx3", v2))]
    if e.dxftype() == "3DFACE":
        return pts + [int(_g(e, "invisible_edges", 0))]
    return pts + [_thick(e), _ext(e)]


_GEOM = {
    "LINE": lambda e: [_p(_g(e, "start", (0, 0, 0))), _p(_g(e, "end", (0, 0, 0))), _thick(e),
                       _ext(e)],
    "POINT": lambda e: [_p(_g(e, "location", (0, 0, 0))), _thick(e), _ext(e)],
    "CIRCLE": lambda e: [_p(_g(e, "center", (0, 0, 0))), _n(_g(e, "radius", 1.0)), _thick(e),
                         _ext(e)],
    "ARC": lambda e: [_p(_g(e, "center", (0, 0, 0))), _n(_g(e, "radius", 1.0)),
                      _ang(_g(e, "start_angle", 0.0)), _ang(_g(e, "end_angle", 360.0)),
                      _thick(e), _ext(e)],
    "ELLIPSE": lambda e: [_p(_g(e, "center", (0, 0, 0))), _p(_g(e, "major_axis", (1, 0, 0))),
                          _n(_g(e, "ratio", 1.0)),
                          *_params(_g(e, "start_param", 0.0), _g(e, "end_param", math.tau)),
                          _ext(e)],
    "LWPOLYLINE": _g_lwpolyline,
    "POLYLINE": _g_polyline,
    "SPLINE": _g_spline,
    "TEXT": _text_geom,
    "MTEXT": _g_mtext,
    "INSERT": _g_insert,
    "HATCH": _g_hatch,
    "LEADER": _g_leader,
    "MULTILEADER": _g_multileader,
    "SOLID": _g_solid, "TRACE": _g_solid, "3DFACE": _g_solid,
    "RAY": lambda e: [_p(_g(e, "start", (0, 0, 0))), _p(_g(e, "unit_vector", (1, 0, 0)))],
    "XLINE": lambda e: [_p(_g(e, "start", (0, 0, 0))), _p(_g(e, "unit_vector", (1, 0, 0)))],
}


def _params(a, b) -> list:
    """Ellipse start/end parameters, mod 2 pi; a full ellipse is always (0, 2 pi)."""
    a, b = float(a), float(b)
    if abs((b - a) - math.tau) < 1e-9 or abs(b - a) < 1e-12:
        return [0.0, _n(math.tau)]
    return [_n(a % math.tau), _n(b % math.tau)]


def dxf_geometry(e):
    """The canonical geometry list of a DXF entity (see FIX ROUND), or None when its type has
    no geometry rule (then the tag fingerprint is used)."""
    t = e.dxftype()
    fn = _GEOM.get(t) or (_g_dimension if "DIMENSION" in t else None)
    if t == "MLEADER":
        fn = _g_multileader
    return None if fn is None else [t if t not in ("LWPOLYLINE", "POLYLINE") else "POLYLINE",
                                    fn(e)]


def dxf_shape(e, dxfversion: str, collector=None) -> str:
    """Obj.shape of one DXF entity: sha1 of its canonical geometry, or of its tag fingerprint
    when its type has no rule or the geometry can't be read."""
    try:
        geom = dxf_geometry(e)
    except Exception:  # noqa: BLE001 - odd entity: fall back to its tags
        geom = None
    if geom is not None:
        return _sha1(json.dumps(geom, ensure_ascii=False))
    if collector is None:
        from ezdxf.lldxf.tagwriter import TagCollector as collector
    tc = collector(dxfversion=dxfversion)
    try:
        e.export_dxf(tc)
    except Exception:  # noqa: BLE001
        pass
    return _sha1(_shape_text(tc.tags))


def _dxf_lines(disassemble, e, typ: str, box) -> tuple[str, list]:
    if typ in ("text", "point"):
        return "cross", []
    lines: list = []
    try:
        dist = max(1e-9, (_extent([box]) if box else 1.0) / 1000)
        for prim in disassemble.to_primitives(disassemble.recursive_decompose([e])):
            if prim.is_empty:
                continue
            mesh = prim.mesh
            if mesh is not None:
                if len(mesh.faces) > _MESH_FACES:
                    return "rect", []
                v = mesh.vertices
                for face in mesh.faces:
                    pts = [(v[i].x, v[i].y) for i in face]
                    lines.append(pts + pts[:1])
                continue
            path = prim.path
            if path is None:
                pts = [(p.x, p.y) for p in prim.vertices()]
                if pts:
                    lines.append(pts)
                continue
            for sp in path.sub_paths():
                if sp.has_curves:
                    pts = _thin([(p.x, p.y) for p in sp.flattening(dist)])
                else:
                    pts = [(p.x, p.y) for p in sp.control_vertices()]
                if len(pts) == 1:
                    pts = pts * 2
                if pts:
                    lines.append(pts)
    except Exception:  # noqa: BLE001 - odd entity: draw its bbox rectangle
        return "rect", []
    if not lines:
        return ("cross", []) if typ == "block" else ("rect", [])
    return "lines", lines


# ------------------------------------------------------------------ the diff

def _tol(old: Drawing | None, new: Drawing | None) -> float:
    boxes = [o.bbox for d in (old, new) if d is not None for o in d.objects.values()]
    return 1e-6 * max(1.0, _extent(boxes))


def _layer_key(d: Drawing | None):
    """Layer name -> layer id, so an object on a renamed layer is still on the same layer."""
    if d is None:
        return {}
    return {la.name: la.id for la in d.layers.values()}


def _classify(o: Obj, n: Obj, tol: float, okeys: dict | None = None,
              nkeys: dict | None = None) -> tuple[str, list[str], list[float] | None]:
    ol = (okeys or {}).get(o.layer, ("name", o.layer))
    nl = (nkeys or {}).get(n.layer, ("name", n.layer))
    what = [w for w, a, b in (("shape", o.shape, n.shape), ("layer", ol, nl),
                              ("name", o.name, n.name)) if a != b]
    if not what:
        return "unchanged", [], None
    if "shape" in what and o.bbox is not None and n.bbox is not None:
        size_same = all(abs((n.bbox[i + 3] - n.bbox[i]) - (o.bbox[i + 3] - o.bbox[i])) <= tol
                        for i in range(3))
        by = [n.bbox[i] - o.bbox[i] for i in range(3)]
        if size_same and any(abs(x) > tol for x in by):
            return "moved", [w for w in what if w != "shape"], by
    return "changed", what, None


def _statuses(old: Drawing | None, new: Drawing | None):
    """[(status, obj, what, by)] for every object of both drawings (obj = new one, old if
    removed)."""
    oo = old.objects if old is not None else {}
    no = new.objects if new is not None else {}
    tol = _tol(old, new)
    okeys, nkeys = _layer_key(old), _layer_key(new)
    out = []
    for oid, n in no.items():
        o = oo.get(oid)
        if o is None:
            out.append(("added", n, [], None))
        else:
            st, what, by = _classify(o, n, tol, okeys, nkeys)
            out.append((st, n, what, by))
    now = {la.id: la.name for la in new.layers.values()} if new is not None else {}
    for oid, o in oo.items():
        if oid not in no:
            lid = okeys.get(o.layer)
            if lid in now and now[lid] != o.layer:      # its layer was renamed since
                o = replace(o, layer=now[lid])
            out.append(("removed", o, [], None))
    return out


def object_status(old: Drawing | None, new: Drawing | None) -> dict[str, str]:
    """See the module docstring. Pure."""
    return {obj.id: st for st, obj, _w, _b in _statuses(old, new)}


def _plural(word: str, n: int) -> str:
    if n == 1:
        return word
    return _PLURAL.get(word, word + "s")


def _num(x: float) -> str:
    s = f"{round(x, 3):.3f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _and(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def _group(rows, key: str) -> list[dict]:
    acc: dict[str, dict] = {}
    for st, obj, _w, _b in rows:
        if st == "unchanged":
            continue
        k = getattr(obj, key)
        e = acc.setdefault(k, {key: k, "added": 0, "removed": 0, "changed": 0, "moved": 0})
        e[st] += 1
    return sorted(acc.values(), key=lambda e: (-sum(e[s] for s in _STATUSES), e[key]))


def _layer_diff(old: Drawing | None, new: Drawing | None) -> dict:
    ol = old.layers if old is not None else {}
    nl = new.layers if new is not None else {}
    added = sorted(la.name for lid, la in nl.items() if lid not in ol)
    removed = sorted(la.name for lid, la in ol.items() if lid not in nl)
    renamed, changed = [], []
    for lid, n in nl.items():
        o = ol.get(lid)
        if o is None:
            continue
        if o.name != n.name:
            renamed.append({"from": o.name, "to": n.name})
        what = [w for w, a, b in (("colour", o.color.lower(), n.color.lower()),
                                  ("visibility", o.visible, n.visible),
                                  ("lock", o.locked, n.locked)) if a != b]
        if what:
            changed.append({"layer": n.name, "what": what})
    renamed.sort(key=lambda e: (e["to"], e["from"]))
    changed.sort(key=lambda e: e["layer"])
    return {"added": added, "removed": removed, "renamed": renamed, "changed": changed}


def _layer_line(layer: str, rows, units: str) -> str:
    parts = []
    for st in ("added", "moved", "changed", "removed"):
        types: dict[str, list] = {}
        for s, obj, _w, by in rows:
            if s == st and obj.layer == layer:
                types.setdefault(obj.type, []).append(by)
        for typ, bys in sorted(types.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            text = f"{len(bys)} {_plural(typ, len(bys))} {st}"
            if st == "moved":
                ds = [round(math.sqrt(sum(x * x for x in b)), 3) for b in bys]
                text += f" {'up to ' if len(set(ds)) > 1 else ''}{_num(max(ds))} {units}"
            parts.append(text)
    return f"{layer}: {', '.join(parts)}."


def _summary(counts: dict, after: int, layers: dict, by_layer: list, rows, units: str) -> list:
    word = "object" if after == 1 else "objects"
    parts = [f"{counts[s]} {s}" for s in ("added", "moved", "changed", "removed") if counts[s]]
    lines = [f"{', '.join(parts)} ({after} {word} now)." if parts
             else f"Nothing changed in the drawing ({after} {word})."]
    if layers["added"]:
        lines.append(f"Layers added: {', '.join(layers['added'])}.")
    if layers["removed"]:
        lines.append(f"Layers removed: {', '.join(layers['removed'])}.")
    lines += [f"Layer renamed: {e['from']} -> {e['to']}." for e in layers["renamed"]]
    lines += [f"Layer {e['layer']}: {_and(e['what'])} changed." for e in layers["changed"]]
    for e in by_layer:
        if len(lines) >= 8:
            break
        lines.append(_layer_line(e["layer"], rows, units))
    return lines[:8]


def diff_drawings(old: Drawing | None, new: Drawing | None, limit: int = LIST_LIMIT) -> dict:
    """See the module docstring ("the diff"). Pure: no files, no project."""
    limit = max(0, int(limit))
    rows = _statuses(old, new)
    counts = {s: 0 for s in (*_STATUSES, "unchanged")}
    lists: dict[str, list] = {s: [] for s in _STATUSES}
    for st, obj, what, by in rows:
        counts[st] += 1
        if st == "unchanged":
            continue
        e = {"id": obj.id, "type": obj.type, "layer": obj.layer, "name": obj.name}
        if st in ("changed", "moved"):
            e["what"] = list(what)
        if st == "moved":
            e["by"] = [round(x, 3) for x in by]
            e["distance"] = round(math.sqrt(sum(x * x for x in by)), 3)
        lists[st].append(e)
    more = False
    for st in _STATUSES:
        lists[st].sort(key=lambda e: (e["layer"], e["type"], e["id"]))
        if len(lists[st]) > limit:
            lists[st], more = lists[st][:limit], True
    units = (new or old).units if (new or old) is not None else "units"
    after = len(new.objects) if new is not None else 0
    layers = _layer_diff(old, new)
    by_layer = _group(rows, "layer")
    return {"units": units,
            "objects_before": len(old.objects) if old is not None else 0,
            "objects_after": after,
            "counts": counts,
            "by_layer": by_layer,
            "by_type": _group(rows, "type"),
            "layers": layers,
            "objects": lists,
            "more": more,
            "summary": _summary(counts, after, layers, by_layer, rows, units)}


# ------------------------------------------------------------------ compare() / pair()

def _rel(file: str) -> str:
    return (file or "").replace("\\", "/").strip().strip("/")


def _kind(file: str) -> str | None:
    return KINDS.get(os.path.splitext(file)[1].lower())


def _read(path: str, version: dict, file: str, kind: str) -> Drawing:
    """Read and load one version of a drawing; CompareError(NOTE_...) when it can't be."""
    try:
        data = project.read_file(path, version["id"] or "", file, MAX_BYTES)
    except ProjectError as e:
        msg = str(e)
        if msg.startswith("too big:"):
            raise CompareError(NOTE_TOO_BIG) from None
        if msg == project.CONTENT_THINNED:
            raise CompareError(project.CONTENT_THINNED) from None
        raise
    return load(kind, data)


def _cache_file(root: str, old_sha, new_sha, limit: int, kind: str = "") -> Path:
    tail = "-dwg" if kind == "dwg" else ""      # a DWG is read through its copies
    return (Path(root) / project.REPO_DIR / "compare"
            / f"{old_sha or 'none'}-{new_sha or 'none'}-{int(limit)}{tail}.json")


def _cache_get(p: Path):
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and data.get("format") == CACHE_FORMAT \
            and isinstance(data.get("diff"), dict):
        return data["diff"]
    return None


def _cache_put(p: Path, diff: dict) -> None:
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=p.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"format": CACHE_FORMAT, "diff": diff}, f, ensure_ascii=False)
            os.replace(tmp, p)
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
    except OSError:
        pass


def _has_picture(root: str, version: dict, file: str) -> bool:
    if not version["id"]:
        return False
    from . import version_pictures
    try:
        return any(e.get("file") == file for e in version_pictures.stored(root, version["id"]))
    except Exception:  # noqa: BLE001 - no picture index = no picture
        return False


_FILE_REASON = {NOTE_DWG: "only the file can be compared for DWG",
                NOTE_DWG_NO_COPY: "only the file can be compared for this DWG: it wasn't open in "
                                  "AutoCAD when the version was saved",
                NOTE_TOO_BIG: "too big to compare object by object",
                NOTE_NO_LIBRARY: "this kind of drawing can't be read on this computer",
                NOTE_UNREADABLE: "it couldn't be read, so only the file is compared",
                project.CONTENT_THINNED: "the old contents were thinned out to save space"}
REWRITTEN = " Most of the drawing changed."


def _dwg_copy(root: str, sha) -> bytes | None:
    """The hidden DXF copy of a DWG version (dwg_copies), or None (also while that part isn't
    there yet, or on any problem reading it)."""
    from . import dwg_copies
    try:
        data = dwg_copies.dxf_for(root, sha)
    except Exception:  # noqa: BLE001 - NotImplementedError or any problem = no copy
        return None
    return bytes(data) if data is not None else None


def _dwg_copies(root: str, o_sha, n_sha) -> tuple:
    """(old copy bytes or None, new copy bytes or None) for the sides that exist;
    CompareError(NOTE_DWG_NO_COPY) when an existing side has no copy."""
    out = []
    for sha in (o_sha, n_sha):
        data = None if sha is None else _dwg_copy(root, sha)
        if sha is not None and data is None:
            raise CompareError(NOTE_DWG_NO_COPY)
        if data is not None and len(data) > MAX_BYTES:
            raise CompareError(NOTE_TOO_BIG)
        out.append(data)
    return tuple(out)


def _read_pair(path: str, ov: dict, nv: dict, file: str, kind: str, o_sha, n_sha) -> tuple:
    """(old Drawing or None, new Drawing or None, via_copy); CompareError(NOTE_...) when the
    file can't be read as objects."""
    if kind == "dwg":
        o_data, n_data = _dwg_copies(ov["root"], o_sha, n_sha)
        return (load("dxf", o_data) if o_data is not None else None,
                load("dxf", n_data) if n_data is not None else None, True)
    return (_read(path, ov, file, kind) if o_sha is not None else None,
            _read(path, nv, file, kind) if n_sha is not None else None, False)


def _rewritten(diff: dict) -> bool:
    before = diff["objects_before"]
    return before >= 5 and diff["counts"]["changed"] >= 0.6 * before


def _entry(path: str, ov: dict, nv: dict, file: str, limit: int) -> tuple[dict, str]:
    kind = _kind(file)
    o_sha, n_sha = ov["files"].get(file), nv["files"].get(file)
    status = "added" if o_sha is None else "deleted" if n_sha is None else \
        "same" if o_sha == n_sha else "changed"
    entry = {"file": file, "kind": kind, "status": status, "compared": "file", "note": None,
             "picture": False}
    if status == "same":
        return entry, f"{file}: the same in both versions."
    cache = _cache_file(ov["root"], o_sha, n_sha, limit, kind)
    diff = _cache_get(cache)
    if diff is None:
        try:
            od, nd, _via = _read_pair(path, ov, nv, file, kind, o_sha, n_sha)
        except CompareError as e:
            entry["note"] = str(e)
        else:
            diff = diff_drawings(od, nd, limit)
            _cache_put(cache, diff)
    if diff is not None:
        rewritten = _rewritten(diff)
        if rewritten:
            diff = dict(diff, summary=[diff["summary"][0] + REWRITTEN, *diff["summary"][1:]])
        if kind == "dwg":
            entry["via_copy"] = True
        entry.update(compared="objects", picture=True, rewritten=rewritten, **diff)
        return entry, f"{file}: {diff['summary'][0]}"
    if kind == "dwg":
        entry["picture"] = status == "changed" and _has_picture(ov["root"], ov, file) \
            and _has_picture(ov["root"], nv, file)
    return entry, f"{file}: {status} ({_FILE_REASON.get(entry['note'], 'only the file is compared')})."


_NOT_DRAWING = "'{}' isn't a drawing (only Rhino, DXF and DWG drawings can be compared)."


def compare(path: str, old: str = "HEAD", new: str = "", file: str = "",
            limit: int = LIST_LIMIT) -> dict:
    """See the module docstring ("compare()")."""
    ov = project.files_at(path, old)
    nv = project.files_at(path, new)
    of, nf = ov["files"], nv["files"]
    other = {"added": [], "changed": [], "deleted": []}
    rel = _rel(file)
    if rel:
        if rel not in of and rel not in nf:
            raise CompareError(f"'{rel}' isn't in either of the two versions.")
        if not _kind(rel):
            raise CompareError(_NOT_DRAWING.format(rel))
        drawings = [rel]
    else:
        differ = sorted(f for f in set(of) | set(nf) if of.get(f) != nf.get(f))
        drawings = [f for f in differ if _kind(f)]
        for f in differ:
            if not _kind(f):
                other["added" if f not in of else "deleted" if f not in nf else "changed"].append(f)
    more = max(0, len(drawings) - MAX_DRAWINGS)
    entries, summary = [], []
    for f in drawings[:MAX_DRAWINGS]:
        e, line = _entry(path, ov, nv, f, limit)
        entries.append(e)
        summary.append(line)
    if more:
        summary.append(f"{more} more drawing{'s' if more > 1 else ''} also changed.")
    parts = [f"{len(other[k])} {k}" for k in ("changed", "added", "deleted") if other[k]]
    if parts:
        summary.append(f"Other files: {', '.join(parts)}.")
    return {"old": ov["version"], "new": nv["version"], "drawings": entries,
            "other_files": other, "more_drawings": more, "summary": summary}


def pair(path: str, old: str, new: str, file: str) -> tuple[Drawing | None, Drawing | None, dict]:
    """See the module docstring ("pair")."""
    ov = project.files_at(path, old)
    nv = project.files_at(path, new)
    rel = _rel(file)
    o_sha, n_sha = ov["files"].get(rel), nv["files"].get(rel)
    if not rel or (o_sha is None and n_sha is None):
        raise CompareError(f"'{rel}' isn't in either of the two versions.")
    kind = _kind(rel)
    if kind is None:
        raise CompareError(_NOT_DRAWING.format(rel))
    info = {"root": ov["root"], "file": rel, "kind": kind, "old": ov["version"],
            "new": nv["version"], "old_id": ov["id"], "new_id": nv["id"],
            "old_sha": o_sha, "new_sha": n_sha}
    od, nd, via = _read_pair(path, ov, nv, rel, kind, o_sha, n_sha)
    if via:
        info["via_copy"] = True
    return od, nd, info
