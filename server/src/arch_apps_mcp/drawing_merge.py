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
      "renumbered": [ids]   DXF only: theirs' new objects whose handle was already used in ours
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
  without Id and LayerIndex, the layer is compared by layer id; DXF: tags as drawing_compare's
  shape plus layer/colour/linetype/lineweight):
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
"""
from __future__ import annotations

from .drawing_compare import CompareError  # noqa: F401  (callers catch it from here too)

NOTE_NOT_THREE = "This drawing can only be combined as a whole file."
NOTE_UNITS = "The two options use different units in this drawing, so it can only be combined as a whole file."
NOTE_UNSUPPORTED = ("This drawing has changes to blocks, materials, sheets, text, dimensions or "
                    "styles, which can't be combined object by object yet, so it is combined as a "
                    "whole file.")
NOTE_VERIFY_FAILED = ("The combined drawing didn't check out, so it is combined as a whole file "
                      "instead (nothing was lost).")


def merge3(kind: str, base: bytes | None, ours: bytes | None, theirs: bytes | None,
           choices: dict[str, str] | None = None) -> dict:
    """See the module docstring."""
    raise NotImplementedError
