"""Entry point for the Claude extension: starts the arch-apps MCP server."""
import os
import sys

# The package lives in src/ next to this file; uv also installs it, this is a fallback.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from arch_apps_mcp.server import main  # noqa: E402

if __name__ == "__main__":
    main()
