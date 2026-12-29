"""The server as a whole: it starts, offers exactly the promised tools, and knows no app by name."""
import ast
import asyncio
import json
import os
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from arch_apps_mcp import __version__, glow, server
from arch_apps_mcp.connectors import installing, registry

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "server" / "src" / "arch_apps_mcp"

GENERAL = ["apps_status", "app_guide", "open_app", "install_addons", "backup_file"]
PROJECT = ["project_status", "project_history", "project_save", "project_versions", "project_timeline",
           "project_picture", "project_folder"]


def listed() -> list:
    return asyncio.run(server.mcp.list_tools())


# ------------------------------------------------------------------ starting
def test_main_installs_cleans_up_and_then_serves(monkeypatch):
    order = []
    for owner, name in ((installing, "install_in_background"), (glow, "retire_other"),
                        (glow, "install_cleanup"), (server.mcp, "run")):
        monkeypatch.setattr(owner, name, lambda name=name: order.append(name))
    server.main()
    assert order == ["install_in_background", "retire_other", "install_cleanup", "run"]


def test_a_real_client_over_stdio(tmp_path):
    async def session():
        env = {"PYTHONPATH": str(PACKAGE.parent), "PATH": os.environ["PATH"], "ARCH_APPS_NO_AUTO_INSTALL": "1",
               "ARCH_APPS_HOME": str(tmp_path / "ArchApps")}
        params = StdioServerParameters(command=sys.executable, args=["-m", "arch_apps_mcp.server"], env=env)
        async with stdio_client(params) as (read, write), ClientSession(read, write) as client:
            await client.initialize()
            tools = {t.name for t in (await client.list_tools()).tools}
            status = await client.call_tool("apps_status", {})
            blocked = await client.call_tool("rhino_run_python", {"code": "rs.DeleteObjects(x)"})
            return tools, status, blocked

    def failed(answer) -> bool:
        return getattr(answer, "is_error", getattr(answer, "isError", None))

    tools, status, blocked = asyncio.run(session())
    assert tools == {t.name for t in listed()} and len(tools) == 36
    assert not failed(status) and '"rhino"' in status.content[0].text
    assert failed(blocked) and "allow_delete" in blocked.content[0].text


# ------------------------------------------------------------------ what Claude is offered
def test_the_general_tools_come_first_and_the_project_tools_last():
    names = [t.name for t in listed()]
    assert names[:len(GENERAL)] == GENERAL and names[-len(PROJECT):] == PROJECT
    apps = [n.split("_")[0] for n in names[len(GENERAL):-len(PROJECT)]]
    assert list(dict.fromkeys(apps)) == ["autocad", "rhino", "revit", "adobe"]


def test_looking_is_marked_as_looking():
    hints = {t.name: t.annotations.model_dump(by_alias=True)["readOnlyHint"] for t in listed()}
    assert hints["apps_status"] and hints["revit_capture_view"]
    assert not hints["open_app"] and not hints["rhino_run_python"]


def test_the_instructions_hold_the_core_rules():
    for must in ("apps_status", "open_app", "allow_delete", "capture", "A-WALL-EXT", "Hebrew", "app_guide"):
        assert must in server.mcp.instructions, must


def test_the_extension_manifest_matches():
    manifest = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
    assert {t["name"] for t in manifest["tools"]} == {t.name for t in listed()}
    assert manifest["server"]["type"] == "uv" and manifest["manifest_version"] == "0.4"
    assert manifest["version"] == __version__


# ------------------------------------------------------------------ one place for each app
SHARED = [PACKAGE / "server.py", *(f for folder in ("tools", "versions", "core")
                                   for f in sorted((PACKAGE / folder).rglob("*.py")))]


def app_names_in(code: str) -> list[str]:
    """The text constants in `code` that are exactly the name of an app."""
    return [node.value for node in ast.walk(ast.parse(code))
            if isinstance(node, ast.Constant) and node.value in registry.names()]


@pytest.mark.parametrize("file", SHARED, ids=lambda f: f.relative_to(PACKAGE).as_posix())
def test_shared_code_knows_no_app_by_name(file):
    """What an app needs belongs in its connector, so that adding an app never means changing shared code."""
    assert app_names_in(file.read_text(encoding="utf-8")) == []


def test_the_check_finds_an_app_name():
    code = 'if app == "autocad" and other in {"revit": 1}: print("Open Rhino")'
    assert app_names_in(code) == ["autocad", "revit"]
