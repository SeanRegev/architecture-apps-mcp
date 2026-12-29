"""arch-apps MCP server: one connection from Claude to six architecture apps.

Only starts everything. The tools are in tools/ (general and project tools) and in each app's folder in
connectors/."""
from __future__ import annotations

from . import glow
from .connectors import installing, registry
from .tools import general, project
from .tools.registration import TOOLBOX, mcp


def _register_tools() -> None:
    """In the order Claude sees them."""
    general.register(TOOLBOX)
    for connector in registry.CONNECTORS:
        connector.register_tools(TOOLBOX)
    project.register(TOOLBOX)


_register_tools()


def main() -> None:
    installing.install_in_background()
    glow.retire_other()  # a frame left over from the version before an update
    glow.install_cleanup()  # main thread: the blue frames go away when the server ends
    mcp.run()


if __name__ == "__main__":
    main()
