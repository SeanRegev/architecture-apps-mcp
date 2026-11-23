"""End-to-end check of combining design options (Phase 5) through the real MCP protocol (stdio),
like Claude Desktop: a Hebrew-named project with a real DXF (ezdxf) and a real Rhino .3dm
(rhino3dm) and a DWG. Option "חזית" moves the facade in both drawings and changes the DWG; the
main option moves the stair in both drawings and changes the DWG too. Then project_combine plans,
is refused without decisions, applies with a decision ("both" for the DWG), the combined drawings
are checked with project_compare, and project_versions(undo_last) puts everything back.

    uv run --no-cache --no-project --with ./server python tools/e2e/combine_e2e.py
"""
from __future__ import annotations

import asyncio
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
BASE = Path(tempfile.mkdtemp(prefix="combine-e2e-"))
HOME = BASE / "archapps-home"
PROJ = BASE / "Projects" / "בית ברחובות"            # Hebrew project folder name with a space
DXF, RHINO, DWG, OTHER = "plans/קומת קרקע.dxf", "model/בית.3dm", "plans/site.dwg", "notes.txt"
OPTION = "חזית"
FACADE_DY, STAIR_DX = 60.0, 45.0                      # cm


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  -- {detail}" if detail and not ok else ""))


# ------------------------------------------------------------------ the drawings
FACADE = ((0, 0), (1000, 0))
STAIR = [(600, 200), (700, 200), (700, 500), (600, 500)]
WALL = ((0, 0), (0, 800))
HANDLES: dict[str, str] = {}


def write_dxf_v1(path: Path):
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 5                       # centimetres
    for name in ("A-FACADE", "A-STAIR", "קירות"):
        doc.layers.add(name)
    msp = doc.modelspace()
    HANDLES["facade"] = msp.add_line(*FACADE, dxfattribs={"layer": "A-FACADE"}).dxf.handle
    HANDLES["stair"] = msp.add_lwpolyline(STAIR, close=True, dxfattribs={"layer": "A-STAIR"}).dxf.handle
    HANDLES["wall"] = msp.add_line(*WALL, dxfattribs={"layer": "קירות"}).dxf.handle
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(path)


def edit_dxf(path: Path, key: str, dx: float, dy: float):
    """Edited like a user would: same file, handles kept."""
    doc = ezdxf.readfile(path)
    doc.entitydb[HANDLES[key]].translate(dx, dy, 0)
    doc.saveas(path)


IDS = {k: uuid.UUID(str(uuid.uuid4())) for k in ("lf", "ls", "lw", "facade", "stair", "wall")}


def write_3dm(path: Path, facade_dy: float = 0.0, stair_dx: float = 0.0):
    """Every version with the same permanent ids (Rhino keeps object and layer GUIDs)."""
    f = r3.File3dm()
    f.Settings.ModelUnitSystem = r3.UnitSystem.Centimeters
    for key, name in (("lf", "Facade"), ("ls", "Stair"), ("lw", "קירות")):
        layer = r3.Layer()
        layer.Name = name
        layer.Id = IDS[key]
        f.Layers.Add(layer)

    def attrs(layer_index, key):
        a = r3.ObjectAttributes()
        a.LayerIndex = layer_index
        a.Id = IDS[key]
        return a

    (ax, ay), (bx, by) = FACADE
    f.Objects.AddLine(r3.Point3d(ax, ay + facade_dy, 0), r3.Point3d(bx, by + facade_dy, 0), attrs(0, "facade"))
    pl = r3.Polyline([r3.Point3d(x + stair_dx, y, 0) for x, y in STAIR + [STAIR[0]]])
    f.Objects.Add(r3.PolylineCurve(pl), attrs(1, "stair"))
    f.Objects.AddLine(r3.Point3d(*WALL[0], 0), r3.Point3d(*WALL[1], 0), attrs(2, "wall"))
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


def error_of(res) -> str:
    return " ".join(getattr(c, "text", "") for c in res.content) if res.is_error else ""


def moved_ids(entry) -> list:
    return sorted(m.get("id") for m in entry.get("objects", {}).get("moved", []))


def counts(entry) -> tuple:
    c = entry.get("counts", {})
    return tuple(c.get(k) for k in ("added", "removed", "changed", "moved"))


def snapshot() -> dict:
    return {str(f.relative_to(PROJ)): f.read_bytes() for f in PROJ.rglob("*")
            if f.is_file() and ".archgit" not in f.parts}


# ------------------------------------------------------------------ the run
async def main():
    write_dxf_v1(PROJ / DXF)
    write_3dm(PROJ / RHINO)
    (PROJ / DWG).write_bytes(b"AC1032\x00\x00 site v1")
    (PROJ / OTHER).write_text("first notes", encoding="utf-8")
    env = {**os.environ, "ARCH_APPS_HOME": str(HOME)}
    params = StdioServerParameters(command=sys.executable, args=["-m", "arch_apps_mcp.server"], env=env)
    async with stdio_client(params) as (rd, wr), ClientSession(rd, wr) as s:
        await s.initialize()
        call = s.call_tool
        tools = {t.name: t for t in (await s.list_tools()).tools}
        t = tools.get("project_combine")
        check("project_combine is listed and not read-only", t is not None and t.annotations is not None
              and not t.annotations.read_only_hint)
        p = str(PROJ)
        data_of(await call("project_save", {"path": p, "message": "גרסה ראשונה", "start_project": PROJ.name}))

        print(f"\n-- option '{OPTION}': the facade moves {FACADE_DY:g} cm, the DWG changes")
        data_of(await call("project_versions", {"path": p, "action": "new_option", "name": OPTION}))
        edit_dxf(PROJ / DXF, "facade", 0, FACADE_DY)
        write_3dm(PROJ / RHINO, facade_dy=FACADE_DY)
        (PROJ / DWG).write_bytes(b"AC1032\x00\x00 site, facade option")
        data_of(await call("project_save", {"path": p, "message": "חזית חדשה"}))

        print(f"\n-- main: the stair moves {STAIR_DX:g} cm, the DWG changes too")
        data_of(await call("project_versions", {"path": p, "action": "switch_option", "name": "main"}))
        edit_dxf(PROJ / DXF, "stair", STAIR_DX, 0)
        write_3dm(PROJ / RHINO, stair_dx=STAIR_DX)
        (PROJ / DWG).write_bytes(b"AC1032\x00\x00 site, main")
        data_of(await call("project_save", {"path": p, "message": "מדרגות הוזזו"}))
        main_before = data_of(await call("project_history", {"path": p, "limit": 1}))["versions"][0]

        print("\n-- plan")
        plan = data_of(await call("project_combine", {"path": p, "source": OPTION}))
        for line in plan.get("summary", []):
            print("    ", line)
        check("plan: combining the option into main", plan.get("into") == "main"
              and plan.get("from", {}).get("name") == OPTION and plan.get("mode") == "option",
              json.dumps(plan.get("from"), ensure_ascii=False))
        merged = sorted(m["file"] for m in plan.get("merged", []))
        check("plan: both drawings combined object by object", merged == sorted([DXF, RHINO]),
              json.dumps(plan.get("conflicts"), ensure_ascii=False))
        keys = [c["key"] for c in plan.get("conflicts", [])]
        check("plan: the DWG is the one thing to decide", keys == [DWG], keys)
        dwg = next((c for c in plan.get("conflicts", []) if c["key"] == DWG), {})
        check("plan: the DWG can be kept from either side or both",
              dwg.get("level") == "file" and dwg.get("options") == ["ours", "theirs", "both"], json.dumps(dwg))
        check("plan: nothing else comes in", plan.get("take") == [], plan.get("take"))
        check("plan: changed nothing", data_of(await call("project_status", {"path": p})).get("clean") is True)

        err = error_of(await call("project_combine", {"path": p, "action": "apply", "plan_id": plan["token"]}))
        check("apply without the decision: refused, naming the DWG", "decide" in err and DWG in err, err)
        err = error_of(await call("project_combine", {"path": p, "action": "apply", "plan_id": "000000000000",
                                                      "choices": {DWG: "both"}}))
        check("apply with a wrong plan id: refused", "new plan" in err, err)

        print("\n-- apply (DWG: keep both)")
        before = snapshot()
        done = data_of(await call("project_combine", {"path": p, "action": "apply", "plan_id": plan["token"],
                                                      "choices": {DWG: "both"}}))
        commit = done.get("commit", {})
        check("a combined version was saved on main", commit.get("branch") == "main"
              and commit.get("message") == f'Combined option "{OPTION}" into "main"',
              json.dumps(commit, ensure_ascii=False))
        copy = f"plans/site ({OPTION}).dwg"
        check("the option's DWG is kept next to ours", done.get("copies") == [copy]
              and (PROJ / copy).read_bytes() == b"AC1032\x00\x00 site, facade option"
              and (PROJ / DWG).read_bytes() == b"AC1032\x00\x00 site, main", done.get("copies"))
        check("the result lists both drawings as merged",
              sorted(m["file"] for m in done.get("merged", [])) == sorted([DXF, RHINO]))
        hist = data_of(await call("project_history", {"path": p, "limit": 5}))["versions"]
        check("history: the combined version is on top", hist and hist[0]["short"] == commit.get("short"))
        tl = data_of(await call("project_timeline", {"path": p}))
        top = next((v for v in tl.get("versions", []) if v.get("short") == commit.get("short")), {})
        check("timeline: the combined version has two parents", len(top.get("parents", [])) == 2,
              top.get("parents"))

        print("\n-- the combined drawings, compared")
        res = data_of(await call("project_compare", {"path": p, "old": main_before["short"], "new": "HEAD"}))
        by = {d["file"]: d for d in res.get("drawings", [])}
        for f in (DXF, RHINO):
            e = by.get(f, {})
            check(f"{f}: since main's last version only the facade moved (from the option)",
                  e.get("compared") == "objects" and counts(e) == (0, 0, 0, 1)
                  and abs(e["objects"]["moved"][0]["distance"] - FACADE_DY) < 1e-3,
                  json.dumps({"counts": e.get("counts"), "note": e.get("note")}, ensure_ascii=False))
        res = data_of(await call("project_compare", {"path": p, "old": OPTION, "new": "HEAD"}))
        by = {d["file"]: d for d in res.get("drawings", [])}
        for f in (DXF, RHINO):
            e = by.get(f, {})
            check(f"{f}: compared with the option only the stair moved (from main)",
                  e.get("compared") == "objects" and counts(e) == (0, 0, 0, 1)
                  and abs(e["objects"]["moved"][0]["distance"] - STAIR_DX) < 1e-3,
                  json.dumps({"counts": e.get("counts"), "note": e.get("note")}, ensure_ascii=False))
        for line in res.get("summary", []):
            print("    ", line)

        print("\n-- undo")
        und = data_of(await call("project_versions", {"path": p, "action": "undo_last"}))
        check("undo_last undoes the combine", und.get("undone", {}).get("op") == "combine", json.dumps(und))
        check("files are exactly as before the combine", snapshot() == before)
        head = data_of(await call("project_history", {"path": p, "limit": 1}))["versions"][0]
        check("main's last version is the one before the combine", head["id"] == main_before["id"])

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
        ok = False
    sys.exit(0 if ok else 1)
