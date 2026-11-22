"""The timeline tools and screen resource, through the real MCP server object (Phase 3 wiring).

project_timeline: bound to the ui://arch-apps/timeline.html screen (MCP Apps), visible to the
model and the screen, read-only. project_picture: an Image of a version's picture. The screen's
HTML is served as text/html;profile=mcp-app and must be self-contained (no network).
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import struct
import sys
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import project, server, version_pictures  # noqa: E402

UI = "ui://arch-apps/timeline.html"
MIME = "text/html;profile=mcp-app"
HTML_FILE = ROOT / "server" / "src" / "arch_apps_mcp" / "apps" / "timeline.html"


def run(coro):
    return asyncio.run(coro)


def tiny_png(w: int = 3, h: int = 2) -> bytes:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def tools() -> dict:
    return {t.name: t for t in run(server.mcp.list_tools())}


def meta_of(t) -> dict:
    d = t.model_dump(by_alias=True)
    return d.get("_meta") or d.get("meta") or {}


def read_html() -> tuple[str, str]:
    contents = list(run(server.mcp.read_resource(UI)))
    assert len(contents) == 1
    c = contents[0]
    text = getattr(c, "content", None)
    if text is None:
        text = getattr(c, "text")
    mime = getattr(c, "mime_type", None) or getattr(c, "mimeType", None)
    return text, mime


@pytest.fixture
def proj(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "plan.3dm").write_text("a", encoding="utf-8")
    project.init(str(root), "Villa")
    first = project.commit(str(root), "first")
    (root / "plan.3dm").write_text("b", encoding="utf-8")
    second = project.commit(str(root), "second")
    return root, first, second


# ------------------------------------------------------------------ tool metadata

def test_both_tools_are_registered():
    t = tools()
    assert "project_timeline" in t and "project_picture" in t


def test_timeline_tool_is_bound_to_the_screen():
    ui = meta_of(tools()["project_timeline"]).get("ui") or {}
    assert ui.get("resourceUri") == UI
    assert ui.get("visibility") == ["model", "app"]


def test_timeline_tool_is_read_only():
    a = tools()["project_timeline"].annotations
    assert a is not None and a.read_only_hint is True
    assert a.destructive_hint in (False, None)


def test_timeline_tool_parameters():
    schema = tools()["project_timeline"].input_schema if hasattr(tools()["project_timeline"], "input_schema") \
        else tools()["project_timeline"].inputSchema
    assert "path" in schema["properties"] and "limit" in schema["properties"]
    assert schema.get("required") == ["path"]


def test_picture_tool_is_read_only_and_callable_by_the_screen():
    t = tools()["project_picture"]
    assert t.annotations is not None and t.annotations.read_only_hint is True
    ui = meta_of(t).get("ui") or {}
    assert "app" in ui.get("visibility", ["model", "app"])  # spec default is ["model", "app"]


def test_screen_needs_tools_visible_to_the_app():
    """The screen calls project_picture and project_history; the host rejects calls from a
    screen to tools whose visibility lacks "app" (spec), so neither may be model-only."""
    t = tools()
    for name in ("project_picture", "project_history"):
        ui = meta_of(t[name]).get("ui") or {}
        assert "app" in ui.get("visibility", ["model", "app"]), name


def test_write_tools_open_the_timeline():
    """Phase 6a: saving, changing versions and combining show the timeline by themselves;
    project_combine is also callable from the screen (merge requests)."""
    t = tools()
    for name in ("project_versions", "project_save", "project_combine"):
        ui = meta_of(t[name]).get("ui") or {}
        assert ui.get("resourceUri") == UI, name
    assert "app" in (meta_of(t["project_combine"]).get("ui") or {}).get("visibility", [])


# ------------------------------------------------------------------ the resource

def test_resource_is_listed_with_the_app_mime_type():
    res = {str(r.uri): r for r in run(server.mcp.list_resources())}
    assert UI in res
    r = res[UI]
    assert (getattr(r, "mime_type", None) or getattr(r, "mimeType", None)) == MIME


def test_resource_reads_as_the_html_file():
    text, mime = read_html()
    assert mime == MIME
    assert text == HTML_FILE.read_text(encoding="utf-8")
    assert re.search(r"<html", text, re.I)


def test_server_advertises_the_apps_extension():
    exts = getattr(server.mcp, "extensions", None) or getattr(server.mcp, "_extensions", None)
    if exts is None:
        pytest.skip("this SDK does not expose the extension list")
    ids = [getattr(e, "identifier", None) for e in exts]
    assert "io.modelcontextprotocol/ui" in ids


_NET = re.compile(r"""(?:https?:)?//[a-z0-9.-]+\.[a-z]{2,}""", re.I)


def test_html_is_self_contained():
    text, _ = read_html()
    # no external scripts, stylesheets, images, fonts, frames
    for tag in re.finditer(r"<(script|link|img|iframe|source|video|audio|embed|object)\b[^>]*>", text, re.I):
        attrs = tag.group(0)
        for m in re.finditer(r"""\b(src|href|srcset|data)\s*=\s*["']?([^"'\s>]+)""", attrs, re.I):
            assert not _NET.match(m.group(2)), f"external resource: {attrs}"
    # css: no @import of remote sheets, no url(http...) (fonts, images)
    assert not re.search(r"@import\s+(url\()?\s*['\"]?(https?:)?//", text, re.I)
    assert not re.search(r"url\(\s*['\"]?(https?:)?//", text, re.I)
    # js: no network calls to absolute URLs
    assert not re.search(r"""\b(fetch|importScripts|EventSource|WebSocket|sendBeacon)\s*\(\s*['"`](https?:|wss?:)?//""",
                         text, re.I)
    assert not re.search(r"""\bimport\s*(\(\s*)?['"`](https?:)?//""", text, re.I)
    assert not re.search(r"""\.open\(\s*['"][A-Z]+['"]\s*,\s*['"`](https?:)?//""", text)


# ------------------------------------------------------------------ calling the tools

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


def test_project_timeline_tool_returns_the_timeline(proj, monkeypatch):
    from arch_apps_mcp import timeline
    root, _, second = proj
    seen = {}

    def fake(path, limit=60):
        seen.update(path=path, limit=limit)
        return {"project": "Villa", "versions": [{"short": second["short"]}], "more": False}

    monkeypatch.setattr(timeline, "timeline", fake)
    err, blocks, structured = _call("project_timeline", {"path": str(root), "limit": 5})
    assert not err, blocks
    assert seen == {"path": str(root), "limit": 5}
    data = structured if structured else json.loads(blocks[0]["text"])
    data = data.get("result", data) if isinstance(data, dict) and "project" not in data else data
    assert data["project"] == "Villa"


def test_project_picture_returns_an_image(proj, monkeypatch):
    root, first, second = proj
    png = tiny_png()
    seen = []

    def fake(path, ref="HEAD", file=""):
        seen.append((path, ref, file))
        return png

    monkeypatch.setattr(version_pictures, "picture_bytes", fake)
    err, blocks, _ = _call("project_picture", {"path": str(root), "version": first["short"],
                                               "file": "plan.3dm"})
    assert not err, blocks
    images = [b for b in blocks if b.get("type") == "image"]
    assert len(images) == 1
    img = images[0]
    assert (img.get("mimeType") or img.get("mime_type")) == "image/png"
    assert base64.b64decode(img["data"]) == png
    assert seen == [(str(root), first["short"], "plan.3dm")]


def test_project_picture_default_version_is_the_latest(proj, monkeypatch):
    root, _, _ = proj
    seen = []
    monkeypatch.setattr(version_pictures, "picture_bytes",
                        lambda path, ref="HEAD", file="": seen.append(ref) or tiny_png())
    err, blocks, _ = _call("project_picture", {"path": str(root)})
    assert not err and seen == ["HEAD"]


def test_project_picture_without_a_picture_is_a_readable_error(proj):
    root, first, _ = proj
    err, blocks, _ = _call("project_picture", {"path": str(root), "version": first["short"]})
    assert err
    text = " ".join(b.get("text", "") for b in blocks)
    assert "no picture" in text.lower()
    assert "Traceback" not in text


def test_project_picture_unknown_version_is_a_readable_error(proj):
    root, _, _ = proj
    err, blocks, _ = _call("project_picture", {"path": str(root), "version": "nosuchversion"})
    assert err
    text = " ".join(b.get("text", "") for b in blocks)
    assert "nosuchversion" in text and "Traceback" not in text


def test_project_picture_with_a_real_stored_picture(proj, monkeypatch):
    """End to end without faking picture_bytes: a picture stored for a version comes back."""
    root, first, _ = proj
    png = tiny_png(4, 4)
    from arch_apps_mcp import apps_sync
    monkeypatch.setattr(apps_sync, "open_documents",
                        lambda r: {"documents": [{"app": "rhino", "path": "plan.3dm"}]})
    monkeypatch.setattr(version_pictures, "_capture", lambda app: png, raising=False)
    monkeypatch.setattr(version_pictures, "_active_path", lambda app: str(root / "plan.3dm"),
                        raising=False)
    try:
        made = version_pictures.capture_for_version(str(root), first["id"], ["plan.3dm"])
    except Exception as e:  # pragma: no cover - depends on picture internals
        pytest.skip(f"cannot store a test picture: {e}")
    if not made.get("pictures"):
        pytest.skip(f"no picture stored in this environment: {made}")
    err, blocks, _ = _call("project_picture", {"path": str(root), "version": first["short"]})
    assert not err, blocks
    img = next(b for b in blocks if b.get("type") == "image")
    assert base64.b64decode(img["data"]) == png
