"""Combine two versions of ONE drawing object by object (Phase 5, three-way merge).

Used by combine.py when both sides changed the same Rhino (.3dm) or DXF file since their common
version. Objects and layers are matched by their permanent ids (see drawing_compare: Rhino GUIDs,
DXF handles; layers by Rhino layer id / DXF layer-table handle), so the two sides' changes can be
put together. Pure: bytes in, bytes out; no project, no files the caller can see.

CONTRACT
merge3(kind, base, ours, theirs, choices=None) -> dict
  kind: "rhino" | "dxf"; base/ours/theirs: the file's bytes in the common version, in the current
  option ("ours") and in the option or version being brought in ("theirs"); None = the file
  doesn't exist on that side. choices: {conflict id: "ours" | "theirs"} for conflicts the user
  decided.
  -> {"status": "merged" | "conflicts" | "file_only",
      "data": the merged file's bytes (status "merged" only, else None),
      "conflicts": [conflict, ...]     every conflict found, decided or not, sorted by id,
      "applied": {"added", "removed", "changed", "moved"}   theirs' object changes that went in
                 (counted by drawing_compare's rules between base and theirs), after choices,
      "layers": {"added": [names], "removed": [names], "changed": [names]}  theirs' layer
                changes that went in,
      "renumbered": [ids]   DXF only: theirs' new objects (and layers) whose handle was already used in ours
                            and got a new handle,
      "note": None, or a short plain reason when status is "file_only"}

  WHEN IT IS "file_only" (the caller then treats the file as a whole, the user picks a side):
    - kind isn't rhino/dxf, or any of base/ours/theirs is None              -> NOTE_NOT_THREE
    - a side can't be read (drawing_compare.load raises)                   -> that CompareError's
      message (NOTE_NO_LIBRARY / NOTE_UNREADABLE)
    - the units differ between any two sides                               -> NOTE_UNITS
    - between base and ours, or base and theirs, anything changed OUTSIDE model-space objects and
      layers (this phase only merges what was tested on real files)        -> NOTE_UNSUPPORTED:
        Rhino: block definitions, materials, linetypes, hatch patterns, dimension styles, groups,
        named views, document units/tolerances, embedded files, page-space (layout) objects;
        any added/changed/removed object whose drawing_compare type is "block", "text",
        "dimension", "leader" or "hatch".
        DXF: any block definition other than *Model_Space/*Paper_Space, paper-space entities,
        the LTYPE/STYLE/DIMSTYLE tables, header $INSUNITS; any added or changed INSERT whose block
        isn't defined identically in ours.
    - the merged file, read back, doesn't hold exactly what was intended   -> NOTE_VERIFY_FAILED
      (after writing, load the result and check every object's shape/layer/name and every layer
      against the intended merge; a merge that can't be verified is never returned)

  OBJECT RULES (by id, over the union of ids of the three sides; "state" = presence, shape,
  layer id, name and the object's other attributes such as colour; Rhino: attributes compared
  without Id and LayerIndex, the layer is compared by layer id; DXF: drawing_compare's
  geometric shape plus layer/colour/linetype/lineweight, see FIX ROUND):
    ours == theirs               -> keep ours (also when both made the same change)
    ours == base                 -> take theirs (add, replace or remove)
    theirs == base               -> keep ours
    otherwise                    -> CONFLICT "obj:<id>": choices decide "ours" or "theirs"
  LAYER RULES (by layer id; state = name, colour, visible, locked, parent): the same three-way
  rules, CONFLICT id "layer:<id>". A layer theirs removed is only removed if no object of the
  merged result is on it; otherwise it is kept (no conflict).
  A conflict = {"id", "what": "object" | "layer", "type" (object type word or "layer"),
                "layer" (layer name, ours' name if both have it), "name",
                "ours": "added"|"changed"|"moved"|"removed", "theirs": the same words,
                "description": one plain English line, e.g.
                  "Polysurface on A-WALL: moved in this option, removed in the other.",
                "chosen": "ours" | "theirs" | None}
  ("moved" by drawing_compare's moved rule against base, else "changed".)
  If any conflict has no choice: status "conflicts", data None (nothing is written).

  WRITING: start from OURS (so everything this phase doesn't touch stays exactly as in ours),
  then apply the decisions. Objects brought from theirs keep their id (Rhino: attributes Id;
  DXF: handle unless already used in ours -> new handle, listed in "renumbered") and are put on
  the merged layer with the same layer id (layers new in theirs are added first).
    Rhino: rhino3dm, File3dm.FromByteArray(ours) ... Write(<temp file with an ASCII name>,
           version) where version = ours' archive version // 10 (a Rhino 7 file stays Rhino 7),
           then read the bytes back. Never write into the project folder.
    DXF:   ezdxf; same DXF version and format (ASCII/binary) as ours; entities copied from theirs
           with their resources (ezdxf.xref or equivalent).
  Imports of rhino3dm / ezdxf are lazy (missing -> file_only with NOTE_NO_LIBRARY).

Details decided while implementing (Phase 5):
  - DXF: an id in ours and theirs but NOT in base whose objects differ is two DIFFERENT new
    objects that got the same handle (both sides count handles from the same seed): both are
    kept, ours keeps the handle, theirs' object gets a new handle and is listed in
    "renumbered"; never a conflict. The same for a DXF layer both sides added under one handle
    with different names, or a layer of theirs whose handle ours used for something else
    (theirs' layer gets a new handle and is listed in "renumbered" too). Rhino GUIDs don't collide: the normal rules apply.
  - A layer both sides ADDED under the same (full, case-insensitive) name is one layer (ours'
    id); theirs' objects on it go on ours' layer. Different settings -> a layer conflict
    ("added" / "added").
  - Kept layers: a layer the result would remove (either side removed it) is kept while an
    object of the result or a kept child layer is on it: with ours' settings if ours has it,
    else theirs'. Two layers ending up with the same full name -> NOTE_VERIFY_FAILED.
  - Rhino layer state also holds linetype, plot colour/weight, render material and IGES level;
    DXF layer state is every DXF attribute of the layer (colour sign = on/off, flags, linetype,
    lineweight, plot, ...). A DXF layer brought from theirs loses its extension dictionary.
  - Rhino tables (materials, linetypes, dimension styles, groups) are compared by their
    readable settings (rhino3dm makes up a default dimension style with a new random Id on
    every read, so Encode() isn't stable). Hatch patterns can't be read with rhino3dm: a change
    only to the hatch-pattern table isn't seen (hatch objects are unsupported anyway).
  - The unsupported object types ("text", "dimension", "leader", "hatch") also apply to DXF
    (the note says so); a DXF INSERT follows the block rule instead. A DXF object of theirs
    that has an extension dictionary, points to an object ours doesn't have, or that ezdxf
    can't copy -> NOTE_UNSUPPORTED. XDATA application names it needs are added to ours.
  - "applied" counts only what really came in: a change both sides made the same way isn't
    counted. "layers": "added" = layers new in theirs that went in, "removed" = layers theirs
    removed that were removed (base name), "changed" = layers whose changed settings came from
    theirs, by their NEW (merged) name. All sorted.
  - A choice other than "ours"/"theirs" counts as no choice. A conflict "name" for a layer is
    its full name; the object "layer" is ours' layer name when ours has the object, else the
    merged name of theirs' layer.
  - Nothing comes in from theirs -> "merged" with ours' bytes untouched (nothing rewritten).
  - Any failure while writing or reading the result back -> NOTE_VERIFY_FAILED. The read-back
    goes through drawing_compare.load and this module's own full-state reader; the result must
    also hold ours' blocks/tables/sheets unchanged.
  - DXF tables ezdxf makes up while reading a file that lacks them (e.g. UCS, VIEW) get a
    handle above every handle of both sides, so they never take a handle of theirs.
  - Replaced objects go to the end of the drawing order.

FIX ROUND (Nov 2026): an AutoCAD re-save on one side must not look like a change.
  - DXF object state = drawing_compare's GEOMETRIC shape (dxf_shape) + layer id + look (colour,
    true colour, colour book name, linetype (case-insensitive), lineweight, linetype scale,
    transparency, invisible), each with its default when not written.
  - Block contents and paper-space entities are fingerprinted the same way (type + geometric
    shape + layer id + look); a block's own record by its attributes and base point.
  - DXF layers and LTYPE/STYLE/DIMSTYLE entries: every DXF attribute EXCEPT the ones equal to
    their default (AutoCAD writes them, ezdxf doesn't) and pointers to other objects (*_handle);
    numbers rounded to 6 decimals, names/text case-insensitive and NFC. LTYPE adds its pattern
    (without the text-style pointer).
  - The verify step reads back with the same rules, so it keeps working unchanged.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import tempfile
import uuid

from . import drawing_compare as dc
from .drawing_compare import CompareError  # noqa: F401  (callers catch it from here too)

NOTE_NOT_THREE = "This drawing can only be combined as a whole file."
NOTE_UNITS = "The two options use different units in this drawing, so it can only be combined as a whole file."
NOTE_UNSUPPORTED = ("This drawing has changes to blocks, materials, sheets, text, dimensions or "
                    "styles, which can't be combined object by object yet, so it is combined as a "
                    "whole file.")
NOTE_VERIFY_FAILED = ("The combined drawing didn't check out, so it is combined as a whole file "
                      "instead (nothing was lost).")

_UNSUPPORTED_TYPES = {"block", "text", "dimension", "leader", "hatch"}
_ZERO = uuid.UUID(int=0)
_THEIRS = "theirs:"     # planning id of a DXF item theirs added under a handle ours uses
_NAMED = "?name:"       # DXF object on a layer that isn't in the layer table


class _Unsupported(Exception):
    """Something this phase can't combine object by object."""


class _VerifyFailed(Exception):
    """The merged result can't be made or doesn't check out."""


def _sha(obj) -> str:
    return hashlib.sha1(json.dumps(obj, sort_keys=True, default=str, ensure_ascii=False)
                        .encode("utf-8", "surrogatepass")).hexdigest()


def _empty(status: str, note=None) -> dict:
    return {"status": status, "data": None, "conflicts": [],
            "applied": {"added": 0, "removed": 0, "changed": 0, "moved": 0},
            "layers": {"added": [], "removed": [], "changed": []}, "renumbered": [],
            "note": note}


def _path(layers: dict, lid) -> str:
    """Full layer name ("Parent::Child") by the given layer states."""
    parts, seen = [], set()
    while lid is not None and lid in layers and lid not in seen:
        seen.add(lid)
        parts.append(layers[lid][0])
        lid = layers[lid][1]
    return "::".join(reversed(parts))


def _real(pid: str) -> str:
    return pid[len(_THEIRS):] if pid.startswith(_THEIRS) else pid


class _Side:
    """One side read for merging.
    drawing: drawing_compare.Drawing;  raw: the bytes;  doc: File3dm / ezdxf document
    objs:   {id: (shape, layer id, other-attributes fingerprint)}   model-space objects
    layers: {id: (name, parent id or None, other settings)}
    extras: fingerprint of everything outside model-space objects and layers."""

    def __init__(self, drawing, raw, doc, objs, layers, extras, blocks=None):
        self.drawing, self.raw, self.doc = drawing, raw, doc
        self.objs, self.layers, self.extras = objs, layers, extras
        self.blocks = blocks or {}


# ================================================================== Rhino reading

def _rhino_attrs(a) -> str:
    """Attributes fingerprint without Id and LayerIndex (both restored afterwards)."""
    oid, li = a.Id, a.LayerIndex
    try:
        a.Id = _ZERO
        a.LayerIndex = 0
        return _sha(a.Encode()["data"])
    finally:
        a.Id = oid
        a.LayerIndex = li


def _rhino_layer_state(la, parent):
    return (la.Name or "", parent,
            (tuple(int(x) for x in la.Color), bool(la.Visible), bool(la.Locked),
             la.LinetypeIndex, tuple(int(x) for x in la.PlotColor),
             round(float(la.PlotWeight), 9), la.RenderMaterialIndex, la.IgesLevel))


_PLAIN = (bool, int, float, str, tuple, uuid.UUID)


def _rhino_table(table) -> list:
    """Fingerprints of a table's entries by their readable settings, without Id/Index
    (rhino3dm gives a default entry it makes up while reading, e.g. the default dimension
    style, a new random Id each time, and the Id is inside Encode()'s checksum)."""
    out = []
    for item in table:
        props = {}
        for k in dir(item):
            if k.startswith("_") or k in ("Id", "Index"):
                continue
            try:
                v = getattr(item, k)
            except Exception:  # noqa: BLE001
                continue
            if callable(v) and not hasattr(v, "name"):
                continue
            props[k] = repr(v) if isinstance(v, _PLAIN) or hasattr(v, "name") else type(v).__name__
        out.append(_sha(props))
    return sorted(out)


def _rhino_side(r, data: bytes, drawing) -> _Side:
    f = r.File3dm.FromByteArray(bytes(data))
    by_index = {la.Index: str(la.Id) for la in f.Layers}
    layers = {}
    for la in f.Layers:
        pid = la.ParentLayerId
        parent = None if pid is None or pid == _ZERO else str(pid)
        layers[str(la.Id)] = _rhino_layer_state(la, parent)
    page = r.ActiveSpace.PageSpace
    objs, other = {}, []
    for o in f.Objects:
        a, g = o.Attributes, o.Geometry
        if g is None:
            continue
        oid = str(a.Id)
        model = not (a.IsInstanceDefinitionObject or a.ActiveSpace == page)
        # model objects: drawing_compare's shape (Encode() is slow on big breps, do it once)
        shape = drawing.objects[oid].shape if model and oid in drawing.objects \
            else _sha(g.Encode()["data"])
        key = (shape, by_index.get(a.LayerIndex), _rhino_attrs(a))
        if model:
            objs[oid] = key
        else:
            other.append((oid, key))
    s = f.Settings
    settings = (str(s.ModelUnitSystem), s.ModelAbsoluteTolerance, s.ModelAngleToleranceRadians,
                s.ModelRelativeTolerance, str(s.PageUnitSystem), s.PageAbsoluteTolerance,
                s.PageAngleToleranceRadians, s.PageRelativeTolerance, str(s.ModelBasePoint))
    idefs = [(str(d.Id), d.Name, getattr(d, "Description", ""), getattr(d, "Url", ""),
              sorted(str(x) for x in d.GetObjectIds())) for d in f.InstanceDefinitions]
    views = []
    for v in f.NamedViews:
        vp = v.Viewport
        views.append((v.Name, str(vp.CameraLocation), str(vp.CameraDirection),
                      str(vp.CameraUp), bool(vp.IsPerspectiveProjection),
                      round(float(vp.Camera35mmLensLength), 6)))
    extras = _sha({"settings": settings, "idefs": idefs, "objects": sorted(other),
                   "materials": _rhino_table(f.Materials), "linetypes": _rhino_table(f.Linetypes),
                   "dimstyles": _rhino_table(f.DimStyles), "groups": _rhino_table(f.Groups),
                   "views": views, "embedded": sorted(f.EmbeddedFilePaths())})
    return _Side(drawing, data, f, objs, layers, extras)


# ================================================================== DXF reading

_POINTER_CODES = (set(range(320, 370)) | set(range(390, 400)) | {480, 481, 1005}) - {330}


def _dxf_open(data: bytes):
    from ezdxf import recover
    from ezdxf.document import Drawing as DxfDoc
    from ezdxf.lldxf.tagger import binary_tags_loader
    if data.startswith(b"AutoCAD Binary DXF"):
        return DxfDoc.load(binary_tags_loader(data))
    doc, _auditor = recover.read(io.BytesIO(data))
    return doc


def _dxf_tags(doc, e) -> list:
    from ezdxf.lldxf.tagwriter import TagCollector
    tc = TagCollector(dxfversion=doc.dxfversion)
    e.export_dxf(tc)
    return tc.tags


def _dxf_layer_key(doc, name) -> str:
    name = str(name)
    if doc.layers.has_entry(name):
        return str(doc.layers.get(name).dxf.handle)
    return _NAMED + name.casefold()


def _norm(v):
    """A DXF attribute value in a form that doesn't depend on how it was written: numbers
    rounded like drawing_compare's shapes, names case-insensitive, text NFC."""
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, float):
        return dc._n(v)
    if isinstance(v, str):
        return dc._txt(v).casefold()
    if isinstance(v, (int, type(None))):
        return v
    try:
        return tuple(dc._n(x) for x in v)
    except (TypeError, ValueError):
        return repr(v)


def _dxf_attr_state(e, skip=()) -> tuple:
    """Every DXF attribute of a table entry, defaults left out (AutoCAD writes them, ezdxf
    doesn't), pointers to other objects left out (their handles differ between writers)."""
    out = []
    for k, v in e.dxf.all_existing_dxf_attribs().items():
        if k in ("handle", "owner") or k in skip or k.endswith("_handle"):
            continue
        d = e.DXFATTRIBS.get(k)
        default = getattr(d, "default", None) if d is not None else None
        v = _norm(v)
        if default is not None and v == _norm(default):
            continue
        out.append((k, repr(v)))
    return tuple(sorted(out))


def _dxf_look(e) -> tuple:
    """An entity's colour, linetype, lineweight etc.: its attributes outside shape and layer."""
    return (int(e.dxf.get("color", 256)), e.dxf.get("true_color"), e.dxf.get("color_name"),
            str(e.dxf.get("linetype", "BYLAYER")).casefold(), int(e.dxf.get("lineweight", -1)),
            dc._n(e.dxf.get("ltscale", 1.0)), e.dxf.get("transparency"),
            int(e.dxf.get("invisible", 0)))


def _dxf_fingerprint(doc, e) -> list:
    """An entity's state for blocks and sheets: drawing_compare's geometric shape, its layer by
    handle (so a renamed layer alone isn't a change) and its look."""
    return [e.dxftype(), dc.dxf_shape(e, doc.dxfversion),
            _dxf_layer_key(doc, e.dxf.get("layer", "0")), repr(_dxf_look(e))]


def _dxf_table_state(x) -> str:
    """A LTYPE / STYLE / DIMSTYLE entry: its name, its attributes and (LTYPE) its pattern."""
    pattern = []
    tags = getattr(x, "pattern_tags", None)
    for tag in getattr(tags, "tags", None) or []:
        if tag[0] != 340:                       # the text style, by handle
            pattern.append((tag[0], _norm(tag[1])))
    return repr((str(x.dxf.get("name", "")).casefold(), _dxf_attr_state(x, ("name",)), pattern))


def _dxf_layer_state(la):
    return (str(la.dxf.name), None, _dxf_attr_state(la, ("name",)))


def _dxf_side(data: bytes, drawing) -> _Side:
    doc = _dxf_open(data)
    layers = {str(la.dxf.handle): _dxf_layer_state(la) for la in doc.layers}
    objs = {}
    for e in doc.modelspace():
        oid = str(e.dxf.get("handle", "") or id(e))
        objs[oid] = (drawing.objects[oid].shape, _dxf_layer_key(doc, e.dxf.get("layer", "0")),
                     _sha(_dxf_look(e)))
    blocks = {}
    for blk in doc.blocks:
        n = blk.name.upper()
        if n.startswith("*MODEL_SPACE") or n.startswith("*PAPER_SPACE"):
            continue
        head = (_dxf_attr_state(blk.block, ("name", "name2", "layer")),
                _norm(blk.block.dxf.get("base_point", (0, 0, 0))))
        blocks[blk.name.casefold()] = _sha([repr(head)] + [_dxf_fingerprint(doc, x) for x in blk])
    paper = sorted((lay.name, [(str(x.dxf.handle), _dxf_fingerprint(doc, x)) for x in lay])
                   for lay in doc.layouts if not lay.is_modelspace)
    tables = [sorted(_dxf_table_state(x) for x in t)
              for t in (doc.linetypes, doc.styles, doc.dimstyles)]
    extras = _sha({"blocks": blocks, "paper": paper, "tables": tables,
                   "units": str(doc.header.get("$INSUNITS", 0))})
    return _Side(drawing, data, doc, objs, layers, extras, blocks)


def _dxf_check_copy(theirs: _Side, ours: _Side, oid: str) -> None:
    """Raise _Unsupported if theirs' entity can't be copied into ours safely."""
    e = theirs.doc.entitydb.get(oid)
    if e is None or e.has_extension_dict:
        raise _Unsupported
    for tag in _dxf_tags(theirs.doc, e):
        if tag[0] in _POINTER_CODES and str(tag[1]) not in ("0", "") \
                and str(tag[1]) not in ours.doc.entitydb:
            raise _Unsupported
    if e.dxftype() == "INSERT":
        name = str(e.dxf.get("name", "")).casefold()
        if ours.blocks.get(name) is None or ours.blocks.get(name) != theirs.blocks.get(name):
            raise _Unsupported
    try:
        e.copy()
    except Exception:  # noqa: BLE001 - ezdxf can't copy this kind of entity
        raise _Unsupported from None


# ================================================================== planning

def _three(b, o, t):
    """"ours" | "theirs" | None (a conflict) by the three-way rules."""
    if o == t or t == b:
        return "ours"
    if o == b:
        return "theirs"
    return None


def _word(status, in_base: bool, in_side: bool) -> str:
    if not in_base:
        return "added"
    if not in_side:
        return "removed"
    return "moved" if status == "moved" else "changed"


def _theirs_states(kind, base: _Side, ours: _Side, theirs: _Side):
    """theirs' objects and layers keyed by PLANNING ids: a layer both sides added under the same
    full name is one layer (ours' id); in DXF, an item theirs added under a handle ours used
    for a different new item gets the id "theirs:<handle>" (it is a different item)."""
    tmap = {}
    new_ours = {_path(ours.layers, lid).casefold(): lid
                for lid in ours.layers if lid not in base.layers}
    for tid in theirs.layers:
        if tid in base.layers:
            continue
        same = new_ours.get(_path(theirs.layers, tid).casefold())
        if same is not None:
            tmap[tid] = same
        elif kind == "dxf" and tid in ours.layers:
            tmap[tid] = _THEIRS + tid

    def m(lid):
        return tmap.get(lid, lid)
    layers = {m(lid): (st[0], None if st[1] is None else m(st[1]), st[2])
              for lid, st in theirs.layers.items()}
    objs = {}
    for oid, (shape, lid, rest) in theirs.objs.items():
        key = (shape, m(lid), rest)
        if kind == "dxf" and oid not in base.objs and oid in ours.objs and ours.objs[oid] != key:
            oid = _THEIRS + oid
        objs[oid] = key
    return tmap, objs, layers


def _plan(kind, base: _Side, ours: _Side, theirs: _Side, choices: dict) -> dict:
    tmap, tobjs, tlayers = _theirs_states(kind, base, ours, theirs)
    db, do, dt = base.drawing, ours.drawing, theirs.drawing
    ids = sorted(set(base.objs) | set(ours.objs) | set(tobjs))
    # unsupported content: a changed object of an unsupported type on either side (DXF: INSERTs
    # follow the block rule instead); DXF: an object of theirs that can't be copied safely
    bad = _UNSUPPORTED_TYPES if kind == "rhino" else _UNSUPPORTED_TYPES - {"block"}
    for oid in ids:
        b, o, t = base.objs.get(oid), ours.objs.get(oid), tobjs.get(oid)
        rid = _real(oid)
        for d, s in ((do, o), (dt, t)):
            if s != b and any(x.objects.get(rid) is not None and x.objects[rid].type in bad
                              for x in (db, d)):
                raise _Unsupported
        if kind == "dxf" and t is not None and t != b and t != o:
            _dxf_check_copy(theirs, ours, rid)
    st_o, st_t = dc.object_status(db, do), dc.object_status(db, dt)
    conflicts, obj_take, layer_take = [], {}, {}

    def decide(cid, b, o, t):
        side = _three(b, o, t)
        if side is not None:
            return side, False, None
        pick = choices.get(cid)
        pick = pick if pick in ("ours", "theirs") else None
        return pick, True, pick

    for lid in sorted(set(base.layers) | set(ours.layers) | set(tlayers)):
        b, o, t = base.layers.get(lid), ours.layers.get(lid), tlayers.get(lid)
        side, conflict, chosen = decide("layer:" + lid, b, o, t)
        layer_take[lid] = side
        if conflict:
            name = _path(ours.layers if o is not None else tlayers, lid)
            wo, wt = _word(None, b is not None, o is not None), _word(None, b is not None,
                                                                       t is not None)
            conflicts.append({"id": "layer:" + lid, "what": "layer", "type": "layer",
                              "layer": name, "name": name, "ours": wo, "theirs": wt,
                              "description": f"Layer {name}: {wo} in this option, {wt} in the "
                                             "other.", "chosen": chosen})
    for oid in ids:
        b, o, t = base.objs.get(oid), ours.objs.get(oid), tobjs.get(oid)
        side, conflict, chosen = decide("obj:" + oid, b, o, t)
        obj_take[oid] = side
        if conflict:
            po, pt = do.objects.get(oid), dt.objects.get(oid)
            ob = po or pt or db.objects[oid]
            if po is not None:
                layer = po.layer
            else:       # ours removed it, so theirs has it (else it isn't a conflict)
                layer = _path(ours.layers, t[1]) if t[1] in ours.layers else pt.layer
            wo = _word(st_o.get(oid), b is not None, o is not None)
            wt = _word(st_t.get(oid), b is not None, t is not None)
            conflicts.append({"id": "obj:" + oid, "what": "object", "type": ob.type,
                              "layer": layer, "name": ob.name, "ours": wo, "theirs": wt,
                              "description": f"{ob.type[:1].upper()}{ob.type[1:]} on "
                                             f"{layer}: {wo} in this option, {wt} in the other.",
                              "chosen": chosen})
    conflicts.sort(key=lambda c: c["id"])
    return {"tmap": tmap, "tobjs": tobjs, "tlayers": tlayers, "obj_take": obj_take,
            "layer_take": layer_take, "conflicts": conflicts, "st_theirs": st_t}


def _final(ours: _Side, plan: dict):
    """The intended merge: objects {planning id: (state, side)}, layers {planning id: (state,
    side)}. A layer the merge would remove is kept while an object or kept layer is on it."""
    tobjs, tlayers = plan["tobjs"], plan["tlayers"]
    objs, layers = {}, {}
    for oid, side in plan["obj_take"].items():
        st = (ours.objs if side == "ours" else tobjs).get(oid)
        if st is not None:
            objs[oid] = (st, side)
    for lid, side in plan["layer_take"].items():
        st = (ours.layers if side == "ours" else tlayers).get(lid)
        if st is not None:
            layers[lid] = (st, side)
    while True:
        need = {st[1] for st, _s in objs.values()} | {st[1] for st, _s in layers.values()}
        missing = [x for x in need if x is not None and x not in layers
                   and (x in ours.layers or x in tlayers)]
        if not missing:
            return objs, layers
        for lid in missing:
            layers[lid] = (ours.layers[lid], "ours") if lid in ours.layers \
                else (tlayers[lid], "theirs")


def _report(base: _Side, ours: _Side, plan: dict, objs: dict, layers: dict) -> tuple:
    applied = {"added": 0, "removed": 0, "changed": 0, "moved": 0}
    tobjs, tlayers = plan["tobjs"], plan["tlayers"]
    for oid, side in plan["obj_take"].items():
        b, o, t = base.objs.get(oid), ours.objs.get(oid), tobjs.get(oid)
        if side != "theirs" or t == o or t == b:
            continue
        if b is None:
            applied["added"] += 1
        elif t is None:
            applied["removed"] += 1
        elif plan["st_theirs"].get(oid) == "moved":
            applied["moved"] += 1
        else:
            applied["changed"] += 1
    ladd, lrem, lchg = [], [], []
    final_layers = {lid: st for lid, (st, _s) in layers.items()}
    for lid in plan["layer_take"]:
        b, o, t = base.layers.get(lid), ours.layers.get(lid), tlayers.get(lid)
        if lid in layers:
            st, side = layers[lid]
            if side != "theirs" or t == o or t == b:
                continue
            (ladd if b is None and o is None else lchg).append(_path(final_layers, lid))
        elif t is None and o is not None and b is not None:
            lrem.append(_path(base.layers, lid))
    return applied, {"added": sorted(ladd), "removed": sorted(lrem), "changed": sorted(lchg)}


# ================================================================== writing

def _rhino_write(r, ours: _Side, theirs: _Side, objs: dict, layers: dict) -> tuple:
    f, tf = ours.doc, theirs.doc
    new = [lid for lid in layers if lid not in ours.layers]
    final = {lid: st for lid, (st, _s) in layers.items()}
    for lid in sorted(new, key=lambda x: (_path(final, x).count("::"), x)):
        st = final[lid]
        tl = tf.Layers.FindId(lid)
        tl.ParentLayerId = uuid.UUID(st[1]) if st[1] else _ZERO
        f.Layers.Add(tl)
    for lid, st in final.items():
        if lid in ours.layers and st != ours.layers[lid]:
            la = f.Layers.FindId(lid)
            colour, vis, lock, lt, pc, pw, mat, iges = st[2]
            la.Name = st[0]
            la.ParentLayerId = uuid.UUID(st[1]) if st[1] else _ZERO
            la.Color, la.Visible, la.Locked, la.LinetypeIndex = colour, vis, lock, lt
            la.PlotColor, la.PlotWeight, la.RenderMaterialIndex, la.IgesLevel = pc, pw, mat, iges
    index = {str(la.Id): la.Index for la in f.Layers}
    for oid in sorted(set(ours.objs) | set(objs)):
        want, have = objs.get(oid, (None, ""))[0], ours.objs.get(oid)
        if want == have:
            continue
        if have is not None:
            f.Objects.Delete(uuid.UUID(oid))
        if want is not None:
            to = tf.Objects.FindId(oid)
            a = to.Attributes
            a.LayerIndex = index[want[1]]
            f.Objects.Add(to.Geometry, a)
    for lid in ours.layers:         # last: deleting a layer shifts the indexes in memory
        if lid not in final:
            f.Layers.Delete(uuid.UUID(lid))
    with tempfile.TemporaryDirectory(prefix="archmerge") as tmp:
        out = os.path.join(tmp, "merged.3dm")
        if not f.Write(out, max(2, int(f.ArchiveVersion) // 10)):
            raise _VerifyFailed
        with open(out, "rb") as fh:
            data = fh.read()
    return data, {oid: oid for oid in objs}, {lid: lid for lid in layers}, []


def _dxf_set_layer(doc, la, src) -> None:
    """Give ours' layer `la` theirs' settings from `src` (name handled by the caller)."""
    want = {k: v for k, v in src.dxf.all_existing_dxf_attribs().items()
            if k not in ("handle", "owner", "name")}
    for k in list(la.dxf.all_existing_dxf_attribs()):
        if k not in want and k not in ("handle", "owner", "name"):
            la.dxf.discard(k)
    for k, v in want.items():
        la.dxf.set(k, v)


def _dxf_write(ours: _Side, theirs: _Side, plan: dict, objs: dict, layers: dict) -> tuple:
    from ezdxf.entities import factory
    doc, tdoc = ours.doc, theirs.doc
    back = {v: k for k, v in plan["tmap"].items()}
    used = set(doc.entitydb.keys())
    top = 0
    for h in list(used) + list(tdoc.entitydb.keys()):
        try:
            top = max(top, int(h, 16))
        except ValueError:      # pragma: no cover - handles are hex
            pass
    doc.entitydb.handles.reset("%X" % (top + 1))   # new handles never hit one of theirs
    try:
        seed = int(str(doc.header.get("$HANDSEED", "0")), 16)
    except ValueError:      # pragma: no cover - a broken header: relocate nothing
        seed = top + 1
    for table in (doc.layers, doc.linetypes, doc.styles, doc.dimstyles, doc.ucs, doc.appids,
                  doc.views, doc.viewports, doc.block_records):
        # a table missing from the file is made up while reading, with a handle that isn't in
        # the file (the next free one): move it out of the way of theirs' handles
        head = table.head
        h = head.dxf.handle
        if h is not None and int(h, 16) >= seed:
            del doc.entitydb[h]
            used.discard(h)
            nh = doc.entitydb.next_handle()
            head.dxf.handle = nh
            doc.entitydb[nh] = head
            table.update_owner_handles()

    def keep_or_new(h: str) -> str:
        return doc.entitydb.next_handle() if h in used or h in doc.entitydb else h

    real, renumbered = {}, []
    for lid, (st, _s) in layers.items():
        if lid in ours.layers:
            real[lid] = lid
            if st != ours.layers[lid]:
                la, src = doc.entitydb[lid], tdoc.entitydb[back.get(lid, lid)]
                if la.dxf.name != st[0]:
                    if la.dxf.name.casefold() == st[0].casefold():
                        old = la.dxf.name
                        la.dxf.name = st[0]
                        doc.layers.replace(old, la)
                    else:
                        la.rename(st[0])
                _dxf_set_layer(doc, la, src)
            continue
        src = tdoc.entitydb[_real(back.get(lid, lid))]
        clone = src.copy()
        if clone.extension_dict is not None:
            clone.discard_extension_dict()
        clone.dxf.handle = keep_or_new(_real(back.get(lid, lid)))
        if clone.dxf.handle != _real(back.get(lid, lid)):
            renumbered.append(_real(back.get(lid, lid)))
        doc.layers.add_entry(clone)
        real[lid] = clone.dxf.handle
    names = {lid: st[0] for lid, (st, _s) in layers.items()}
    msp = doc.modelspace()
    ids = {}
    for oid in sorted(set(ours.objs) | set(objs)):
        want, have = objs.get(oid, (None, ""))[0], ours.objs.get(oid)
        if want == have:
            if want is not None:
                ids[oid] = oid
            continue
        if have is not None:
            msp.delete_entity(doc.entitydb[oid])
        if want is None:
            continue
        rid = _real(oid)
        clone = tdoc.entitydb[rid].copy()
        h = rid if have is not None else keep_or_new(rid)
        if h != rid:
            renumbered.append(rid)
        clone.dxf.handle = h
        if clone.xdata:
            for appid in list(clone.xdata.data.keys()):
                if not doc.appids.has_entry(appid):
                    doc.appids.add(appid)
        factory.bind(clone, doc)
        if want[1] in names:
            clone.dxf.layer = names[want[1]]
        msp.add_entity(clone)
        ids[oid] = h
    for lid in ours.layers:
        if lid not in layers:
            doc.layers.remove(doc.entitydb[lid].dxf.name)
    binary = ours.raw.startswith(b"AutoCAD Binary DXF")
    with tempfile.TemporaryDirectory(prefix="archmerge") as tmp:
        out = os.path.join(tmp, "merged.dxf")
        doc.saveas(out, fmt="bin" if binary else "asc")
        with open(out, "rb") as fh:
            data = fh.read()
    return data, ids, real, sorted(renumbered)


# ================================================================== verify

def _verify(kind, data: bytes, ours: _Side, theirs: _Side, objs, layers, ids, real) -> None:
    """Read the merged file back; raise _VerifyFailed unless it holds exactly the intent."""
    def rl(lid):
        return real.get(lid, lid)
    want_layers = {rl(lid): (st[0], None if st[1] is None else rl(st[1]), st[2])
                   for lid, (st, _s) in layers.items()}
    paths = [_path(want_layers, lid).casefold() for lid in want_layers]
    if len(set(paths)) != len(paths):
        raise _VerifyFailed          # two layers would end up with the same name
    want_objs = {ids[oid]: (st[0], rl(st[1]), st[2]) for oid, (st, _s) in objs.items()}
    merged = _read_side(kind, data)
    if merged.objs != want_objs or merged.layers != want_layers \
            or merged.extras != ours.extras:
        raise _VerifyFailed
    d = merged.drawing
    if set(d.objects) != set(want_objs) or set(d.layers) != set(want_layers):
        raise _VerifyFailed
    for lid, la in d.layers.items():
        if la.name != _path(want_layers, lid):
            raise _VerifyFailed
    for oid, (st, side) in objs.items():
        src = (ours if side == "ours" else theirs).drawing.objects[_real(oid)]
        got = d.objects[ids[oid]]
        layer = _path(want_layers, rl(st[1])) if rl(st[1]) in want_layers else src.layer
        if kind == "dxf":       # DXF layer names are case-insensitive
            layer, got_layer = layer.casefold(), got.layer.casefold()
        else:
            got_layer = got.layer
        if (got.shape, got_layer, got.name, got.type) != (src.shape, layer, src.name, src.type):
            raise _VerifyFailed


# ================================================================== merge3

def _read_side(kind: str, data: bytes) -> _Side:
    drawing = dc.load(kind, data)
    if kind == "rhino":
        import rhino3dm
        return _rhino_side(rhino3dm, data, drawing)
    return _dxf_side(data, drawing)


def merge3(kind: str, base: bytes | None, ours: bytes | None, theirs: bytes | None,
           choices: dict[str, str] | None = None) -> dict:
    """See the module docstring."""
    if kind not in ("rhino", "dxf") or base is None or ours is None or theirs is None:
        return _empty("file_only", NOTE_NOT_THREE)
    sides, read = [bytes(x) for x in (base, ours, theirs)], []
    for data in sides:
        try:
            read.append(_read_side(kind, data))
        except CompareError as e:
            return _empty("file_only", str(e))
        except Exception:  # noqa: BLE001 - drawing_compare read it, but its details can't be
            return _empty("file_only", dc.NOTE_UNREADABLE)
    sb, so, st = read
    if len({sb.drawing.units, so.drawing.units, st.drawing.units}) > 1:
        return _empty("file_only", NOTE_UNITS)
    if so.extras != sb.extras or st.extras != sb.extras:
        return _empty("file_only", NOTE_UNSUPPORTED)
    try:
        plan = _plan(kind, sb, so, st, dict(choices or {}))
    except _Unsupported:
        return _empty("file_only", NOTE_UNSUPPORTED)
    conflicts = plan["conflicts"]
    if any(c["chosen"] is None for c in conflicts):
        out = _empty("conflicts")
        out["conflicts"] = conflicts
        return out
    objs, layers = _final(so, plan)
    applied, layer_report = _report(sb, so, plan, objs, layers)
    out = _empty("merged")
    out.update(conflicts=conflicts, applied=applied, layers=layer_report)
    if {k: v for k, (v, _s) in objs.items()} == so.objs and \
            {k: v for k, (v, _s) in layers.items()} == so.layers:
        out["data"] = sides[1]          # nothing comes in from theirs: ours, untouched
        return out
    try:
        if kind == "rhino":
            import rhino3dm
            data, ids, real, renumbered = _rhino_write(rhino3dm, so, st, objs, layers)
        else:
            data, ids, real, renumbered = _dxf_write(so, st, plan, objs, layers)
        _verify(kind, data, so, st, objs, layers, ids, real)
    except Exception:  # noqa: BLE001 - whatever went wrong, never hand back a doubtful file
        return _empty("file_only", NOTE_VERIFY_FAILED)
    out.update(data=data, renumbered=renumbered)
    return out
