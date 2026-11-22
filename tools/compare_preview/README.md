# Drawing compare pictures: examples

Example output of `arch_apps_mcp.compare_picture` (Phase 4), made from a hand-made small floor
plan (walls, two doors, windows, a stair) by `make_examples.py`, with no app and no real file:

    uv run --no-project --with ./server python tools/compare_preview/make_examples.py

- `small_change.png`: only one door moved 30 cm. `render(..., zoom="auto")` zooms in on it
  (old place red dashed, new place green with a light green halo, unchanged walls grey).
- `whole_drawing.png`: the stair moved, a wall was added and a window removed. The change is
  large, so "auto" shows the whole drawing.
- `pixel_diff.png`: the DWG fallback, `pixel_diff(before, after)` on two plain pictures of the
  plan: old | new | changes (new in light grey, differing pixels in red).
