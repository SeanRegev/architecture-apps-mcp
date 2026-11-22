"""The Phase 4 compare tools through the MCP server: project_compare and project_compare_picture.

In-process (server.mcp.list_tools / call_tool) and over the real MCP protocol (stdio, like
Claude Desktop), with real projects and real DXF / Rhino drawings.
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import compare_picture, drawing_compare, project, server  # noqa: E402

ezdxf = pytest.importorskip("ezdxf")

PNG_SIG = b"\x89PNG\r\n\x1a\n"
TOOLS = ("project_compare", "project_compare_picture")


def run(coro):
    return asyncio.run(coro)


def tools() -> dict:
    return {t.name: t for t in run(server.mcp.list_tools())}


def meta_of(t) -> dict:
    d = t.model_dump(by_alias=True)
    return d.get("_meta") or d.get("meta") or {}


def schema_of(t) -> dict:
    return t.input_schema if hasattr(t, "input_schema") else t.inputSchema


def _call(name: str, args: dict):
    """-> (is_error, content blocks, structured)  (errors may be raised or returned as isError)"""
    try:
        r = run(server.mcp.call_tool(name, args))
    except Exception as e:  # the SDK raises ToolError when called in-process
        return True, [{"type": "text", "text": str(e)}], None
    if isinstance(r, tuple):
        content, structured = r
        blocks = [c.model_dump() if hasattr(c, "model_dump") else c for c in content]
        return False, blocks, structured
    if hasattr(r, "content"):
        blocks = [c.model_dump() for c in r.content]
        return bool(getattr(r, "is_error", getattr(r, "isError", False))), blocks, \
            getattr(r, "structured_content", getattr(r, "structuredContent", None))
    blocks = [c.model_dump() if hasattr(c, "model_dump") else c for c in r]
    return False, blocks, None


def _data(blocks, structured):
    data = structured if structured else json.loads(blocks[0]["text"])
    if isinstance(data, dict) and "drawings" not in data and "result" in data:
        data = data["result"]
    return data


def _text(blocks) -> str:
    return " ".join(b.get("text", "") or "" for b in blocks)


def dxf(tmp: Path, extra_line: bool = False, base: bytes | None = None) -> bytes:
    if base is None:
        doc = ezdxf.new("R2010")
        doc.header["$INSUNITS"] = 5
        doc.layers.add("A-WALL", color=1)
        doc.modelspace().add_line((0, 0), (500, 0), dxfattribs={"layer": "A-WALL"})
        doc.modelspace().add_line((500, 0), (500, 400), dxfattribs={"layer": "A-WALL"})
    else:
        p = tmp / f"in{uuid.uuid4().hex}.dxf"
        p.write_bytes(base)
        doc = ezdxf.readfile(str(p))
    if extra_line:
        doc.modelspace().add_line((0, 100), (300, 100), dxfattribs={"layer": "A-WALL"})
    out = tmp / f"out{uuid.uuid4().hex}.dxf"
    doc.saveas(str(out))
    return out.read_bytes()


@pytest.fixture
def proj(tmp_path):
    root = tmp_path / "פרויקט וילה"
    root.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    v1d = dxf(work)
    (root / "plan.dxf").write_bytes(v1d)
    (root / "notes.txt").write_text("a", encoding="utf-8")
    project.init(str(root), "Villa")
    first = project.commit(str(root), "first")
    (root / "plan.dxf").write_bytes(dxf(work, extra_line=True, base=v1d))
    (root / "notes.txt").write_text("b", encoding="utf-8")
    second = project.commit(str(root), "second")
    return root, first, second, work


# ------------------------------------------------------------------ metadata

def test_tools_are_registered_and_count_is_38():
    t = tools()
    assert set(TOOLS) <= set(t)
    assert len(t) == 38


@pytest.mark.parametrize("name", TOOLS)
def test_tools_are_read_only(name):
    a = tools()[name].annotations
    assert a is not None and a.read_only_hint is True
    assert a.destructive_hint in (False, None)


@pytest.mark.parametrize("name", TOOLS)
def test_tools_are_visible_to_model_and_app(name):
    ui = meta_of(tools()[name]).get("ui") or {}
    assert ui.get("visibility") == ["model", "app"]
    assert "resourceUri" not in ui


@pytest.mark.parametrize("name", TOOLS)
def test_tools_have_titles_and_plain_descriptions(name):
    t = tools()[name]
    title = getattr(t, "title", None) or (t.annotations.title if t.annotations else None)
    assert title
    desc = t.description or ""
    assert desc
    for word in ("commit", "branch", " tag", "stash", "GUID", "handle"):
        assert word not in desc


def test_compare_parameters_and_defaults():
    s = schema_of(tools()["project_compare"])
    props = s["properties"]
    assert set(props) == {"path", "old", "new", "file"}
    assert s.get("required") == ["path"]
    assert props["old"].get("default") == "HEAD"
    assert props["new"].get("default") == ""
    assert props["file"].get("default") == ""


def test_picture_parameters_and_defaults():
    s = schema_of(tools()["project_compare_picture"])
    props = s["properties"]
    assert set(props) == {"path", "old", "new", "file", "zoom"}
    assert s.get("required") == ["path"]
    assert props["old"].get("default") == "HEAD" and props["new"].get("default") == ""
    assert props["zoom"].get("default") == "auto"
    zoom = json.dumps(props["zoom"])
    for v in ("auto", "all", "changes"):
        assert f'"{v}"' in zoom


# ------------------------------------------------------------------ project_compare

def test_project_compare_defaults_are_head_and_disk(monkeypatch, tmp_path):
    seen = []

    def fake(path, old="HEAD", new="", file="", limit=50):
        seen.append((path, old, new, file))
        return {"old": "abc", "new": "disk", "drawings": [], "other_files": {"added": [], "changed": [],
                                                                            "deleted": []},
                "more_drawings": 0, "summary": []}

    monkeypatch.setattr(drawing_compare, "compare", fake)
    err, blocks, _ = _call("project_compare", {"path": str(tmp_path)})
    assert not err, blocks
    assert seen == [(str(tmp_path), "HEAD", "", "")]
    err, blocks, _ = _call("project_compare", {"path": str(tmp_path), "old": "HEAD~2", "new": "HEAD",
                                               "file": "a.dxf"})
    assert seen[-1] == (str(tmp_path), "HEAD~2", "HEAD", "a.dxf")


def test_project_compare_real(proj):
    root, first, second, _ = proj
    err, blocks, structured = _call("project_compare", {"path": str(root), "old": first["short"],
                                                        "new": second["short"]})
    assert not err, blocks
    data = _data(blocks, structured)
    assert data["old"] == first["short"] and data["new"] == second["short"]
    assert [e["file"] for e in data["drawings"]] == ["plan.dxf"]
    e = data["drawings"][0]
    assert e["kind"] == "dxf" and e["compared"] == "objects" and e["counts"]["added"] == 1
    assert data["other_files"]["changed"] == ["notes.txt"]
    assert json.loads(json.dumps(data)) == data
    assert any(line.startswith("plan.dxf: 1 added") for line in data["summary"])


def test_project_compare_against_disk(proj):
    root, first, second, work = proj
    (root / "plan.dxf").write_bytes(dxf(work, extra_line=True, base=(root / "plan.dxf").read_bytes()))
    err, blocks, structured = _call("project_compare", {"path": str(root)})
    assert not err, blocks
    data = _data(blocks, structured)
    assert data["old"] == second["short"] and data["new"] == "disk"
    assert data["drawings"][0]["counts"]["added"] == 1


def test_project_compare_unknown_version_is_readable(proj):
    root, *_ = proj
    err, blocks, _ = _call("project_compare", {"path": str(root), "old": "nosuchversion"})
    assert err
    text = _text(blocks)
    assert "nosuchversion" in text and "Traceback" not in text


def test_project_compare_file_in_neither_version_is_readable(proj):
    root, first, second, _ = proj
    err, blocks, _ = _call("project_compare", {"path": str(root), "old": first["short"],
                                               "new": second["short"], "file": "nothere.dxf"})
    assert err
    text = _text(blocks)
    assert text.strip() and "Traceback" not in text and "CompareError" not in text


def test_project_compare_not_a_project_is_readable(tmp_path):
    err, blocks, _ = _call("project_compare", {"path": str(tmp_path)})
    assert err
    assert "Traceback" not in _text(blocks)


# ------------------------------------------------------------------ project_compare_picture

def test_project_compare_picture_defaults(monkeypatch, tmp_path):
    seen = []
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (4, 4), (255, 255, 255)).save(b, "PNG")
    png = b.getvalue()

    def fake(path, old="HEAD", new="", file="", size=1200, zoom="auto"):
        seen.append((path, old, new, file, zoom))
        return png

    monkeypatch.setattr(compare_picture, "picture", fake)
    err, blocks, _ = _call("project_compare_picture", {"path": str(tmp_path)})
    assert not err, blocks
    assert seen == [(str(tmp_path), "HEAD", "", "", "auto")]
    err, blocks, _ = _call("project_compare_picture", {"path": str(tmp_path), "old": "a", "new": "b",
                                                       "file": "x.dxf", "zoom": "changes"})
    assert not err and seen[-1] == (str(tmp_path), "a", "b", "x.dxf", "changes")
    img = next(b for b in blocks if b.get("type") == "image")
    assert base64.b64decode(img["data"]) == png


def test_project_compare_picture_real(proj):
    root, first, second, _ = proj
    err, blocks, _ = _call("project_compare_picture", {"path": str(root), "old": first["short"],
                                                       "new": second["short"], "zoom": "all"})
    assert not err, blocks
    images = [b for b in blocks if b.get("type") == "image"]
    assert len(images) == 1
    img = images[0]
    assert (img.get("mimeType") or img.get("mime_type")) == "image/png"
    data = base64.b64decode(img["data"])
    assert data[:8] == PNG_SIG


def test_project_compare_picture_bad_zoom_is_rejected(proj):
    root, *_ = proj
    err, blocks, _ = _call("project_compare_picture", {"path": str(root), "zoom": "sideways"})
    assert err and "Traceback" not in _text(blocks)


def test_project_compare_picture_dwg_without_pictures_is_readable(proj):
    root, *_ = proj
    (root / "plan.dwg").write_bytes(b"AC1032 one")
    project.commit(str(root), "dwg")
    (root / "plan.dwg").write_bytes(b"AC1032 two")
    v = project.commit(str(root), "dwg 2")
    err, blocks, _ = _call("project_compare_picture", {"path": str(root), "old": "HEAD~1",
                                                       "new": v["short"], "file": "plan.dwg"})
    assert err
    text = _text(blocks)
    assert compare_picture.NO_PICTURE in text and "Traceback" not in text


def test_project_compare_picture_unknown_version_is_readable(proj):
    root, *_ = proj
    err, blocks, _ = _call("project_compare_picture", {"path": str(root), "old": "nosuchversion",
                                                       "file": "plan.dxf"})
    assert err
    text = _text(blocks)
    assert "nosuchversion" in text and "Traceback" not in text


# ------------------------------------------------------------------ over stdio (real protocol)

def test_compare_tools_over_stdio(proj):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    root, first, second, _ = proj

    async def go():
        params = StdioServerParameters(command=sys.executable, args=["-m", "arch_apps_mcp.server"],
                                       env={"PYTHONPATH": str(ROOT / "server" / "src"), "PATH": "/usr/bin:/bin",
                                            "ARCH_APPS_NO_AUTO_INSTALL": "1", "ARCH_APPS_GLOW": "false"})
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                listed = (await s.list_tools()).tools
                cmp_ = await s.call_tool("project_compare", {"path": str(root), "old": first["short"],
                                                             "new": second["short"]})
                pic = await s.call_tool("project_compare_picture", {"path": str(root), "old": first["short"],
                                                                     "new": second["short"]})
                bad = await s.call_tool("project_compare", {"path": str(root), "old": "nosuchversion"})
                return listed, cmp_, pic, bad

    listed, cmp_, pic, bad = asyncio.run(go())
    names = {t.name for t in listed}
    assert len(names) == 38 and set(TOOLS) <= names
    for t in listed:
        if t.name in TOOLS:
            assert t.annotations.read_only_hint is True
    err = lambda r: getattr(r, "is_error", getattr(r, "isError", None))  # noqa: E731
    assert not err(cmp_), cmp_
    sc = getattr(cmp_, "structuredContent", None) or getattr(cmp_, "structured_content", None)
    data = sc if sc else json.loads(cmp_.content[0].text)
    if "drawings" not in data and "result" in data:
        data = data["result"]
    assert data["drawings"][0]["file"] == "plan.dxf"
    assert not err(pic), pic
    imgs = [c for c in pic.content if c.type == "image"]
    assert len(imgs) == 1
    assert (getattr(imgs[0], "mime_type", None) or getattr(imgs[0], "mimeType", None)) == "image/png"
    assert base64.b64decode(imgs[0].data)[:8] == PNG_SIG
    assert err(bad) and "nosuchversion" in bad.content[0].text and "Traceback" not in bad.content[0].text
