"""Shared test settings: the tests never open the blue glow window (glow.py) for real."""
import os

os.environ["ARCH_APPS_GLOW"] = "false"

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server" / "src"))


@pytest.fixture(autouse=True)
def _pretend_tools_are_removed():
    """Some tests register tools on the real server: take them off again, so the order of the tests
    never matters."""
    server = sys.modules.get("arch_apps_mcp.server")
    before = _tool_names(server) if server else None
    yield
    if server:
        for name in _tool_names(server) - before:
            server.mcp.remove_tool(name)


def _tool_names(server) -> set[str]:
    return {t.name for t in server.mcp._tool_manager.list_tools()}
