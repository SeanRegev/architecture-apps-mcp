# Drawing compare pictures: examples

Example output of `arch_apps_mcp.compare_picture` (Phase 4), made from a hand-made small floor
plan (walls, two doors, windows, a stair) by `make_examples.py`, with no app and no real file:

    uv run --no-project --with ./server python tools/compare_preview/make_examples.py

Colours: green solid = added, or the new place of a moved object; orange solid = changed in
place; red dashed = removed, or the old lines; grey = unchanged. Only objects small in the picture
(under 15% of its width and height) get a light halo, so a big wall never tints the whole plan.

- `small_change.png`: only one door moved 30 cm. `render(..., zoom="auto")` zooms in on it
  (old place red dashed, new place green, unchanged walls grey; zoomed in, the door is big, so
  no halo).
- `whole_drawing.png`: the stair moved, a wall was added and a window removed. The change is
  large, so "auto" shows the whole drawing.
- `pilot_case.png`: the pilot finding ("everything is green, quite unclear"): the outer wall
  polyline, the stair outline and a text changed in place (orange, old lines red dashed where
  they differ, only the small text gets a halo) and 3 lines were added (green). Background white.
- `pixel_diff.png`: the DWG fallback, `pixel_diff(before, after)` on two plain pictures of the
  plan: old | new | changes (new in light grey, differing pixels in red).
- `drawing_only.png`: Phase 6a, the picture saved with a version (`render_drawing(plan, 800)`):
  only the drawing, no app window. Layers in AutoCAD's usual colours: white walls, yellow text and
  cyan glass are drawn in dark ink (they wouldn't read on white); red doors and the blue stair keep
  their colour.
