"""End-to-end check of merge requests (Phase 6a, Hebrew: מיזוג) through the real MCP protocol
(stdio), like Claude Desktop. A Hebrew-named project with a real DXF (ezdxf). Option "בריכה"
(pool) and option "גינה" (garden) both start from the first version; each adds a new rectangle
in the same place of the plan (the two rectangles get the same DXF handle, as both sides count
handles from the same seed) and each moves the same wall differently. On "גינה" a merge request
from "בריכה" is opened: the view shows one overlap and one thing to decide, merge is refused,
then decide + acknowledge, merge, the timeline shows the request merged, and undo reopens it.

    uv run --no-cache --no-project --with ./server python tools/e2e/merge_request_e2e.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

import ezdxf
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

RESULTS = []
BASE = Path(tempfile.mkdtemp(prefix="merge-request-e2e-"))
HOME = BASE / "archapps-home"
PROJ = BASE / "Projects" / "וילה בהרצליה"
DXF = "תכניות/קומת קרקע.dxf"
POOL, GARDEN = "בריכה", "גינה"
HANDLES: dict[str, str] = {}


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  -- {detail}" if detail and not ok else ""))


def write_first(path: Path):
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 5
    for name in ("קירות", "POOL", "GARDEN"):
        doc.layers.add(name)
    HANDLES["wall"] = doc.modelspace().add_line((0, 0), (1000, 0),
                                                dxfattribs={"layer": "קירות"}).dxf.handle
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(path)


def add_work(path: Path, layer: str, box, wall_dy: float):
    doc = ezdxf.readfile(path)
    x0, y0, x1, y1 = box
    doc.modelspace().add_lwpolyline([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], close=True,
                                    dxfattribs={"layer": layer})
    doc.entitydb[HANDLES["wall"]].translate(0, wall_dy, 0)
    doc.saveas(path)


def data_of(res):
    if res.is_error:
        raise RuntimeError(" ".join(getattr(c, "text", "") for c in res.content))
    d = res.structured_content or json.loads(res.content[0].text)
    return d.get("result", d) if isinstance(d, dict) and set(d) == {"result"} else d


def error_of(res) -> str:
    return " ".join(getattr(c, "text", "") for c in res.content) if res.is_error else ""


async def main():
    write_first(PROJ / DXF)
    env = {**os.environ, "ARCH_APPS_HOME": str(HOME)}
    params = StdioServerParameters(command=sys.executable, args=["-m", "arch_apps_mcp.server"],
                                   env=env)
    async with stdio_client(params) as (rd, wr), ClientSession(rd, wr) as s:
        await s.initialize()
        call = s.call_tool
        tools = {t.name: t for t in (await s.list_tools()).tools}
        t = tools.get("project_combine")
        meta = (getattr(t, "meta", None) or {}) if t else {}
        check("project_combine is listed and bound to the timeline screen",
              t is not None and (meta.get("ui") or {}).get("resourceUri", "").endswith("timeline.html"),
              json.dumps(meta))
        check("its description says מיזוג", t is not None and "מיזוג" in (t.description or ""))
        p = str(PROJ)
        data_of(await call("project_save", {"path": p, "message": "גרסה ראשונה",
                                            "start_project": PROJ.name}))

        print(f"\n-- option '{POOL}' adds a pool, option '{GARDEN}' a garden in the same place")
        data_of(await call("project_versions", {"path": p, "action": "new_option", "name": POOL}))
        add_work(PROJ / DXF, "POOL", (100, 100, 400, 300), 30)
        data_of(await call("project_save", {"path": p, "message": "בריכה בחצר"}))
        data_of(await call("project_versions", {"path": p, "action": "switch_option", "name": "main"}))
        data_of(await call("project_versions", {"path": p, "action": "new_option", "name": GARDEN}))
        add_work(PROJ / DXF, "GARDEN", (300, 200, 600, 500), 60)
        data_of(await call("project_save", {"path": p, "message": "גינה בחצר"}))

        print("\n-- open a merge request")
        v = data_of(await call("project_combine", {"path": p, "action": "open_request",
                                                   "source": POOL}))
        rid = v.get("id")
        check("request m1 is open, from בריכה into גינה",
              rid == "m1" and v.get("state") == "open" and v.get("from") == POOL
              and v.get("into") == GARDEN, json.dumps({k: v.get(k) for k in ("id", "from", "into")},
                                                      ensure_ascii=False))
        check("one version on each side", len(v["versions"]["from"]) == 1
              and len(v["versions"]["into"]) == 1)
        ov = v.get("overlaps") or []
        check("the view shows one overlap (pool vs garden)", len(ov) == 1
              and ov[0]["ours"]["layer"] == "GARDEN" and ov[0]["theirs"]["layer"] == "POOL",
              json.dumps(ov, ensure_ascii=False))
        conf = (v.get("plan") or {}).get("conflicts") or []
        check("and one thing to decide (both moved the wall)", len(conf) == 1
              and conf[0]["level"] == "object", json.dumps(conf, ensure_ascii=False))
        oks = {c["key"]: c["ok"] for c in v.get("checks", [])}
        check("checks: on target and no open documents ok, conflicts and overlaps not",
              oks == {"on_target": True, "conflicts": False, "overlaps": False,
                      "open_documents": True}, json.dumps(oks))
        check("can't merge yet, two needs", v.get("can_merge") is False and len(v["needs"]) == 2)
        for line in v["needs"]:
            print("    ", line)
        again = data_of(await call("project_combine", {"path": p, "action": "open_request",
                                                       "source": POOL}))
        check("opening it again gives the same request", again.get("id") == "m1")
        err = error_of(await call("project_combine", {"path": p, "action": "merge", "id": rid}))
        check("merge is refused until every check passes", "can't be merged yet" in err, err)

        print("\n-- decide and acknowledge, then merge")
        v = data_of(await call("project_combine", {
            "path": p, "action": "decide", "id": rid, "choices": {conf[0]["key"]: "theirs"},
            "acknowledge": [ov[0]["key"]]}))
        check("now it can be merged", v.get("can_merge") is True and v.get("needs") == [],
              json.dumps(v.get("needs"), ensure_ascii=False))
        done = data_of(await call("project_combine", {"path": p, "action": "merge", "id": rid}))
        req, res = done.get("request", {}), done.get("result", {})
        check("the request is merged with the new version",
              req.get("state") == "merged" and req.get("merged_version") == res["commit"]["short"])
        check("the merge version has the request's message",
              res["commit"]["message"] == f'Merge request m1: "{POOL}" into "{GARDEN}"',
              res["commit"]["message"])
        doc = ezdxf.readfile(PROJ / DXF)
        layers = sorted(e.dxf.layer for e in doc.modelspace())
        wall_y = doc.entitydb[HANDLES["wall"]].dxf.start.y
        check("the drawing has the pool, the garden and the pool's wall",
              layers == sorted(["GARDEN", "POOL", "קירות"]) and abs(wall_y - 30) < 1e-6,
              f"{layers} wall y={wall_y}")

        tl = data_of(await call("project_timeline", {"path": p}))
        reqs = tl.get("requests") or []
        opts = {o["name"]: o for o in tl.get("options", [])}
        check("the timeline shows the request merged",
              reqs and reqs[0]["id"] == "m1" and reqs[0]["state"] == "merged",
              json.dumps(reqs, ensure_ascii=False))
        check("the merge version carries the request",
              any(x.get("request") == "m1" and x["short"] == res["commit"]["short"]
                  for x in tl.get("versions", [])))
        check("option בריכה is merged into גינה", opts.get(POOL, {}).get("merged_into") == GARDEN,
              json.dumps(opts.get(POOL), ensure_ascii=False))

        print("\n-- undo")
        und = data_of(await call("project_versions", {"path": p, "action": "undo_last"}))
        check("undo_last undoes the merge", und.get("undone", {}).get("op") == "combine",
              json.dumps(und, ensure_ascii=False))
        v = data_of(await call("project_combine", {"path": p, "action": "request", "id": rid}))
        check("the request is open again", v.get("state") == "open"
              and v.get("merged_version") is None)
        lst = data_of(await call("project_combine", {"path": p, "action": "list_requests"}))
        check("and listed as open", [r["id"] for r in lst.get("requests", [])] == ["m1"])
        doc = ezdxf.readfile(PROJ / DXF)
        check("the drawing is back to the garden option",
              sorted(e.dxf.layer for e in doc.modelspace()) == sorted(["GARDEN", "קירות"]))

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
