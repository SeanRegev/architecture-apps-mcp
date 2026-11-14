"""AutoCAD for Mac: live mode.

AutoCAD for Mac can't be controlled by other programs. Instead, the user types CLAUDE
once per drawing. That starts a self-repeating AutoCAD script (archapps_live.scr) which,
several times a second, calls aa-tick (from archapps_live.lsp, added to acaddoc.lsp by
the installer): it runs any job Claude put in the folder, redraws and writes the result.
A script keeps AutoCAD responsive between steps. It ends when Claude calls end_live()
(stop.txt), after a short idle time without jobs (idle.txt, default 90 s), or with Esc.
"""
from __future__ import annotations

import os
import re
import subprocess
import time
import uuid
from pathlib import Path

from .util import BridgeError, home

HEARTBEAT_SECONDS = 4.0

LIVE_HINT = (
    "AutoCAD for Mac lets Claude in only while live mode is on. Don't try to turn it on yourself "
    "(no computer use or keyboard control). Ask the user to click in the "
    "AutoCAD window, type CLAUDE in the command line and press Enter (once per drawing). They "
    "then watch Claude's changes appear; it ends by itself shortly after Claude's work stops. If AutoCAD "
    "says CLAUDE is an unknown command, the drawing was opened before Claude set it up: ask them "
    "to close and reopen the drawing (and click Always Load if AutoCAD asks about acaddoc.lsp)."
)


def folder() -> Path:
    return home("autocad")


def idle_seconds() -> int:
    try:
        v = int(float(os.environ.get("ARCH_APPS_AUTOCAD_IDLE_SECONDS", "90")))
    except ValueError:
        v = 90
    return max(20, min(v, 3600))


def write_settings() -> None:
    """Tell the AutoCAD side how long live mode may sit without work before it ends itself."""
    try:
        (folder() / "idle.txt").write_text(f"{idle_seconds()}\n", encoding="utf-8")
    except OSError:
        pass


def is_live() -> bool:
    f = folder() / "live.txt"
    try:
        return time.time() - f.stat().st_mtime < HEARTBEAT_SECONDS
    except OSError:
        return False


def strip_comments(code: str) -> str:
    """Remove ; comments (outside strings): the job is read as one expression."""
    out, in_str, esc = [], False, False
    for line in code.splitlines():
        buf = []
        for ch in line:
            if in_str:
                buf.append(ch)
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
                buf.append(ch)
            elif ch == ";":
                break
            else:
                buf.append(ch)
        out.append("".join(buf))
    return "\n".join(out)


# ------------------------------------------------------------------ reading AutoLISP output
_TOKEN = re.compile(r'\s*(?:(\()|(\))|("(?:[^"\\]|\\.)*")|(<[^>]*>)|(#<[^>]*>)|([^\s()"]+))', re.S)


def _unescape(s: str) -> str:
    s = re.sub(r"\\U\+([0-9A-Fa-f]{4})", lambda m: chr(int(m.group(1), 16)), s)
    return (s.replace('\\"', '"').replace("\\n", "\n").replace("\\t", "\t")
             .replace("\\e", "\x1b").replace("\\\\", "\\"))


def parse(text: str):
    """Turn what AutoLISP's prin1 writes into Python values. Dotted pairs become 2-item lists."""
    tokens = []
    pos = 0
    text = text.strip()
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m or m.end() == pos:
            break
        tokens.append(m)
        pos = m.end()

    def atom(t: str):
        if t == "nil":
            return None
        if t == "T":
            return True
        try:
            return int(t)
        except ValueError:
            pass
        try:
            return float(t)
        except ValueError:
            return t

    def read(i: int):
        m = tokens[i]
        if m.group(1):
            items, i, dotted = [], i + 1, False
            while i < len(tokens) and not tokens[i].group(2):
                if tokens[i].group(6) == ".":
                    dotted, i = True, i + 1
                    continue
                v, i = read(i)
                items.append(v)
            if dotted and len(items) == 2:
                return [items[0], items[1]], i + 1
            return items, i + 1
        if m.group(3):
            return _unescape(m.group(3)[1:-1]), i + 1
        if m.group(4) or m.group(5):
            return (m.group(4) or m.group(5)), i + 1
        return atom(m.group(6)), i + 1

    if not tokens:
        return None
    value, _ = read(0)
    return value


def pairs_to_dict(pairs) -> dict:
    return {p[0]: p[1] for p in (pairs or []) if isinstance(p, list) and len(p) == 2}


# ------------------------------------------------------------------ running jobs
def run(code: str, timeout: float = 60) -> dict:
    """Run AutoLISP in the drawing while live mode is on. Returns result and counts before/after."""
    write_settings()
    if not is_live():
        raise BridgeError(LIVE_HINT)
    d = folder()
    job = uuid.uuid4().hex[:10]
    src, result = d / f"job-{job}.lsp", d / f"job-{job}.result.txt"
    src.write_text(strip_comments(code), encoding="utf-8")
    tmp = d / "pending.tmp"
    tmp.write_text(job + "\n", encoding="utf-8")
    for attempt in range(20):  # the file can be busy for a moment while AutoCAD reads it
        try:
            os.replace(tmp, d / "pending.txt")
            break
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.05)
    end = time.time() + timeout
    while time.time() < end:
        if result.exists():
            break
        if not is_live():
            time.sleep(0.5)
            if not result.exists() and not is_live():
                raise BridgeError("Live mode stopped in AutoCAD before Claude's change ran. " + LIVE_HINT)
        time.sleep(0.1)
    else:
        raise BridgeError("AutoCAD didn't answer in time. It may be showing a dialog; ask the user to check AutoCAD.")
    text = result.read_text(encoding="utf-8", errors="replace")
    for f in (src, result):
        try:
            f.unlink()
        except OSError:
            pass
    if text.startswith("ERROR: "):
        raise BridgeError(f"AutoCAD reported an error: {text[7:]}")
    value = parse(text)
    res, before, after = (value + [None, None, None])[:3] if isinstance(value, list) else (value, None, None)
    changes = {}
    if isinstance(before, list) and isinstance(after, list) and len(before) == len(after) == 2:
        for name, b, a in zip(("modelspace_entities", "layers"), before, after):
            if b != a:
                changes[name] = f"{b} -> {a}"
    return {"result": res, "changes": changes}


def command_to_lisp(line: str) -> str:
    """A command line as a .scr script would type it (space = Enter) as an AutoLISP call."""
    parts = line.rstrip("\n").split(" ")
    while parts and parts[-1] == "" and len(parts) > 1 and parts[-2] == "":
        parts.pop()
    quoted = " ".join('""' if p == "" else '"' + p.replace("\\", "\\\\").replace('"', '\\"') + '"' for p in parts)
    return f"(command {quoted})"


# ------------------------------------------------------------------ reading the drawing
INFO = """(list (getvar "DWGNAME") (getvar "DWGPREFIX") (getvar "INSUNITS") (getvar "CTAB")
 (aa-layer-count) (aa-entity-count) (getvar "DBMOD")
 (if (vl-catch-all-error-p (setq lo (vl-catch-all-apply 'layoutlist nil))) nil lo))"""

LAYERS = """(setq out nil l (tblnext "LAYER" T))
(while l
 (setq c (cdr (assoc 62 l)) fl (cdr (assoc 70 l)))
 (setq out (cons (list (cdr (assoc 2 l)) (abs c) (if (minusp c) 0 1) (logand fl 1) (if (= 4 (logand fl 4)) 1 0) (cdr (assoc 6 l))) out))
 (setq l (tblnext "LAYER")))
(reverse out)"""

ENTITIES = """(setq ss (ssget "_X" FILTER) n (if ss (sslength ss) 0) lim (min n LIMIT) i 0 bt nil bl nil)
(while (< i lim)
 (setq e (entget (ssname ss i)) bt (aa-inc (cdr (assoc 0 e)) bt) bl (aa-inc (cdr (assoc 8 e)) bl) i (1+ i)))
(list n lim bt bl)"""

UNITS = {0: "unitless", 1: "inches", 2: "feet", 4: "mm", 5: "cm", 6: "m"}


def info() -> dict:
    v = run(INFO, timeout=30)["result"] or []
    v = (v + [None] * 8)[:8]
    return {
        "name": v[0], "path": f"{v[1] or ''}{v[0] or ''}", "saved": v[6] == 0,
        "units": UNITS.get(v[2], f"INSUNITS={v[2]}"), "current_layout": v[3],
        "layer_count": v[4], "modelspace_entities": v[5], "layouts": v[7],
    }


def layers() -> list[dict]:
    rows = run(LAYERS, timeout=30)["result"] or []
    return [{"name": r[0], "color": r[1], "on": bool(r[2]), "frozen": bool(r[3]),
             "locked": bool(r[4]), "linetype": r[5]} for r in rows]


def entities(layer: str = "", limit: int = 20000) -> dict:
    filt = "'((410 . \"Model\"))" if not layer else \
        "(list (cons 410 \"Model\") (cons 8 \"" + layer.replace('"', '\\"') + "\"))"
    code = ENTITIES.replace("FILTER", filt).replace("LIMIT", str(int(limit)))
    n, lim, bt, bl = (run(code, timeout=120)["result"] + [0, 0, [], []])[:4]
    return {"total_in_modelspace": n, "scanned": lim, "truncated": n > lim,
            "by_type": pairs_to_dict(bt), "by_layer": pairs_to_dict(bl)}


def end_live(wait: float = 5.0) -> dict:
    """Ask AutoCAD to leave live mode, so the user has AutoCAD back."""
    if not is_live():
        return {"live_mode": "already off"}
    (folder() / "stop.txt").write_text("stop\n", encoding="utf-8")
    end = time.time() + wait
    while time.time() < end:
        if not (folder() / "live.txt").exists():
            return {"live_mode": "off; AutoCAD is the user's again"}
        time.sleep(0.2)
    return {"live_mode": "stopping; it ends within a few seconds"}


def autocad_window_id() -> int | None:
    """The main AutoCAD window (largest, on screen), without needing extra permissions."""
    try:
        import Quartz  # pyobjc, installed on Mac only
    except ImportError:
        return None
    opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    best, area = None, 0
    for w in Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []:
        owner = str(w.get("kCGWindowOwnerName", ""))
        if not owner.lower().startswith("autocad") or "plot style" in owner.lower():
            continue
        if int(w.get("kCGWindowLayer", 1)) != 0:
            continue
        b = w.get("kCGWindowBounds", {})
        a = float(b.get("Width", 0)) * float(b.get("Height", 0))
        if a > area:
            best, area = int(w.get("kCGWindowNumber")), a
    return best


def capture(zoom_extents: bool = False, app_path: str | None = None) -> Path:
    """Picture of the AutoCAD window only (needs Screen Recording permission once).
    Falls back to the whole screen with AutoCAD in front if the window can't be found."""
    if not is_live():
        raise BridgeError(LIVE_HINT)
    if zoom_extents:
        run('(command "_.ZOOM" "_E")', timeout=30)
    png = folder() / f"view-{uuid.uuid4().hex[:8]}.png"
    wid = autocad_window_id()
    if wid:
        cmd = ["screencapture", "-x", "-o", "-l", str(wid), str(png)]
    else:
        if app_path:
            subprocess.run(["open", "-a", app_path], timeout=15)
            time.sleep(0.7)
        cmd = ["screencapture", "-x", "-m", str(png)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if zoom_extents:
        try:
            run('(command "_.ZOOM" "_P")', timeout=30)
        except BridgeError:
            pass
    if r.returncode != 0 or not png.exists():
        raise BridgeError(
            "macOS didn't allow the screen picture. Ask the user to allow Claude in System Settings > "
            "Privacy & Security > Screen & System Audio Recording, then try again."
        )
    return png
