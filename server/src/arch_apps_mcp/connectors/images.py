"""Pictures of the user's work, as tools hand them to Claude."""
from __future__ import annotations

try:  # mcp 2.x
    from mcp.server.mcpserver import Image
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import Image


def png(data: bytes) -> Image:
    """A PNG as a tool's answer, so Claude sees it as a picture."""
    return Image(data=data, format="png")
