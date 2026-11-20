import asyncio, json, os, sys, tempfile
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
d=Path(tempfile.mkdtemp())/"וילה"; d.mkdir(); (d/"plan.dwg").write_bytes(b"v1")
async def main():
    env={**os.environ,"ARCH_APPS_HOME":str(d.parent/"h")}
    async with stdio_client(StdioServerParameters(command=sys.executable,args=["-m","arch_apps_mcp.server"],env=env)) as (r,w):
        async with ClientSession(r,w) as s:
            init=await s.initialize()
            print("server extensions:", getattr(init.capabilities,"extensions",None))
            tools={t.name:t for t in (await s.list_tools()).tools}
            print(len(tools), tools["project_timeline"].meta)
            await s.call_tool("project_save",{"path":str(d/"plan.dwg"),"message":"גרסה ראשונה","start_project":"וילה"})
            (d/"plan.dwg").write_bytes(b"v2"); await s.call_tool("project_save",{"path":str(d),"message":"stairs north"})
            res=await s.call_tool("project_timeline",{"path":str(d)})
            data=res.structured_content or json.loads(res.content[0].text)
            data=data.get("result",data)
            print("versions:", [v["message"] for v in data["versions"]], "options:", [o["name"] for o in data["options"]])
            rr=await s.read_resource("ui://arch-apps/timeline.html")
            c=rr.contents[0]; print("resource:", c.mime_type, len(c.text), "bytes, external refs:", "https://" in c.text)
            pic=await s.call_tool("project_picture",{"path":str(d)}); print("picture without one:", pic.is_error)
asyncio.run(main())
