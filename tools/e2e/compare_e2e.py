"""End-to-end check of drawing compare (Phase 4) through the real MCP protocol (stdio), like Claude
Desktop: a temp project with a real DXF (ezdxf) and a real Rhino .3dm (rhino3dm), version 1 saved,
then in both drawings a wall line added, a door moved 120 cm and a layer renamed, version 2 saved;
then project_compare and project_compare_picture are called over stdio and checked.

    uv run --no-cache --no-project --with ./server python tools/e2e/compare_e2e.py
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path

import ezdxf
import rhino3dm as r3
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

RESULTS = []
BASE = Path(tempfile.mkdtemp(prefix="compare-e2e-"))
HOME = BASE / "archapps-home"
PROJ = BASE / "Projects" / "דירה בתל אביב"          # Hebrew project folder name with a space
DXF, RHINO, DWG, OTHER = "plans/ground floor.dxf", "model/דירה.3dm", "plans/site.dwg", "notes.txt"
MOVE = 120.0                                          # cm, the door moves this far along x


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  -- {detail}" if detail and not ok else ""))


# ------------------------------------------------------------------ the drawings
WALLS = [((0, 0), (800, 0)), ((800, 0), (800, 600)), ((800, 600), (0, 600)), ((0, 600), (0, 0))]
DOOR = [(300, 0), (390, 0), (390, 10), (300, 10)]
NEW_WALL = ((400, 0), (400, 600))


def write_dxf_v1(path: Path):
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 5                       # centimetres
    for name in ("WALLS", "A-DOOR", "NOTES"):
        doc.layers.add(name)
    msp = doc.modelspace()
    for a, b in WALLS:
        msp.add_line(a, b, dxfattribs={"layer": "WALLS"})
    msp.add_lwpolyline(DOOR, close=True, dxfattribs={"layer": "A-DOOR"})
    msp.add_text("Living", dxfattribs={"layer": "NOTES", "insert": (200, 300), "height": 20})
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(path)


def change_dxf(path: Path):
    """Version 2, edited like a user would: same file, handles kept."""
    doc = ezdxf.readfile(path)
    msp = doc.modelspace()
    msp.add_line(*NEW_WALL, dxfattribs={"layer": "WALLS"})
    door = next(e for e in msp if e.dxftype() == "LWPOLYLINE")
    door.translate(MOVE, 0, 0)
    doc.layers.get("NOTES").rename("A-ANNO")          # renames the text's layer reference too
    doc.saveas(path)


IDS = {k: str(uuid.uuid4()) for k in ("walls", "doors", "furn", "w0", "w1", "w2", "w3", "door", "sofa", "new")}


def write_3dm(path: Path, version: int):
    """Both versions with the same permanent ids (Rhino keeps object and layer GUIDs)."""
    f = r3.File3dm()
    f.Settings.ModelUnitSystem = r3.UnitSystem.Centimeters
    for key, name in (("walls", "Walls"), ("doors", "Doors"), ("furn", "Furniture" if version == 1 else "I-FURN")):
        layer = r3.Layer()
        layer.Name = name
        layer.Id = uuid.UUID(IDS[key])
        f.Layers.Add(layer)

    def attrs(layer_index, key):
        a = r3.ObjectAttributes()
        a.LayerIndex = layer_index
        a.Id = uuid.UUID(IDS[key])
        return a

    def poly(pts, dx=0.0):
        pl = r3.Polyline([r3.Point3d(x + dx, y, 0) for x, y in pts + [pts[0]]])
        return r3.PolylineCurve(pl)

    for i, (a, b) in enumerate(WALLS):
        f.Objects.AddLine(r3.Point3d(*a, 0), r3.Point3d(*b, 0), attrs(0, f"w{i}"))
    f.Objects.Add(poly(DOOR, MOVE if version == 2 else 0.0), attrs(1, "door"))
    f.Objects.Add(poly([(500, 400), (700, 400), (700, 480), (500, 480)]), attrs(2, "sofa"))
    if version == 2:
        f.Objects.AddLine(r3.Point3d(*NEW_WALL[0], 0), r3.Point3d(*NEW_WALL[1], 0), attrs(0, "new"))
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    assert f.Write(str(path), 7), "rhino3dm couldn't write the .3dm"


# ------------------------------------------------------------------ helpers
def data_of(res):
    if res.is_error:
        raise RuntimeError(" ".join(getattr(c, "text", "") for c in res.content))
    d = res.structured_content or json.loads(res.content[0].text)
    return d.get("result", d) if isinstance(d, dict) else d


def png_of(res):
    if res.is_error:
        return None, " ".join(getattr(c, "text", "") for c in res.content)
    img = next((c for c in res.content if getattr(c, "type", "") == "image"), None)
    if img is None:
        return None, "no image in the result"
    raw = base64.b64decode(img.data)
    return raw, img.mime_type


def size_of(raw):
    try:
        from PIL import Image
        return Image.open(io.BytesIO(raw)).size
    except Exception:                                  # noqa: BLE001
        return None


def check_entry(e, kind, renamed):
    f = e["file"]
    c = e.get("counts", {})
    check(f"{f}: compared object by object", e.get("compared") == "objects" and e.get("kind") == kind,
          f"compared={e.get('compared')} kind={e.get('kind')} note={e.get('note')}")
    if e.get("compared") != "objects":
        return
    check(f"{f}: 1 added, 1 moved, 0 changed, 0 removed, 5 unchanged",
          (c.get("added"), c.get("moved"), c.get("changed"), c.get("removed"), c.get("unchanged")) == (1, 1, 0, 0, 5),
          json.dumps(c))
    check(f"{f}: units cm", e.get("units") == "cm", e.get("units"))
    moved = e.get("objects", {}).get("moved", [])
    check(f"{f}: the door moved {MOVE:g} cm along x",
          len(moved) == 1 and abs(moved[0]["distance"] - MOVE) < 1e-3 and abs(moved[0]["by"][0] - MOVE) < 1e-3,
          json.dumps(moved))
    lay = e.get("layers", {})
    check(f"{f}: layer renamed {renamed[0]} -> {renamed[1]}",
          lay.get("renamed") == [{"from": renamed[0], "to": renamed[1]}] and not lay.get("added") and not lay.get("removed"),
          json.dumps(lay, ensure_ascii=False))
    # layers are followed by their id, so the object on the renamed layer is unchanged (only the
    # layer's name changed), not "changed"
    changed = e.get("objects", {}).get("changed", [])
    check(f"{f}: the object on the renamed layer counts as unchanged", changed == [],
          json.dumps(changed, ensure_ascii=False))
    check(f"{f}: object totals", (e.get("objects_before"), e.get("objects_after")) == (6, 7),
          f"{e.get('objects_before')} -> {e.get('objects_after')}")
    check(f"{f}: by_layer lists changed layers only", e.get("by_layer") and all(
        sum(r[k] for k in ("added", "removed", "changed", "moved")) > 0 for r in e["by_layer"]),
          json.dumps(e.get("by_layer"), ensure_ascii=False))
    check(f"{f}: picture available", e.get("picture") is True)


# ------------------------------------------------------------------ the run
async def main():
    write_dxf_v1(PROJ / DXF)
    write_3dm(PROJ / RHINO, 1)
    (PROJ / DWG).write_bytes(b"AC1032\x00\x00 site v1")
    (PROJ / OTHER).write_text("first notes", encoding="utf-8")
    env = {**os.environ, "ARCH_APPS_HOME": str(HOME)}
    params = StdioServerParameters(command=sys.executable, args=["-m", "arch_apps_mcp.server"], env=env)
    async with stdio_client(params) as (rd, wr), ClientSession(rd, wr) as s:
        await s.initialize()
        tools = {t.name: t for t in (await s.list_tools()).tools}
        for name in ("project_compare", "project_compare_picture"):
            t = tools.get(name)
            check(f"{name} is listed and read-only", t is not None and t.annotations is not None
                  and t.annotations.read_only_hint is True)
        data_of(await s.call_tool("project_save", {"path": str(PROJ), "message": "גרסה ראשונה",
                                                   "start_project": PROJ.name}))
        change_dxf(PROJ / DXF)
        write_3dm(PROJ / RHINO, 2)
        (PROJ / DWG).write_bytes(b"AC1032\x00\x00 site v2, gate moved")
        (PROJ / OTHER).write_text("second notes", encoding="utf-8")

        print("\n-- since the last version (new = files on disk)")
        now = data_of(await s.call_tool("project_compare", {"path": str(PROJ), "old": "HEAD"}))
        check("compare with disk: new is 'disk'", now.get("new") == "disk", now.get("new"))
        check("compare with disk: 3 drawings", len(now.get("drawings", [])) == 3,
              [d["file"] for d in now.get("drawings", [])])

        data_of(await s.call_tool("project_save", {"path": str(PROJ), "message": "wall added, door moved"}))

        print("\n-- version 1 -> version 2")
        res = data_of(await s.call_tool("project_compare", {"path": str(PROJ), "old": "HEAD~1", "new": "HEAD"}))
        by = {d["file"]: d for d in res.get("drawings", [])}
        check("three drawings compared, sorted by path", list(by) == sorted([DXF, RHINO, DWG]), list(by))
        if DXF in by:
            check_entry(by[DXF], "dxf", ("NOTES", "A-ANNO"))
        if RHINO in by:
            check_entry(by[RHINO], "rhino", ("Furniture", "I-FURN"))
        dwg = by.get(DWG, {})
        check("DWG compared as a file, with the plain note",
              dwg.get("compared") == "file" and dwg.get("kind") == "dwg" and "AutoCAD" in (dwg.get("note") or ""),
              json.dumps(dwg))
        check("DWG without saved pictures: no picture", dwg.get("picture") is False, dwg.get("picture"))
        check("other files: notes.txt changed", res.get("other_files", {}).get("changed") == [OTHER],
              json.dumps(res.get("other_files")))
        check("summary lines in plain words", res.get("summary") and len(res["summary"]) >= 3, res.get("summary"))

        one = data_of(await s.call_tool("project_compare", {"path": str(PROJ), "old": "HEAD~1", "new": "HEAD",
                                                            "file": RHINO}))
        check("file=: only that drawing, no other files",
              [d["file"] for d in one.get("drawings", [])] == [RHINO]
              and not any(one.get("other_files", {}).values()), json.dumps(one.get("other_files")))

        print("\n-- pictures")
        for f in (DXF, RHINO):
            raw, info = png_of(await s.call_tool("project_compare_picture", {"path": str(PROJ), "old": "HEAD~1",
                                                                              "new": "HEAD", "file": f}))
            ok = raw is not None and raw[:8] == b"\x89PNG\r\n\x1a\n"
            check(f"{f}: picture is a PNG", ok, info)
            if ok:
                (BASE / (Path(f).stem + "-compare.png")).write_bytes(raw)
                print(f"     {size_of(raw)} px, {len(raw):,} bytes -> {BASE / (Path(f).stem + '-compare.png')}")
        raw, info = png_of(await s.call_tool("project_compare_picture", {"path": str(PROJ), "old": "HEAD~1",
                                                                          "new": "HEAD", "file": DWG}))
        check("DWG without saved pictures: a plain error, no picture", raw is None and info, info)

        bad = await s.call_tool("project_compare", {"path": str(PROJ), "old": "nosuchversion"})
        check("unknown version: a plain error", bad.is_error)

        print("\n-- what the AI is given (summary)")
        for line in res.get("summary", []):
            print("    ", line)

    passed = sum(ok for _, ok, _ in RESULTS)
    print(f"\n{passed}/{len(RESULTS)} checks passed  (project: {PROJ})")
    return passed == len(RESULTS)


if __name__ == "__main__":
    try:
        ok = asyncio.run(main())
    except Exception as e:                             # noqa: BLE001
        while isinstance(e, BaseExceptionGroup) and e.exceptions:
            e = e.exceptions[0]
        print(f"\nFAILED with an error: {type(e).__name__}: {e}")
        if "NotImplementedError" in repr(e) or "NotImplemented" in str(e):
            print("(the drawing compare engine is still a stub)")
        ok = False
    sys.exit(0 if ok else 1)
