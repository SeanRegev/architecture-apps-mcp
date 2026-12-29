"""Safety net: everything an MCP client (Claude Desktop) sees must not change by accident.

Compares tools (name, title, description, schemas, annotations, meta), resources, resource
templates and prompts against tests/snapshots/tool_surface.json.
Intended change? Rerun with UPDATE_SNAPSHOT=1 and review the diff of the golden file.
"""
import asyncio

from snapshot_util import compare_or_update

from arch_apps_mcp import server

MSG = "The MCP tool surface changed. If intended, rerun with UPDATE_SNAPSHOT=1."


def _dump(obj) -> dict:
    return obj.model_dump(by_alias=True, mode="json", exclude_none=False)


def _surface() -> dict:
    async def gather():
        return (await server.mcp.list_tools(), await server.mcp.list_resources(),
                await server.mcp.list_resource_templates(), await server.mcp.list_prompts())

    tools, resources, templates, prompts = asyncio.run(gather())
    out_tools = []
    for t in sorted(tools, key=lambda t: t.name):
        d = _dump(t)
        out_tools.append({
            "name": d["name"], "title": d.get("title"), "description": d.get("description"),
            "inputSchema": d.get("inputSchema"), "outputSchema": d.get("outputSchema"),
            "annotations": d.get("annotations"), "meta": d.get("_meta"),
        })

    def pick(items, keys, sort_key):
        return sorted(({k: _dump(i).get(k) for k in keys} for i in items), key=lambda x: str(x[sort_key]))

    return {
        "tool_count": len(out_tools),
        "tools": out_tools,
        "resources": pick(resources, ["uri", "name", "mimeType", "description"], "uri"),
        "resource_templates": pick(templates, ["uriTemplate", "name", "mimeType", "description"], "uriTemplate"),
        "prompts": sorted((_dump(p) for p in prompts), key=lambda p: p["name"]),
    }


def test_tool_surface_matches_golden():
    surface = _surface()
    golden = compare_or_update("tool_surface.json", surface, MSG)
    assert surface["tool_count"] == golden["tool_count"] == len(golden["tools"])
    assert len({t["name"] for t in surface["tools"]}) == surface["tool_count"]
