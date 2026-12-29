"""Calling a tool the way Claude does: the real function on the real server, with everything around it."""
from arch_apps_mcp import server


def call(name: str, *args, **kwargs):
    return server.mcp._tool_manager.get_tool(name).fn(*args, **kwargs)
