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
"""
from __future__ import annotations

from .drawing_compare import CompareError, Drawing  # noqa: F401  (re-exported for callers)

BG = (255, 255, 255)
UNCHANGED = (176, 176, 176)
ADD = (22, 163, 74)        # green: new, or the new place
DEL = (220, 38, 38)        # red, dashed: removed, or the old place
HALO_ADD = (22, 163, 74, 38)
HALO_DEL = (220, 38, 38, 38)
DASH = 6
MARGIN = 24
NO_PICTURE = ("There's no picture of this change: the drawing can't be read here, and the "
              "versions don't both have a saved picture of it.")


def render(old: Drawing | None, new: Drawing | None, status: dict[str, str],
           size: int = 1200, zoom: str = "auto") -> bytes:
    """See the module docstring."""
    raise NotImplementedError


def pixel_diff(png_old: bytes, png_new: bytes, size: int = 1200) -> bytes:
    """See the module docstring."""
    raise NotImplementedError


def picture(path: str, old: str = "HEAD", new: str = "", file: str = "", size: int = 1200,
            zoom: str = "auto") -> bytes:
    """See the module docstring."""
    raise NotImplementedError
