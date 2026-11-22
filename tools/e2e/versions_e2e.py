"""End-to-end test of PR #11 through the real MCP protocol (stdio), like Claude Desktop."""
import asyncio, json, os, sys, tempfile, time
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

RESULTS = []
BASE = Path(tempfile.mkdtemp(prefix="e2e-"))
HOME = BASE / "archapps-home"
PROJ = BASE / "Projects" / "וילה הרצליה"        # Hebrew project folder name with a space


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  -- {detail}" if detail and not ok else ""))


def setup_folder():
    (PROJ / "Sheets").mkdir(parents=True)
    (PROJ / "Renders").mkdir()
    files = {
        "תוכנית קומת קרקע.dwg": b"AC1032\x00\x00\xff\xfe ground floor v1",
        "model.3dm": b"3D Geometry File Format \x00\x01 v1",
        "Sheets/A101 חזית.pdf": b"%PDF-1.7\n\x00\xe2\xe3 facade v1",
        "Sheets/sheets.indd": b"\x06\x06\xed\xf5\xd8\x1dF\xe5 indd v1",
    }
    junk = {
        "תוכנית קומת קרקע_backup-2026-11-19.dwg": b"backup", "model.3dmbak": b"rhino bak",
        "Tower.0001.rvt": b"revit bak", "~$sheets.indd": b"lock", ".DS_Store": b"mac",
        "Renders/view1.png": b"render", "plan.dwl": b"acad lock",
    }
    for rel, data in {**files, **junk}.items():
        p = PROJ / rel; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(data)
    (PROJ / ".archignore").write_text("# renders are made again anyway\nRenders/\n", encoding="utf-8")
    return files, junk


def snapshot(rels):
    return {r: (PROJ / r).read_bytes() for r in rels if (PROJ / r).exists()}


async def main():
    files, junk = setup_folder()
    plan = str(PROJ / "תוכנית קומת קרקע.dwg")
    env = {**os.environ, "ARCH_APPS_HOME": str(HOME)}
    params = StdioServerParameters(command=sys.executable, args=["-m", "arch_apps_mcp.server"], env=env)
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()

            async def call(tool, **args):
                res = await s.call_tool(tool, args)
                text = "".join(getattr(c, "text", "") for c in res.content)
                if res.is_error:
                    return {"__error__": text}
                try:
                    return json.loads(text)
                except Exception:
                    return {"__text__": text}

            tools = {t.name: t for t in (await s.list_tools()).tools}
            check("server lists 39 tools", len(tools) == 39, str(len(tools)))
            check("the 4 project tools are there", {"project_status", "project_history", "project_save", "project_versions"} <= tools.keys())
            check("status/history marked read-only, save/versions not",
                  tools["project_status"].annotations.read_only_hint and tools["project_history"].annotations.read_only_hint
                  and not tools["project_save"].annotations.read_only_hint and not tools["project_versions"].annotations.read_only_hint)

            # --- not a project yet
            st = await call("project_status", path=plan)
            check("outside a project: friendly hint, names the folder", st.get("project") is None and Path(st["folder"]) == PROJ, st)
            e = await call("project_save", path=plan, message="x")
            check("save outside a project asks for a name (no crash)", "__error__" in e, e)

            # --- start + first version
            r1 = await call("project_save", path=plan, message="גרסה ראשונה: קונספט", start_project="וילה הרצליה")
            tracked = r1.get("started", {}).get("files", [])
            check("start project + first version", r1.get("saved", {}).get("message") == "גרסה ראשונה: קונספט", r1)
            check("tracks the drawings, sheets and .archignore (Hebrew names ok)",
                  sorted(tracked) == sorted(list(files) + [".archignore"]), tracked)
            check("backups/locks/Revit backup/renders NOT tracked", not any(j in tracked for j in junk), tracked)
            st = await call("project_status", path=str(PROJ / "Sheets" / "sheets.indd"))
            check("status from a file in a subfolder: clean", st.get("clean") is True and st.get("project") == "וילה הרצליה", st)
            e = await call("project_save", path=plan, message="nothing changed")
            check("saving with no changes: plain error", "__error__" in e and "git" not in e["__error__"].lower(), e)

            # --- second version
            (PROJ / "תוכנית קומת קרקע.dwg").write_bytes(b"AC1032\x00\x00\xff\xfe ground floor v2 stairs north")
            (PROJ / "Sheets/A101 חזית.pdf").unlink()
            st = await call("project_status", path=plan)
            check("status sees 1 changed + 1 deleted", st.get("changed") == ["תוכנית קומת קרקע.dwg"] and st.get("deleted") == ["Sheets/A101 חזית.pdf"], st)
            r2 = await call("project_save", path=plan, message="Stairs moved to the north wall")
            check("version 2 saved", r2.get("changed") == ["תוכנית קומת קרקע.dwg"] and r2.get("deleted") == ["Sheets/A101 חזית.pdf"], r2)

            # --- approval with spaces, option with space
            a = await call("project_versions", path=plan, action="approve", name="client approved 3 Dec")
            check("approval with spaces", a.get("tag") == "client approved 3 Dec", a)
            o = await call("project_versions", path=plan, action="new_option", name="option B")
            check("new option 'option B'", o.get("branch") == "option B" and o.get("switched") is True, o)
            (PROJ / "model.3dm").write_bytes(b"3D Geometry File Format \x00\x01 kitchen north")
            (PROJ / "Sheets/new detail.dwg").write_bytes(b"AC1032 detail")
            r3 = await call("project_save", path=plan, message="Kitchen on the north + new detail")
            check("version on option B", r3.get("branch") == "option B", r3)

            # --- switch with unsaved work: must refuse, then put aside
            (PROJ / "model.3dm").write_bytes(b"UNSAVED WORK on option B")
            e = await call("project_versions", path=plan, action="switch_option", name="main")
            check("switch with unsaved work refuses and names the file", "__error__" in e and "model.3dm" in e["__error__"] and "uncommitted" not in e["__error__"], e)
            check("...and the unsaved work is still on disk", (PROJ / "model.3dm").read_bytes() == b"UNSAVED WORK on option B")
            sw = await call("project_versions", path=plan, action="switch_option", name="main", put_aside=True)
            check("switch with put_aside works", sw.get("branch") == "main" and sw.get("put_aside"), sw)
            check("main's files on disk: model v1, new detail gone",
                  (PROJ / "model.3dm").read_bytes() == files["model.3dm"] and not (PROJ / "Sheets/new detail.dwg").exists())
            check("ignored files untouched by switch", snapshot(junk) == junk)

            # --- compare approval vs option
            d = await call("project_history", path=plan, show="changes", old="client approved 3 Dec", new="option B")
            ch = d.get("changes", {})
            check("compare approval vs option B", ch.get("changed") == ["model.3dm"] and ch.get("added") == ["Sheets/new detail.dwg"], d)

            # --- history
            h = await call("project_history", path=plan, show="versions")
            msgs = [v["message"] for v in h.get("versions", [])]
            check("history on main: newest first", msgs == ["Stairs moved to the north wall", "גרסה ראשונה: קונספט"], msgs)
            check("approval shows on its version", "client approved 3 Dec" in h["versions"][0]["tags"], h["versions"][0])
            ops = await call("project_history", path=plan, show="options")
            check("options list main + option B", sorted(b["name"] for b in ops["options"]["branches"]) == ["main", "option B"], ops)

            # --- restore one file from version 1, then undo it
            v1 = h["versions"][1]["short"]
            before = snapshot(files)
            rs = await call("project_versions", path=plan, action="restore", version=v1, files=["Sheets/A101 חזית.pdf"])
            check("restore deleted sheet from version 1", (PROJ / "Sheets/A101 חזית.pdf").read_bytes() == files["Sheets/A101 חזית.pdf"], rs)
            st = await call("project_status", path=plan)
            check("restored file shows as uncommitted (branch not moved)", st.get("added") == ["Sheets/A101 חזית.pdf"], st)
            u = await call("project_versions", path=plan, action="undo_last")
            check("undo the restore", u.get("undone", {}).get("op") == "restore" and not (PROJ / "Sheets/A101 חזית.pdf").exists(), u)

            # --- undo_version (revert) of version 2 -> sheet back, plan v1
            rv = await call("project_versions", path=plan, action="undo_version", version=h["versions"][0]["short"])
            check("undo a past version as a new version",
                  rv.get("commit") and (PROJ / "תוכנית קומת קרקע.dwg").read_bytes() == files["תוכנית קומת קרקע.dwg"]
                  and (PROJ / "Sheets/A101 חזית.pdf").exists(), rv)
            u = await call("project_versions", path=plan, action="undo_last")
            check("undo the undo-version", u.get("undone", {}).get("op") == "revert"
                  and (PROJ / "תוכנית קומת קרקע.dwg").read_bytes() == b"AC1032\x00\x00\xff\xfe ground floor v2 stairs north", u)

            # --- bring back the put-aside work on option B
            await call("project_versions", path=plan, action="switch_option", name="option B")
            pa = await call("project_history", path=plan, show="put_aside")
            check("put-aside list has 1 entry", len(pa.get("put_aside", [])) == 1, pa)
            bb = await call("project_versions", path=plan, action="bring_back")
            check("bring back unsaved work exactly", (PROJ / "model.3dm").read_bytes() == b"UNSAVED WORK on option B", bb)

            # --- validation + read-only
            e = await call("project_versions", path=plan, action="restore")
            check("restore without a version: friendly message", "__error__" in e, e)
            e = await call("project_versions", path=plan, action="switch_option", name="no such option")
            check("unknown option: plain error", "__error__" in e and "git" not in e["__error__"].lower(), e)
            e = await call("project_history", path=plan, show="changes", old="zz")
            check("unknown version: plain error", "__error__" in e, e)

            # --- nested project refused
            sub = await call("project_save", path=str(PROJ / "Sheets"), message="x", start_project="nested")
            check("can't start a project inside a project: refuses, names the parent, saves nothing",
                  "__error__" in sub and "וילה הרצליה" in sub["__error__"] and not (PROJ / "Sheets" / ".archgit").exists(), sub)

            # --- big file
            big = PROJ / "Revit model.rvt"
            with open(big, "wb") as f:
                for i in range(300):
                    f.write(os.urandom(1024 * 1024))
            t = time.time()
            rb = await call("project_save", path=plan, message="Big Revit model (300 MB)", files=["Revit model.rvt"])
            dt = time.time() - t
            check(f"save a 300 MB file ({dt:.1f}s)", rb.get("added") == ["Revit model.rvt"], rb)
            st = await call("project_status", path=plan)
            check("300 MB file flagged as large", "Revit model.rvt" in st.get("large", []), st)
            orig = big.read_bytes()[:4096]
            big.write_bytes(b"corrupted")
            t = time.time()
            rs = await call("project_versions", path=plan, action="restore", version="HEAD", files=["Revit model.rvt"], put_aside=True)
            dt2 = time.time() - t
            check(f"restore the 300 MB file exactly ({dt2:.1f}s)", big.stat().st_size == 300 * 1024 * 1024 and big.read_bytes()[:4096] == orig, rs)

            ops = await call("project_history", path=plan, show="operations", limit=50)
            check("every action is in the undo log", len(ops.get("operations", [])) >= 12, len(ops.get("operations", [])))

    # read-only mode in a fresh server
    env_ro = {**env, "ARCH_APPS_READ_ONLY": "1"}
    async with stdio_client(StdioServerParameters(command=sys.executable, args=["-m", "arch_apps_mcp.server"], env=env_ro)) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            res = await s.call_tool("project_save", {"path": plan, "message": "should be blocked"})
            check("read-only mode blocks saving", res.is_error)
            res = await s.call_tool("project_status", {"path": plan})
            check("read-only mode still allows status", not res.is_error)

    size = sum(p.stat().st_size for p in (PROJ / ".archgit").rglob("*") if p.is_file())
    print(f"\n.archgit size: {size/1e6:.0f} MB  (project files: {sum(p.stat().st_size for p in PROJ.rglob('*') if p.is_file() and '.archgit' not in p.parts)/1e6:.0f} MB)")
    print(f"activity log: {(HOME/'logs'/'activity.log').exists()}")
    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
    for n, ok, d in RESULTS:
        if not ok:
            print("  FAILED:", n, "->", str(d)[:400])


asyncio.run(main())
