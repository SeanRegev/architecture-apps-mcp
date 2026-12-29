"""The error whose message Claude and the user see."""
from __future__ import annotations

try:  # mcp 2.x: only ToolError messages are shown to the model
    from mcp.server.mcpserver.exceptions import ToolError as _Base
except ImportError:  # mcp 1.x
    _Base = Exception


class BridgeError(_Base):
    """An error whose message is safe and useful to show to Claude and the user."""
