"""End-to-end check of DWG drawings through hidden DXF copies (fix 2), through the real MCP
protocol (stdio) like Claude Desktop, with a stand-in "AutoCAD for Mac" in live mode.

The server runs as a separate process. The stand-in AutoCAD is a thread in this script that does
what archapps_live.lsp does in a real AutoCAD: it writes live.txt (heartbeat) and answers the jobs
in ~/ArchApps/autocad (pending.txt -> job-<id>.lsp -> job-<id>.result.txt). It understands the
jobs the server sends: which drawing is in front (DWGPREFIX/DWGNAME/DBMOD), DXFOUT (writes the DXF
copy) and the script that turns a combined DXF back into a DWG. Its "DWG" files are b"AC1032" +
DXF text, so the copies can be checked for Hebrew text and layers.

Steps: a Hebrew-named project with "פרויקטים/דירה/תוכנית קומה.dwg" open in AutoCAD; saving
versions makes copies (keyed by content id); project_compare compares the DWG object by object;
two options move different walls; project_combine combines the DWG object by object and AutoCAD
saves it back as DWG; with live mode off a save says why no copy was made.

    uv run --no-cache --no-project --with ./server python tools/e2e/dwg_e2e.py
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

import ezdxf
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

RESULTS = []
BASE = Path(tempfile.mkdtemp(prefix="dwg-e2e-"))
HOME = BASE / "archapps-home"
ACAD = HOME / "autocad"
PROJ = BASE / "עבודות" / "דירה בתל אביב"
DWG = "פרויקטים/דירה/תוכנית קומה.dwg"
OPTION = "חלופה ב"
LAYER, TEXT = "קירות", "קיר חיצוני"


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  -- {detail}" if detail and not ok else ""))


# ------------------------------------------------------------------ drawings
def dwg_bytes(moves: dict[int, float] | None = None, handles: list | None = None) -> bytes:
    """A stand-in DWG: header + a DXF with 4 walls (fixed handles) and a Hebrew text."""
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 5
    doc.layers.add(LAYER)
    msp = doc.modelspace()
    for i in range(4):
        dy = (moves or {}).get(i, 0.0)
        e = msp.add_line((0, i * 100 + dy), (500, i * 100 + dy), dxfattribs={"layer": LAYER})
        if handles is not None:
            handles.append(e.dxf.handle)
    msp.add_text(TEXT, dxfattribs={"layer": LAYER, "insert": (0, -50)})
    s = io.StringIO()
    doc.write(s)
    return b"AC1032" + s.getvalue().encode("utf-8")


def read_copy(data: bytes):
    return ezdxf.read(io.StringIO((data[6:] if data[:4] == b"AC10" else data).decode("utf-8")))


# ------------------------------------------------------------------ stand-in AutoCAD for Mac
def lisp(v) -> str:
    if v is None:
        return "nil"
    if v is True:
        return "T"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return "(" + " ".join(lisp(x) for x in v) + ")"


class FakeAutoCAD(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.front: Path | None = None
        self.live = True
        self.stop = False
        self.jobs: list[str] = []
        self.user_name_changes = 0

    def answer(self, code: str):
        self.jobs.append(code)
        if "_.DXFOUT" in code:
            out = re.search(r'"_\.DXFOUT" "(.+?)"', code).group(1)
            Path(out).write_bytes(self.front.read_bytes()[6:])
            name = f"{self.front.parent}/{self.front.name}"
            return [name, 0, name, 0, 0]
        if "archapps_live.scr" in code:
            scr = Path(re.search(r'\(open "(.+?)" "a"\)', code).group(1))
            lines = scr.read_text(encoding="utf-8").splitlines()
            src = Path(lines[lines.index("_.OPEN") + 1].strip('"'))
            dst = Path(lines[lines.index("_.SAVEAS") + 2].strip('"'))
            dst.write_bytes(b"AC1032" + src.read_bytes())
            return "started"
        if '(getvar "DWGTITLED")' in code or '(getvar "DWGNAME")' in code:
            if self.front is None:
                return [None, None, 0, 0]
            if "aa-layer-count" in code:  # info(): for the version picture
                return [self.front.name, str(self.front.parent) + "/", 5, "Model", 1, 5, 0, ["Model"]]
            return [str(self.front.parent) + "/", self.front.name, 0, 1]
        raise RuntimeError("unknown job")

    def run(self):
        ACAD.mkdir(parents=True, exist_ok=True)
        last = None
        while not self.stop:
            if self.live:
                (ACAD / "live.txt").write_text("2 now", encoding="utf-8")
            else:
                (ACAD / "live.txt").unlink(missing_ok=True)
            pend = ACAD / "pending.txt"
            job = pend.read_text(encoding="utf-8").strip() if pend.exists() else None
            if self.live and job and job != last:
                last = job
                code = (ACAD / f"job-{job}.lsp").read_text(encoding="utf-8")
                try:
                    text = lisp([self.answer(code), [5, 1], [5, 1]])
                except Exception as e:  # noqa: BLE001
                    text = f"ERROR: {e}"
                tmp = ACAD / f"job-{job}.tmp"
                tmp.write_text(text, encoding="utf-8")
                os.replace(tmp, ACAD / f"job-{job}.result.txt")
            time.sleep(0.05)


# ------------------------------------------------------------------ helpers
def data_of(res):
    if res.is_error:
        raise RuntimeError(" ".join(getattr(c, "text", "") for c in res.content))
    d = res.structured_content or json.loads(res.content[0].text)
    return d.get("result", d) if isinstance(d, dict) else d


def copies() -> list[Path]:
    return sorted((PROJ / ".archgit" / "dwg").glob("*.dxf"))


def content_id(rel: str) -> str:
    import hashlib
    data = (PROJ / rel).read_bytes()
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


# ------------------------------------------------------------------ the run
async def main():
    (PROJ / Path(DWG).parent).mkdir(parents=True)
    handles: list = []
    (PROJ / DWG).write_bytes(dwg_bytes(handles=handles))
    acad = FakeAutoCAD()
    acad.front = PROJ / DWG
    acad.start()
    env = {**os.environ, "ARCH_APPS_HOME": str(HOME), "ARCH_APPS_GLOW": "false"}
    params = StdioServerParameters(command=sys.executable, args=["-m", "arch_apps_mcp.server"], env=env)
    try:
        async with stdio_client(params) as (rd, wr), ClientSession(rd, wr) as s:
            await s.initialize()
            call = s.call_tool
            p = str(PROJ)

            print("-- first version, the drawing open in AutoCAD (live mode on)")
            t0 = time.time()
            out = data_of(await call("project_save", {"path": p, "message": "גרסה ראשונה",
                                                      "start_project": PROJ.name}))
            check("save: a copy of the DWG was made", out.get("dwg_copies", {}).get("made") == [DWG],
                  json.dumps(out.get("dwg_copies"), ensure_ascii=False))
            print(f"     (save took {time.time() - t0:.1f} s)")
            check("the copy is keyed by the DWG's content id",
                  [c.stem for c in copies()] == [content_id(DWG)], [c.name for c in copies()])
            doc = read_copy(copies()[0].read_bytes())
            check("Hebrew layer and text survive in the copy", LAYER in doc.layers and
                  [t.dxf.text for t in doc.modelspace().query("TEXT")] == [TEXT])
            check("the job never named the drawing in Hebrew (compared outside AutoCAD)",
                  all("תוכנית" not in j for j in acad.jobs if "DXFOUT" in j))

            print("\n-- a wall moves 30 cm, saved again")
            (PROJ / DWG).write_bytes(dwg_bytes({1: 30.0}))
            out = data_of(await call("project_save", {"path": p, "message": "קיר הוזז"}))
            check("second save made a second copy", len(copies()) == 2 and out["dwg_copies"]["made"] == [DWG])
            res = data_of(await call("project_compare", {"path": p, "old": "HEAD~1", "new": "HEAD"}))
            e = res["drawings"][0]
            check("compare reads the DWG object by object through the copies",
                  e.get("compared") == "objects" and e.get("via_copy") is True, json.dumps(
                      {k: e.get(k) for k in ("compared", "note", "via_copy")}, ensure_ascii=False))
            check("compare: one wall moved", e.get("counts", {}).get("moved") == 1, json.dumps(e.get("counts")))
            for line in res.get("summary", []):
                print("    ", line)

            print(f"\n-- option '{OPTION}' moves wall 0, main moves wall 3")
            data_of(await call("project_versions", {"path": p, "action": "new_option", "name": OPTION}))
            (PROJ / DWG).write_bytes(dwg_bytes({1: 30.0, 0: 20.0}))
            data_of(await call("project_save", {"path": p, "message": "קיר צפוני"}))
            data_of(await call("project_versions", {"path": p, "action": "switch_option", "name": "main"}))
            (PROJ / DWG).write_bytes(dwg_bytes({1: 30.0, 3: -40.0}))
            data_of(await call("project_save", {"path": p, "message": "קיר דרומי"}))
            plan = data_of(await call("project_combine", {"path": p, "source": OPTION}))
            for line in plan.get("summary", []):
                print("    ", line)
            check("plan: the DWG is combined object by object",
                  [m["file"] for m in plan.get("merged", [])] == [DWG] and not plan.get("conflicts"),
                  json.dumps(plan.get("conflicts"), ensure_ascii=False))
            done = data_of(await call("project_combine", {"path": p, "action": "apply",
                                                          "plan_id": plan["token"]}))
            got = read_copy((PROJ / DWG).read_bytes())
            ys = sorted(round(e.dxf.start.y) for e in got.modelspace().query("LINE"))
            check("apply: AutoCAD saved the combined DWG with both walls moved",
                  (PROJ / DWG).read_bytes()[:6] == b"AC1032" and ys == [20, 130, 200, 260], ys)
            check("apply: the combined DWG has its own copy", content_id(DWG) in [c.stem for c in copies()])
            check("apply: the combined version is saved", done.get("commit", {}).get("short"))
            st = data_of(await call("project_status", {"path": p}))
            check("no unsaved changes after the combine", st.get("clean") is True)

            print("\n-- live mode off: the save says why there is no copy")
            acad.live = False
            time.sleep(0.2)
            (ACAD / "live.txt").unlink(missing_ok=True)
            (PROJ / DWG).write_bytes(dwg_bytes({2: 10.0}))
            out = data_of(await call("project_save", {"path": p, "message": "בלי אוטוקאד"}))
            sk = (out.get("dwg_copies") or {}).get("skipped") or []
            check("save without live mode: skipped with a plain reason",
                  sk and sk[0]["file"] == DWG and "live mode" in sk[0]["reason"],
                  json.dumps(out.get("dwg_copies"), ensure_ascii=False))
            if sk:
                print("     reason:", sk[0]["reason"])
            res = data_of(await call("project_compare", {"path": p, "old": "HEAD~1", "new": "HEAD"}))
            e = res["drawings"][0]
            check("compare without a copy falls back to the file", e.get("compared") == "file" and e.get("note"))
    finally:
        acad.stop = True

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
