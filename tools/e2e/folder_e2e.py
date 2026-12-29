import asyncio, json, os, sys, tempfile, hashlib
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
R=[]
def check(n, ok, d=""):
    R.append((n, bool(ok))); print(("PASS " if ok else "FAIL ")+n+("" if ok else f"  -- {str(d)[:300]}"))
BASE=Path(tempfile.mkdtemp(prefix="e2e2-")); HOME=BASE/"home"; DL=HOME/"Downloads"; DL.mkdir(parents=True)
files={"וילה הרצליה_v3_final.dwg": b"AC1032\x00 ground floor xref: site.dwg\x00", "site.dwg": b"AC1032 site",
       "וילה הרצליה.pdf": b"%PDF sheets", "tax 2025.xlsx": b"tax", "cv.docx": b"cv"}
for k,v in files.items(): (DL/k).write_bytes(v)
h=lambda: {p.relative_to(BASE).as_posix(): hashlib.sha1(p.read_bytes()).hexdigest() for p in BASE.rglob("*") if p.is_file() and "ArchApps" not in p.parts}
async def main():
    env={**os.environ,"HOME":str(HOME),"USERPROFILE":str(HOME),"ARCH_APPS_HOME":str(HOME/"ArchApps")}
    async with stdio_client(StdioServerParameters(command=sys.executable,args=["-m","arch_apps_mcp.server"],env=env)) as (r,w):
        async with ClientSession(r,w) as s:
            await s.initialize()
            async def call(t, **a):
                res=await s.call_tool(t,a); txt="".join(getattr(c,"text","") for c in res.content)
                return {"__error__":txt} if res.is_error else json.loads(txt)
            tools={t.name for t in (await s.list_tools()).tools}
            check("36 tools incl. project_folder", len(tools)==36 and "project_folder" in tools, len(tools))
            plan_dwg=str(DL/"וילה הרצליה_v3_final.dwg")
            c=await call("project_folder", path=plan_dwg, action="check")
            check("Downloads is flagged as not a good project folder", c.get("ok") is False and c.get("risky") is True, c)
            check("suggested name drops _v3_final", c.get("suggested_name")=="וילה הרצליה", c.get("suggested_name"))
            before=h()
            p=await call("project_folder", path=plan_dwg, action="plan", name="וילה הרצליה")
            check("plan made, nothing moved yet", "plan_id" in p and h()==before, p)
            allp=set(p.get("move",[]))|{x["file"] for x in p.get("copy",[])}
            check("plan takes the drawing, its xref and its sheets, leaves tax/cv", {"וילה הרצליה_v3_final.dwg","site.dwg","וילה הרצליה.pdf"}<=allp and "tax 2025.xlsx" in p.get("leave",[]), p)
            check("drawing with an xref is copied, not moved", "וילה הרצליה_v3_final.dwg" in {x["file"] for x in p.get("copy",[])}, p)
            print("   summary:", p.get("summary"))
            a=await call("project_folder", path=plan_dwg, action="apply", plan_id=p["plan_id"])
            tgt=Path(a.get("target",""))
            check("apply: files in the new folder, byte-exact", all((tgt/f).read_bytes()==files[f] for f in allp) and not a.get("failed"), a)
            check("apply: originals of copied files still in Downloads", (DL/"וילה הרצליה_v3_final.dwg").exists() and (DL/"site.dwg").exists())
            sv=await call("project_save", path=str(tgt/"וילה הרצליה_v3_final.dwg"), message="גרסה ראשונה", start_project="וילה הרצליה")
            check("start the project in the new folder (no apps open: skipped quietly)", sv.get("saved") and (print("   apps:", sv.get("apps")) or True), sv)
            check("no pictures when nothing is open", sv.get("pictures",{}).get("pictures")==[], sv.get("pictures"))
            (tgt/"site.dwg").write_bytes(b"AC1032 site v2")
            rs=await call("project_versions", path=str(tgt), action="restore", version="HEAD", files=["site.dwg"], put_aside=True)
            check("go back with put_aside, apps reload step runs (nothing open)", "apps" in rs and (tgt/"site.dwg").read_bytes()==files["site.dwg"], rs)
            u=await call("project_folder", path=plan_dwg, action="undo", plan_id=p["plan_id"])
            check("undo the move keeps the project folder (it has history and changes)", "kept" in u, u)
    print(f"\n{sum(ok for _,ok in R)}/{len(R)} passed")
asyncio.run(main())
