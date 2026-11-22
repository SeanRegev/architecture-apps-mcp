"""The timeline screen (apps/timeline.html) in a real browser, inside a fake MCP Apps host.

The fake host page is written here from the MCP Apps spec (2026-01-26): it puts the screen in a
sandboxed iframe, answers ui/initialize, waits for ui/notifications/initialized, then sends
ui/notifications/tool-input and ui/notifications/tool-result with a sample timeline shaped like
the timeline.timeline() contract, answers tools/call, and records every message.

Behaviour rules checked:
- the handshake (ui/initialize first, then ui/notifications/initialized);
- one card per version of the tool result;
- pictures only through tools/call project_picture (and only for versions that have pictures);
- "compare with now" only through tools/call project_history with show="changes", plus
  project_compare(old=<version>, new="") for what changed inside the drawings: counts per kind
  (only non-zero), the top 5 layers, layer table changes, the note of file-level drawings, the
  other files; when project_compare fails (isError, or a server without it) the file list stays;
- pictures of what changed only through tools/call project_compare_picture, and only for drawings
  project_compare marked picture: true, with a colour legend;
- "What changed in the drawings" (Files in this version) sends project_compare(old=<parent>,
  new=<version>), only for versions with a parent and a changed drawing;
- only read-only tools are ever called;
- "go back" only as a ui/message to the chat (role user), never a write tool;
- Hebrew messages render right-to-left;
- nothing is fetched from the network.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import struct
import sys
import time
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

CHROME = "/usr/bin/google-chrome"
# TIMELINE_HTML=<file> runs the same checks against another copy of the screen (e.g. a draft)
HTML_FILE = Path(os.environ.get("TIMELINE_HTML") or
                 ROOT / "server" / "src" / "arch_apps_mcp" / "apps" / "timeline.html")
HOST_URL = "http://host.test/host.html"

sync_api = pytest.importorskip("playwright.sync_api")
if not Path(CHROME).exists():  # pragma: no cover
    pytest.skip(f"{CHROME} is not installed", allow_module_level=True)


# ------------------------------------------------------------------ sample data (the contract)

def _id(c: str) -> str:
    return (c * 40)[:40]


AUTO_MESSAGE = "Before Claude's changes"
PROJECT_ROOT = "/projects/villa-carmel"
HEBREW_MESSAGE = "הקיר הוזז צפונה"


def _v(c, message, lane, parents, *, heads=(), approvals=(), automatic=False, thinned=False,
       author="Dana", date="2026-11-19T10:00:00+02:00", changed=(), added=(), deleted=(), pictures=()):
    return {"id": _id(c), "short": _id(c)[:7], "message": message, "date": date, "author": author,
            "lane": lane, "parents": [_id(p)[:7] for p in parents], "heads": list(heads),
            "approvals": list(approvals), "automatic": automatic, "thinned": thinned,
            "added": list(added), "changed": list(changed), "deleted": list(deleted),
            "pictures": list(pictures)}


PIC = {"file": "plan.3dm", "app": "rhino", "width": 800, "height": 600}
VERSIONS = [
    _v("d4", "Stairs moved to the north wall", 0, ["e5"], heads=["main"], changed=["plan.3dm"],
       date="2026-11-19T16:00:00+02:00", pictures=[PIC]),
    _v("c3", HEBREW_MESSAGE, 1, ["b2"], heads=["חלופה ב"], changed=["plan.3dm"],
       date="2026-11-19T15:00:00+02:00", author="דנה"),
    _v("e5", AUTO_MESSAGE, 0, ["b2"], automatic=True, author="Claude (automatic)",
       date="2026-11-19T14:00:00+02:00", changed=["plan.3dm"]),
    _v("b2", "Client meeting layout", 0, ["a1"], approvals=["client approval"],
       date="2026-11-18T12:00:00+02:00", added=["sheet.ai"], changed=["plan.3dm"],
       pictures=[PIC, {"file": "sheet.ai", "app": "illustrator", "width": 640, "height": 480}]),
    _v("a1", "First sketch of the villa", 0, [], thinned=True,
       date="2026-11-01T09:30:00+02:00", added=["plan.3dm"]),
]
SAMPLE = {
    "project": "Villa Carmel", "root": PROJECT_ROOT, "option": "main",
    "uncommitted": {"added": [], "changed": ["plan.3dm"], "deleted": []},
    "options": [{"name": "main", "head": _id("d4")[:7], "current": True, "lane": 0},
                {"name": "חלופה ב", "head": _id("c3")[:7], "current": False, "lane": 1}],
    "approvals": [{"name": "client approval", "version": _id("b2")[:7], "message": "signed off at the meeting"}],
    "versions": VERSIONS,
    "more": False,
    "storage": {"history_bytes": 12_345_678, "versions": 5},
}
COMPARE_MARKER = "compare-marker-new-wing.3dm"
NOTE_DWG = ("DWG drawings can't be read without AutoCAD, so only the file is compared. "
            "The pictures saved with the versions show the difference.")
HEBREW_LAYER = "קירות חוץ"
SIXTH_LAYER = "Z-SIXTH-LAYER"


def _layer(layer, added=0, removed=0, changed=0, moved=0):
    return {"layer": layer, "added": added, "removed": removed, "changed": changed, "moved": moved}


def _entry(file, status, counts, by_layer, layers=None, moved=()):
    c = {"added": 0, "removed": 0, "changed": 0, "moved": 0, "unchanged": 40, **counts}
    return {"file": file, "kind": "rhino", "status": status, "compared": "objects", "note": None,
            "picture": True, "units": "cm", "objects_before": 40, "objects_after": 45, "counts": c,
            "by_layer": by_layer, "by_type": [], "more": False, "summary": [],
            "layers": layers or {"added": [], "removed": [], "renamed": [], "changed": []},
            "objects": {"added": [], "removed": [], "changed": [], "moved": list(moved)}}


# a project_compare result shaped like drawing_compare.compare() (old/new are filled in by the host)
COMPARE_RESULT = {
    "drawings": [
        _entry(COMPARE_MARKER, "added", {"added": 3}, [_layer("A-WALL", added=3)]),
        _entry("plan.3dm", "changed", {"added": 2, "changed": 1, "moved": 4},
               [_layer("A-WALL-EXT", added=2, moved=2), _layer(HEBREW_LAYER, changed=1, moved=1),
                _layer("A-DOOR", moved=1), _layer("L4"), _layer("L5"), _layer(SIXTH_LAYER)],
               {"added": [], "removed": ["OLD-NOTES"], "renamed": [{"from": "WALLS", "to": "A-WALL-EXT"}],
                "changed": []},
               moved=[{"id": "m1", "type": "line", "layer": "A-DOOR", "name": "", "what": [],
                       "by": [120, 0, 0], "distance": 120.0}]),
        {"file": "site.dwg", "kind": "dwg", "status": "changed", "compared": "file", "note": NOTE_DWG,
         "picture": False},
    ],
    "other_files": {"added": [], "changed": ["sheet.ai"], "deleted": []},
    "more_drawings": 0,
    "summary": ["plan.3dm: 2 added, 4 moved, 1 changed (45 objects now)."],
}


def _png(w=4, h=3) -> bytes:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    raw = b"".join(b"\x00" + b"\x20\x80\xc0" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def _read_only_tools() -> set[str]:
    from arch_apps_mcp import server
    tools = asyncio.run(server.mcp.list_tools())
    return {t.name for t in tools if t.annotations is not None and t.annotations.read_only_hint}


READ_ONLY_TOOLS = _read_only_tools()  # now: Playwright's sync API runs its own event loop later


# ------------------------------------------------------------------ the fake host

HOST_JS = r"""
const SCREEN = JSON.parse(document.getElementById('screen-html').textContent);
const SAMPLE = JSON.parse(document.getElementById('sample').textContent);
const PNG = document.getElementById('png').textContent.trim();
const COMPARE_MARKER = document.getElementById('marker').textContent.trim();
const COMPARE = JSON.parse(document.getElementById('compare').textContent);
window.__cmpMode = 'ok';  // 'ok' | 'error' (isError result) | 'missing' (JSON-RPC error: no such tool)
window.__log = [];       // every message from the screen: {seq, dir:"in", msg}
window.__sent = [];      // every message to the screen
window.__initialized = false;
let seq = 0;
const frame = document.createElement('iframe');
frame.setAttribute('sandbox', 'allow-scripts allow-same-origin allow-forms');
frame.style.width = '900px'; frame.style.height = '1400px'; frame.style.border = '0';
const toolResult = {content: [{type: 'text', text: JSON.stringify(SAMPLE)}], structuredContent: SAMPLE};
function send(msg) { window.__sent.push({seq: ++seq, msg}); frame.contentWindow.postMessage(msg, '*'); }
window.__send = send;
function reply(id, result) { send({jsonrpc: '2.0', id, result}); }
function fail(id, code, message) { send({jsonrpc: '2.0', id, error: {code, message}}); }
function toolText(obj) { return {content: [{type: 'text', text: JSON.stringify(obj)}], structuredContent: obj}; }
function handleTool(id, params) {
  const name = params && params.name, args = (params && params.arguments) || {};
  if (name === 'project_picture') {
    return reply(id, {content: [{type: 'image', data: PNG, mimeType: 'image/png'}]});
  }
  if (name === 'project_history') {
    const old = args.old || 'HEAD';
    return reply(id, toolText({changes: {old: String(old).slice(0, 7), new: 'disk',
      added: [COMPARE_MARKER], changed: ['plan.3dm'], deleted: []}}));
  }
  if (name === 'project_compare' || name === 'project_compare_picture') {
    if (window.__cmpMode === 'missing') return fail(id, -32602, 'Unknown tool: ' + name);
    if (window.__cmpMode === 'error') return reply(id, {isError: true, content: [{type: 'text', text: 'It broke.'}]});
    if (name === 'project_compare_picture') return reply(id, {content: [{type: 'image', data: PNG, mimeType: 'image/png'}]});
    return reply(id, toolText({...COMPARE, old: String(args.old).slice(0, 7), new: args.new ? String(args.new).slice(0, 7) : 'disk'}));
  }
  if (name === 'project_timeline') return reply(id, toolResult);
  return reply(id, {isError: true, content: [{type: 'text', text: 'fake host: tool ' + name + ' not allowed'}]});
}
window.addEventListener('message', (ev) => {
  if (ev.source !== frame.contentWindow) return;
  let m = ev.data;
  if (typeof m === 'string') { try { m = JSON.parse(m); } catch (e) {} }
  window.__log.push({seq: ++seq, msg: m});
  if (!m || typeof m !== 'object' || !m.method) return;
  const isRequest = m.id !== undefined && m.id !== null;
  if (!isRequest) {
    if (m.method === 'ui/notifications/initialized' && !window.__initialized) {
      window.__initialized = true;
      send({jsonrpc: '2.0', method: 'ui/notifications/tool-input',
            params: {arguments: {path: SAMPLE.root, limit: 60}}});
      send({jsonrpc: '2.0', method: 'ui/notifications/tool-result', params: toolResult});
    }
    return;
  }
  switch (m.method) {
    case 'ui/initialize':
      return reply(m.id, {
        protocolVersion: '2026-01-26',
        hostInfo: {name: 'fake-test-host', version: '1.0.0'},
        hostCapabilities: {serverTools: {}, openLinks: {}, logging: {}},
        hostContext: {theme: 'light', displayMode: 'inline', availableDisplayModes: ['inline'],
                      locale: 'en-US', timeZone: 'Asia/Jerusalem', platform: 'desktop',
                      containerDimensions: {maxHeight: 1400, width: 900},
                      toolInfo: {tool: {name: 'project_timeline', inputSchema: {type: 'object'}}}}});
    case 'tools/call': return handleTool(m.id, m.params);
    case 'ui/message': return reply(m.id, {});
    case 'ui/open-link': return reply(m.id, {});
    case 'ui/update-model-context': return reply(m.id, {});
    case 'ui/request-display-mode': return reply(m.id, {mode: 'inline'});
    case 'ping': return reply(m.id, {});
    default: return fail(m.id, -32601, 'fake host: method not found: ' + m.method);
  }
});
frame.srcdoc = SCREEN;
document.body.appendChild(frame);
"""


def _host_html() -> str:
    def blob(x: str) -> str:
        return x.replace("</", "<\\/")
    screen = HTML_FILE.read_text(encoding="utf-8")
    return ("<!doctype html><html><head><meta charset='utf-8'><title>fake host</title></head><body>"
            f"<script type='application/json' id='screen-html'>{blob(json.dumps(screen))}</script>"
            f"<script type='application/json' id='sample'>{blob(json.dumps(SAMPLE))}</script>"
            f"<script type='text/plain' id='png'>{base64.b64encode(_png()).decode()}</script>"
            f"<script type='text/plain' id='marker'>{COMPARE_MARKER}</script>"
            f"<script type='application/json' id='compare'>{blob(json.dumps(COMPARE_RESULT))}</script>"
            f"<script>{HOST_JS}</script></body></html>")


# ------------------------------------------------------------------ browser fixtures

@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        b = p.chromium.launch(executable_path=CHROME, headless=True)
        yield b
        b.close()


class Host:
    def __init__(self, page, network, errors):
        self.page, self.network, self.errors = page, network, errors

    @property
    def screen(self):
        frames = [f for f in self.page.frames if f != self.page.main_frame]
        assert frames, "the screen iframe did not load"
        return frames[0]

    def log(self) -> list[dict]:
        return self.page.evaluate("window.__log")

    def sent(self) -> list[dict]:
        return self.page.evaluate("window.__sent")

    def requests(self, method: str | None = None) -> list[dict]:
        out = [e["msg"] for e in self.log() if isinstance(e["msg"], dict) and e["msg"].get("method")
               and e["msg"].get("id") is not None]
        return [m for m in out if method is None or m["method"] == method]

    def tool_calls(self, name: str | None = None) -> list[dict]:
        calls = [m.get("params") or {} for m in self.requests("tools/call")]
        return [c for c in calls if name is None or c.get("name") == name]

    def wait_for(self, predicate, timeout=5.0, what="condition"):
        end = time.time() + timeout
        while time.time() < end:
            v = predicate()
            if v:
                return v
            self.page.wait_for_timeout(100)
        raise AssertionError(f"timed out waiting for {what}; screen sent: "
                             f"{json.dumps([e['msg'] for e in self.log()], ensure_ascii=False)[:3000]}")

    def text(self) -> str:
        return self.screen.locator("body").inner_text()


@pytest.fixture
def host(browser):
    context = browser.new_context(viewport={"width": 1000, "height": 1500})
    network: list[str] = []
    errors: list[str] = []

    def route(r):
        url = r.request.url
        if url == HOST_URL:
            r.fulfill(status=200, content_type="text/html; charset=utf-8", body=_host_html())
        else:
            network.append(url)
            r.abort()

    context.route("**/*", route)
    page = context.new_page()
    page.on("request", lambda req: None if req.url == HOST_URL or req.url.split(":", 1)[0] in
            ("about", "data", "blob") else network.append(req.url))
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("dialog", lambda d: d.accept())
    page.goto(HOST_URL)
    h = Host(page, network, errors)
    h.wait_for(lambda: page.evaluate("window.__initialized"), 8.0, "ui/notifications/initialized")
    # let the screen render the tool result
    h.wait_for(lambda: all(v["message"] in h.text() for v in VERSIONS if not v["automatic"]), 8.0,
               "the version messages to appear")
    yield h
    context.close()


# ------------------------------------------------------------------ helpers on the screen

CARDS_JS = r"""
(markers) => {
  const visible = el => !!(el.getClientRects().length) && getComputedStyle(el).visibility !== 'hidden';
  const leaves = m => {
    const out = [];
    for (const el of document.body.querySelectorAll('*')) {
      if (['SCRIPT', 'STYLE', 'TEMPLATE'].includes(el.tagName)) continue;
      if (!el.textContent.includes(m) || !visible(el)) continue;
      if ([...el.children].some(c => c.textContent.includes(m))) continue;
      out.push(el);
    }
    return out;
  };
  const result = [];
  markers.forEach((m, i) => {
    const others = markers.filter(o => o !== m);
    const leaf = leaves(m)[0];
    if (!leaf) { result.push(null); return; }
    let card = leaf;
    while (card.parentElement && card.parentElement !== document.body &&
           !others.some(o => card.parentElement.textContent.includes(o))) card = card.parentElement;
    card.setAttribute('data-test-card', String(i));
    leaf.setAttribute('data-test-leaf', String(i));
    result.push({tag: card.tagName, leafDir: getComputedStyle(leaf).direction});
  });
  const cards = [...document.querySelectorAll('[data-test-card]')];
  return {found: result, distinct: cards.length};
}
"""


def _markers() -> list[str]:
    """Something unique on each card: its message."""
    return [v["message"] for v in VERSIONS]


def mark_cards(h: Host) -> dict:
    return h.screen.evaluate(CARDS_JS, _markers())


def card(h: Host, msg: str):
    mark_cards(h)
    i = _markers().index(msg)
    return h.screen.locator(f'[data-test-card="{i}"]').first, h.screen.locator(f'[data-test-leaf="{i}"]').first


COMPARE = re.compile(r"compare|with now|differences|what changed|השוו|השוואה|הבדלים", re.I)
GO_BACK = re.compile(r"go back|back to|restore|return to|bring back|revert|חזר|חזור|שחזר|שחזור", re.I)
CONFIRM = re.compile(r"^\s*(yes|confirm|ok|go back|continue|כן|אישור|אשר)\b", re.I)


def find_action(h: Host, container, pattern, data_names: tuple[str, ...]):
    for root in (container, h.screen):
        for sel in [f'[data-action*="{n}" i]' for n in data_names]:
            loc = root.locator(sel)
            for k in range(loc.count()):
                if loc.nth(k).is_visible():
                    return loc.nth(k)
        for role in ("button", "link", "menuitem"):
            loc = root.get_by_role(role, name=pattern)
            for k in range(loc.count()):
                if loc.nth(k).is_visible():
                    return loc.nth(k)
        loc = root.locator("button, [role=button], a").filter(has_text=pattern)
        for k in range(loc.count()):
            if loc.nth(k).is_visible():
                return loc.nth(k)
    return None


def open_card(h: Host, msg: str):
    c, leaf = card(h, msg)
    leaf.scroll_into_view_if_needed()
    leaf.click()
    h.page.wait_for_timeout(300)
    c, _ = card(h, msg)  # the screen may re-render on selection
    return c


def _matches_version(ref, v) -> bool:
    ref = str(ref or "")
    return bool(ref) and len(ref) >= 4 and (v["id"].startswith(ref) or ref == v["short"])


# ------------------------------------------------------------------ tests

def test_handshake_follows_the_spec(host):
    log = [e["msg"] for e in host.log()]
    methods = [m.get("method") for m in log if isinstance(m, dict)]
    assert methods and methods[0] == "ui/initialize", f"first message must be ui/initialize: {methods}"
    init = log[0]
    assert init.get("jsonrpc") == "2.0" and init.get("id") is not None
    params = init.get("params") or {}
    assert isinstance(params.get("protocolVersion"), str) and params["protocolVersion"]
    assert "appCapabilities" in params or "capabilities" in params
    # initialized comes after the host answered ui/initialize
    entries = host.log()
    sent = host.sent()
    answered = next(s["seq"] for s in sent if s["msg"].get("id") == init["id"] and "result" in s["msg"])
    inited = [e["seq"] for e in entries if isinstance(e["msg"], dict)
              and e["msg"].get("method") == "ui/notifications/initialized"]
    assert inited, "the screen never sent ui/notifications/initialized"
    assert inited[0] > answered
    assert "id" not in next(e["msg"] for e in entries if e["seq"] == inited[0]), "initialized is a notification"
    # nothing else was requested before initialization finished
    before = [e["msg"].get("method") for e in entries if e["seq"] < inited[0] and isinstance(e["msg"], dict)
              and e["msg"].get("id") is not None and e["msg"].get("method") != "ui/initialize"]
    assert before == []


def test_all_messages_are_json_rpc(host):
    for e in host.log():
        m = e["msg"]
        assert isinstance(m, dict) and m.get("jsonrpc") == "2.0", m


def test_one_card_per_version(host):
    host.wait_for(lambda: all(m in host.text() for m in _markers()), 5.0, "all version messages")
    res = mark_cards(host)
    assert all(res["found"]), f"version messages not visible: {res}"
    assert res["distinct"] == len(VERSIONS), f"expected {len(VERSIONS)} separate cards, got {res}"


def test_screen_shows_options_and_approvals(host):
    text = host.text()
    assert "חלופה ב" in text and "main" in text
    assert "client approval" in text


def test_hebrew_renders_right_to_left(host):
    res = mark_cards(host)
    i = _markers().index(HEBREW_MESSAGE)
    assert res["found"][i] is not None
    assert res["found"][i]["leafDir"] == "rtl", "the Hebrew message must render RTL"
    en = _markers().index("Stairs moved to the north wall")
    assert res["found"][en]["leafDir"] == "ltr", "an English message in an English host stays LTR"
    # the option name is Hebrew too
    opt = host.screen.get_by_text("חלופה ב").first
    assert opt.evaluate("el => getComputedStyle(el).direction") == "rtl"


def test_pictures_only_through_project_picture(host):
    if not host.tool_calls("project_picture"):
        open_card(host, "Stairs moved to the north wall")
    calls = host.wait_for(lambda: host.tool_calls("project_picture"), 5.0, "a project_picture call")
    for c in calls:
        args = c.get("arguments") or {}
        v = next((v for v in VERSIONS if _matches_version(args.get("version"), v)), None)
        assert v is not None, f"project_picture for an unknown version: {args}"
        assert v["pictures"], f"asked for a picture of a version without pictures: {args}"
        assert args.get("path") in (PROJECT_ROOT,), args
        if args.get("file"):
            assert args["file"] in {p["file"] for p in v["pictures"]}
    # the picture is shown from the tool result (data: or blob: URL), never from a network URL
    host.wait_for(lambda: host.screen.evaluate(
        "() => [...document.images].some(i => /^(data:image\\/png|blob:)/.test(i.currentSrc || i.src) && i.complete)"
        " || [...document.querySelectorAll('*')].some(e => /url\\(\"?(data:image|blob:)/.test(getComputedStyle(e).backgroundImage))"),
        5.0, "the picture to appear")
    srcs = host.screen.evaluate("() => [...document.images].map(i => i.src)")
    assert all(re.match(r"^(data:|blob:)", s) for s in srcs if s), srcs


def test_compare_with_now_calls_project_history_changes(host):
    target = next(v for v in VERSIONS if v["message"] == HEBREW_MESSAGE)
    c = open_card(host, HEBREW_MESSAGE)
    btn = find_action(host, c, COMPARE, ("compare", "diff"))
    assert btn is not None, "no 'compare with now' control found for the version"
    btn.click()
    calls = host.wait_for(lambda: host.tool_calls("project_history"), 5.0, "a project_history call")
    args = calls[-1].get("arguments") or {}
    assert args.get("show") == "changes", args
    assert _matches_version(args.get("old"), target), args
    assert not args.get("new"), f"'now' means the files on disk (new empty): {args}"
    assert args.get("path") == PROJECT_ROOT
    host.wait_for(lambda: COMPARE_MARKER in host.text(), 5.0, "the compare result to be shown")


def test_go_back_only_asks_in_the_chat(host):
    target = next(v for v in VERSIONS if v["message"] == "Client meeting layout")
    c = open_card(host, target["message"])
    btn = find_action(host, c, GO_BACK, ("go-back", "goback", "restore", "back"))
    assert btn is not None, "no 'go back' control found for the version"
    btn.click()
    host.page.wait_for_timeout(500)
    if not host.requests("ui/message"):  # the screen may ask "are you sure?" first
        ok = find_action(host, host.screen.locator("body"), CONFIRM, ("confirm", "yes"))
        if ok is not None:
            ok.click()
    msgs = host.wait_for(lambda: host.requests("ui/message"), 5.0, "a ui/message")
    params = msgs[-1].get("params") or {}
    assert params.get("role") == "user"
    content = params.get("content")
    blocks = content if isinstance(content, list) else [content]
    texts = [b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"]
    assert texts and any(texts), f"ui/message needs text content: {params}"
    text = " ".join(texts)
    assert target["short"] in text or target["id"] in text, f"the message must name the version: {text!r}"
    # going back is never done by the screen itself
    names = [c.get("name") for c in host.tool_calls()]
    assert "project_versions" not in names and "project_save" not in names


def test_never_calls_a_write_tool(host):
    """Exercise everything, then check every tools/call the screen made."""
    for msg in _markers():
        try:
            c = open_card(host, msg)
        except Exception:
            continue
        b = find_action(host, c, COMPARE, ("compare", "diff"))
        if b is not None:
            b.click()
            host.page.wait_for_timeout(200)
    c = open_card(host, "First sketch of the villa")
    b = find_action(host, c, GO_BACK, ("go-back", "goback", "restore", "back"))
    if b is not None:
        b.click()
        host.page.wait_for_timeout(300)
        ok = find_action(host, host.screen.locator("body"), CONFIRM, ("confirm", "yes"))
        if ok is not None and not host.requests("ui/message"):
            ok.click()
    host.page.wait_for_timeout(500)
    allowed = READ_ONLY_TOOLS
    assert {"project_picture", "project_history", "project_timeline", "project_compare",
            "project_compare_picture"} <= allowed
    for call in host.tool_calls():
        assert call.get("name") in allowed, f"the screen called a non-read-only tool: {call}"
        assert call.get("name") not in ("project_versions", "project_save")
        if call.get("name") == "project_history":
            assert (call.get("arguments") or {}).get("show") == "changes", call


def test_nothing_is_fetched_from_the_network(host):
    open_card(host, "Stairs moved to the north wall")
    host.page.wait_for_timeout(800)
    bad = [u for u in host.network if not re.match(r"^(about|data|blob):", u)]
    assert bad == [], f"the screen tried to reach the network: {bad}"


def test_no_script_errors(host):
    open_card(host, HEBREW_MESSAGE)
    host.page.wait_for_timeout(300)
    assert host.errors == []


# ------------------------------------------------------------------ drawing compare

DRAWINGS = re.compile(r"what changed in the drawings|מה השתנה בשרטוטים", re.I)
PICTURE_FILES = {e["file"] for e in COMPARE_RESULT["drawings"] if e["picture"]}


def _compare_now(h: Host, msg: str):
    c = open_card(h, msg)
    btn = find_action(h, c, COMPARE, ("compare", "diff"))
    assert btn is not None
    btn.click()
    return h.wait_for(lambda: h.tool_calls("project_compare"), 5.0, "a project_compare call")


def _show_pictures(h: Host):
    """Scroll every drawing picture into view (they load lazily)."""
    for k in range(h.screen.locator(".dpic").count()):
        h.screen.locator(".dpic").nth(k).scroll_into_view_if_needed()
        h.page.wait_for_timeout(150)


def test_compare_with_now_shows_what_changed_inside_the_drawings(host):
    target = next(v for v in VERSIONS if v["message"] == "Stairs moved to the north wall")
    calls = _compare_now(host, target["message"])
    args = calls[-1].get("arguments") or {}
    assert _matches_version(args.get("old"), target), args
    assert not args.get("new") and args.get("path") == PROJECT_ROOT, args
    assert host.tool_calls("project_history"), "the file comparison is still asked"
    host.wait_for(lambda: host.screen.locator(".dw").count() == 3, 5.0, "three drawings")
    plan = host.screen.locator('.dw[data-file="plan.3dm"]')
    text = plan.inner_text()
    for word in ("2 added", "1 changed", "4 moved", "up to 120 cm", "A-WALL-EXT", HEBREW_LAYER, "A-DOOR", "L5"):
        assert word in text, (word, text)
    assert "removed" not in plan.locator(".bdg").inner_text(), "zero counts are left out"
    assert SIXTH_LAYER not in text and "1 more layer" in text, "only the top 5 layers are listed"
    lyr = plan.locator(".lyr").inner_text()
    assert "WALLS" in lyr and "OLD-NOTES" in lyr and "renamed" in lyr and "removed" in lyr, lyr
    assert NOTE_DWG in host.screen.locator('.dw[data-file="site.dwg"]').inner_text()
    assert "sheet.ai" in host.text() and "Other files" in host.text()
    assert COMPARE_MARKER in host.text()
    assert host.errors == []


def test_compare_pictures_only_for_drawings_with_picture(host):
    target = next(v for v in VERSIONS if v["message"] == "Stairs moved to the north wall")
    _compare_now(host, target["message"])
    host.wait_for(lambda: host.screen.locator(".dw").count() == 3, 5.0, "the drawings")
    assert host.screen.locator('.dw[data-file="site.dwg"] .dpic').count() == 0
    _show_pictures(host)
    calls = host.wait_for(lambda: len(host.tool_calls("project_compare_picture")) >= len(PICTURE_FILES) and
                          host.tool_calls("project_compare_picture"), 5.0, "the compare pictures")
    for c in calls:
        a = c.get("arguments") or {}
        assert a.get("file") in PICTURE_FILES, a
        assert _matches_version(a.get("old"), target) and not a.get("new") and a.get("path") == PROJECT_ROOT, a
    assert len({c["arguments"]["file"] for c in calls}) == len(calls), "each picture asked once"
    host.wait_for(lambda: host.screen.locator(".dpic img").count() == len(PICTURE_FILES), 5.0, "the pictures shown")
    srcs = host.screen.evaluate("() => [...document.querySelectorAll('.dpic img')].map(i => i.src)")
    assert all(s.startswith("data:image/png") for s in srcs), srcs
    legend = host.screen.locator('.dw[data-file="plan.3dm"] .leg')
    assert legend.locator("svg").count() == 3
    lt = legend.inner_text()
    assert "new" in lt and "removed or old place" in lt and "unchanged" in lt, lt
    assert not [u for u in host.network if not re.match(r"^(about|data|blob):", u)]


def test_what_changed_in_the_drawings_sends_parent_and_version(host):
    target = next(v for v in VERSIONS if v["message"] == "Client meeting layout")
    parent = next(v for v in VERSIONS if v["short"] == target["parents"][0])
    c = open_card(host, target["message"])
    btn = find_action(host, c, DRAWINGS, ("drawings",))
    assert btn is not None, "no 'What changed in the drawings' button"
    btn.click()
    calls = host.wait_for(lambda: host.tool_calls("project_compare"), 5.0, "a project_compare call")
    a = calls[-1]["arguments"]
    assert _matches_version(a.get("old"), parent) and _matches_version(a.get("new"), target), a
    assert host.tool_calls("project_history") == [], "only the drawings were compared"
    host.wait_for(lambda: host.screen.locator(".dw").count() == 3, 5.0, "the drawings")
    _show_pictures(host)
    pics = host.wait_for(lambda: host.tool_calls("project_compare_picture"), 5.0, "a compare picture")
    assert all(_matches_version(p["arguments"].get("new"), target) and
               _matches_version(p["arguments"].get("old"), parent) for p in pics), pics
    # cached: opening another version and coming back doesn't ask again
    open_card(host, "Stairs moved to the north wall")
    open_card(host, target["message"])
    host.page.wait_for_timeout(300)
    assert len(host.tool_calls("project_compare")) == 1
    assert host.screen.locator(".dw").count() == 3
    # no parent: no button
    c = open_card(host, "First sketch of the villa")
    assert host.screen.locator('[data-action="drawings"]').count() == 0


@pytest.mark.parametrize("mode", ["error", "missing"])
def test_compare_falls_back_to_the_file_list(host, mode):
    host.page.evaluate(f"window.__cmpMode = '{mode}'")
    _compare_now(host, "Stairs moved to the north wall")
    host.wait_for(lambda: COMPARE_MARKER in host.text(), 5.0, "the file list")
    host.page.wait_for_timeout(400)
    assert host.screen.locator(".dw").count() == 0
    assert host.screen.locator("#cmpres .fl li").count() == 2
    assert "It broke" not in host.text() and "couldn't" not in host.text()
    assert host.tool_calls("project_compare_picture") == []
    assert host.errors == []


def test_compare_in_hebrew_is_right_to_left(host):
    host.page.evaluate("window.__send({jsonrpc: '2.0', method: 'ui/notifications/host-context-changed',"
                       " params: {locale: 'he-IL'}})")
    host.wait_for(lambda: host.screen.evaluate("document.documentElement.dir") == "rtl", 3.0, "RTL")
    _compare_now(host, "Stairs moved to the north wall")
    host.wait_for(lambda: host.screen.locator(".dw").count() == 3, 5.0, "the drawings")
    plan = host.screen.locator('.dw[data-file="plan.3dm"]')
    t = plan.inner_text()
    assert "2 נוספו" in t and "4 הוזזו" in t and "ס\"מ" in t, t
    he = plan.locator(".ln", has_text=HEBREW_LAYER)
    en = plan.locator(".ln", has_text="A-DOOR")
    assert he.evaluate("e => getComputedStyle(e).direction") == "rtl"
    assert en.evaluate("e => getComputedStyle(e).direction") == "ltr", "layer names keep their own direction"
    assert "חדש" in plan.locator(".leg").inner_text()
    assert "AutoCAD" in host.screen.locator('.dw[data-file="site.dwg"]').inner_text()
    assert host.errors == []
