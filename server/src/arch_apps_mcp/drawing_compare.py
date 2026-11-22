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
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .util import BridgeError

KINDS = {".3dm": "rhino", ".dxf": "dxf", ".dwg": "dwg"}
MAX_BYTES = 200 * 1024 * 1024
MAX_DRAWINGS = 10
LIST_LIMIT = 50
MAX_POINTS = 400_000
CACHE_FORMAT = 1

NOTE_DWG = ("DWG drawings can't be read without AutoCAD, so only the file is compared. "
            "The pictures saved with the versions show the difference.")
NOTE_TOO_BIG = "This drawing is too big to compare object by object (over 200 MB)."
NOTE_NO_LIBRARY = "Reading this kind of drawing isn't available on this computer."
NOTE_UNREADABLE = "This drawing couldn't be read, so only the file is compared."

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


def load(kind: str, data: bytes) -> Drawing:
    """Read a drawing's bytes (kind "rhino" or "dxf"; DXF may be ASCII or binary).
    Raises CompareError(NOTE_NO_LIBRARY) if rhino3dm/ezdxf can't be imported,
    CompareError(NOTE_UNREADABLE) if the bytes aren't a readable drawing."""
    raise NotImplementedError


def diff_drawings(old: Drawing | None, new: Drawing | None, limit: int = LIST_LIMIT) -> dict:
    """See the module docstring ("the diff"). Pure: no files, no project."""
    raise NotImplementedError


def object_status(old: Drawing | None, new: Drawing | None) -> dict[str, str]:
    """See the module docstring. Pure."""
    raise NotImplementedError


def compare(path: str, old: str = "HEAD", new: str = "", file: str = "",
            limit: int = LIST_LIMIT) -> dict:
    """See the module docstring ("compare()")."""
    raise NotImplementedError


def pair(path: str, old: str, new: str, file: str) -> tuple[Drawing | None, Drawing | None, dict]:
    """See the module docstring ("pair")."""
    raise NotImplementedError
