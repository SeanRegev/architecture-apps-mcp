"""AutoCAD for Mac: live mode.

AutoCAD for Mac can't be controlled by other programs. Instead, the user types claude
in AutoCAD. That starts a self-repeating AutoCAD script (archapps_live.scr) which,
a few times a second, calls aa-tick (from archapps_live.lsp, added to acaddoc.lsp by
the installer): it runs any job Claude put in the folder, redraws and writes the result.
A script keeps AutoCAD responsive between steps. It ends when Claude calls end_live()
(stop.txt), after a while without jobs (idle.txt, default 10 minutes), or when the user
presses a key. While it runs, a blue glow around AutoCAD shows it (glow.py).

Every job resets that wait. Between Claude's steps a health check (a tiny job) runs every
30 seconds, so live mode stays on while Claude works on a big project. The checks stop when
Claude calls end_live(), when live mode ends (Esc, Stop), or two hours after Claude's last
real step, so AutoCAD can never stay locked for good.

The blue frame (glow.py) shows only while Claude really works in AutoCAD: while a real job runs,
and for a few seconds after it ends. The live-mode heartbeat alone doesn't show it, and health
checks never do. A health check's job id starts with "check-", so its busy file is
job-check-<id>.busy; a real job's is job-<id>.busy. The last real job's end time is kept in
last-job.txt.

Host: with ARCH_APPS_HOST=app (Parti runs the bridge) the checks stop 15 minutes after Claude's
last step, and live mode ends after 2 minutes without work, unless ARCH_APPS_KEEPALIVE_MAX or
ARCH_APPS_AUTOCAD_IDLE_SECONDS say otherwise.

Files in ~/ArchApps/autocad: live.txt (heartbeat, "2 <date>"), job-<id>.lsp/.busy/.result.txt,
live.log (what live mode did), stopped.txt (why it last stopped), last-job.txt.
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path

from .util import BridgeError, home

KEEPALIVE_EVERY = 30.0          # seconds between health checks while live mode is on
CHECK_PREFIX = "check-"         # job id prefix of health checks (their busy file: job-check-<id>.busy)
_lock = threading.Lock()        # one job at a time: AutoCAD reads one pending job
_keep = {"thread": None, "last_step": 0.0, "last_check": None}
HEARTBEAT_SECONDS = 10.0  # live mode writes every half second; this leaves room for slow moments
LIVE_VERSION = "2"  # what live.txt starts with when the current archapps_live.lsp is loaded

ASK_USER = "Click in AutoCAD, type claude and press Enter."
LIVE_HINT = (
    "AutoCAD isn't letting Claude in right now (live mode is off). Ask the user exactly this, as one "
    f"short line, then try again: \"{ASK_USER}\" Don't turn it on yourself, don't write commands in "
    "capitals, and don't suggest APPLOAD, the terminal or any other setup step. If it still doesn't "
    "work, call autocad_check_connection and follow what it says."
)


def folder() -> Path:
    return home("autocad")


def _app_host() -> bool:
    """True when Parti (ARCH_APPS_HOST=app) runs the bridge: shorter live mode."""
    return os.environ.get("ARCH_APPS_HOST", "").strip().lower() == "app"


def keepalive_max() -> float:
    """Seconds the health checks go on after Claude's last real step. 7200 (900 under Parti).
    ARCH_APPS_KEEPALIVE_MAX overrides it in any host, kept between 60 and 7200."""
    raw = os.environ.get("ARCH_APPS_KEEPALIVE_MAX", "").strip()
    try:
        return max(60.0, min(float(raw), 7200.0))
    except ValueError:
        return 900.0 if _app_host() else 7200.0


def idle_seconds() -> int:
    default = 120 if _app_host() else 600
    raw = os.environ.get("ARCH_APPS_AUTOCAD_IDLE_SECONDS", "").strip() or str(default)
    try:
        v = int(float(raw))
    except ValueError:
        v = default
    return max(5, min(v, 3600))


def write_settings() -> None:
    """Tell the AutoCAD side how long live mode may sit without work before it ends itself."""
    try:
        (folder() / "idle.txt").write_text(f"{idle_seconds()}\n", encoding="utf-8")
    except OSError:
        pass


def heartbeat_age() -> float | None:
    """Seconds since live mode last said it was alive, or None if it never did."""
    try:
        return time.time() - (folder() / "live.txt").stat().st_mtime
    except OSError:
        return None


def job_running() -> bool:
    return any(folder().glob("job-*.busy"))


def is_live() -> bool:
    age = heartbeat_age()
    alive = (age is not None and age < HEARTBEAT_SECONDS) or job_running()
    if alive:
        from . import glow
        glow.ensure_running()
    return alive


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
    """Run AutoLISP in the drawing while live mode is on. Returns result and counts before/after.
    Every step resets live mode's wait, and starts the health checks that keep it on."""
    with _lock:
        out = _run(code, timeout)
    _keep["last_step"] = time.time()
    _start_keepalive()
    return out


def _mark_real_job_end() -> None:
    try:
        (folder() / "last-job.txt").write_text(f"{time.time()}\n", encoding="utf-8")
    except OSError:
        pass


def health_check(timeout: float = 20) -> bool:
    """A tiny job: tells whether AutoCAD answers, and resets live mode's wait."""
    if not _lock.acquire(blocking=False):
        return True  # a real step is running right now, which says the same
    try:
        _run("T", timeout, check=True)
        _keep["last_check"] = time.time()
        return True
    except BridgeError:
        return False
    finally:
        _lock.release()


def _keepalive_loop() -> None:
    while True:
        time.sleep(KEEPALIVE_EVERY)
        if time.time() - _keep["last_step"] > keepalive_max() or not is_live():
            break  # Claude finished long ago, or AutoCAD is the user's again
        health_check()  # a failed check (a dialog open, say) is tried again next time
    _keep["thread"] = None


def _start_keepalive() -> None:
    t = _keep["thread"]
    if t is None or not t.is_alive():
        _keep["thread"] = threading.Thread(target=_keepalive_loop, name="autocad-keepalive", daemon=True)
        _keep["thread"].start()


def keepalive_state() -> dict:
    t, last = _keep["thread"], _keep["last_check"]
    return {"health_checks": "on, every 30 s" if t is not None and t.is_alive() else "off",
            "last_health_check_seconds_ago": None if last is None else round(time.time() - last)}


def _run(code: str, timeout: float = 60, check: bool = False) -> dict:
    write_settings()
    if not is_live():
        raise BridgeError(LIVE_HINT)
    d = folder()
    job = (CHECK_PREFIX if check else "") + uuid.uuid4().hex[:10]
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
    busy = d / f"job-{job}.busy"
    end = time.time() + timeout
    while time.time() < end:
        if result.exists():
            break
        if not busy.exists() and not is_live():
            time.sleep(0.5)
            if not result.exists() and not busy.exists() and not is_live():
                raise BridgeError("AutoCAD was handed back to the user before this step ran "
                                  f"({last_stop_reason() or 'live mode ended'}). " + LIVE_HINT)
        time.sleep(0.1)
    else:
        for f in (src, busy):  # a leftover busy file would keep the blue frame up
            try:
                f.unlink()
            except OSError:
                pass
        raise BridgeError("AutoCAD didn't answer in time. It may be showing a message or dialog: ask the "
                          "user to look at AutoCAD and close it, then try again.")
    text = result.read_text(encoding="utf-8", errors="replace")
    for f in (src, result, busy):
        try:
            f.unlink()
        except OSError:
            pass
    if not check:
        _mark_real_job_end()  # the blue frame lingers a few seconds after a real job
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


def last_stop_reason() -> str | None:
    try:
        return (folder() / "stopped.txt").read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def log_tail(lines: int = 8) -> list[str]:
    try:
        return (folder() / "live.log").read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]
    except OSError:
        return []


def end_live(wait: float = 5.0) -> dict:
    """Ask AutoCAD to leave live mode, so the user has AutoCAD back."""
    _keep["last_step"] = 0.0  # no more health checks
    if not is_live():
        return {"live_mode": "already off"}
    (folder() / "stop.txt").write_text("claude\n", encoding="utf-8")
    end = time.time() + wait
    while time.time() < end:
        if not (folder() / "live.txt").exists():
            return {"live_mode": "off; AutoCAD is the user's again"}
        time.sleep(0.2)
    return {"live_mode": "stopping; it ends within a few seconds"}


def autocad_window() -> tuple[int, dict] | None:
    """The main AutoCAD window (largest, on screen) and its bounds (X, Y, Width, Height, top-left
    origin), without needing extra permissions."""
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
            best, area = (int(w.get("kCGWindowNumber")), {k: float(b.get(k, 0)) for k in ("X", "Y", "Width", "Height")}), a
    return best


def autocad_window_id() -> int | None:
    w = autocad_window()
    return w[0] if w else None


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


# ------------------------------------------------------------------ checking the connection
def _setup_state() -> list[dict]:
    """Each AutoCAD settings folder: is Claude's part installed, and does it use Claude's folder?"""
    from . import installer
    want = str(folder()).rstrip("/") + "/"
    out = []
    for d in installer._autocad_support_dirs():
        f = d / "acaddoc.lsp"
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            text = ""
        m = re.search(r'\(setq \*aa-dir\* "([^"]*)"\)', text)
        out.append({
            "autocad": installer._autocad_version(d),
            "installed": installer.BEGIN in text and (d / "archapps_live.scr").exists(),
            "same_folder": bool(m) and m.group(1) == want.replace("\\", "/"),
            "current": "aa-after-wait" in text,
        })
    return out


def check_connection(repair: bool = True) -> dict:
    """Why Claude can or can't work in AutoCAD for Mac right now, in plain words, with the one
    line to tell the user. Repairs Claude's setup in AutoCAD when it is missing or outdated."""
    write_settings()
    age = heartbeat_age()
    live = is_live()
    out: dict = {
        "live_mode": "on" if live else "off",
        "last_heard_from_autocad": None if age is None else f"{age:.0f} s ago",
        "last_stop": last_stop_reason(),
        **keepalive_state(),
        "recent_events": log_tail(),
        "folder": str(folder()),
    }
    setup = _setup_state()
    out["setup"] = setup
    if not setup:
        out["problem"] = "AutoCAD's settings folder wasn't found, so Claude's part isn't installed yet."
        out["tell_user"] = "Open AutoCAD with a drawing, then tell me and I'll finish the setup."
        if repair:
            from . import installer
            out["repair"] = installer.install_autocad_mac()
        return out
    broken = [s for s in setup if not (s["installed"] and s["same_folder"] and s["current"])]
    if broken and repair:
        from . import installer
        out["repair"] = installer.install_autocad_mac()
        out["problem"] = ("Claude's part in AutoCAD was missing, outdated or pointed at another folder. "
                          "It has been repaired; drawings that were already open still use the old one.")
        out["tell_user"] = "Close the drawing in AutoCAD and open it again, then type claude and press Enter."
        return out
    if live:
        try:
            first = (folder() / "live.txt").read_text(encoding="utf-8").split(" ", 1)[0]
        except OSError:
            first = ""
        if first != LIVE_VERSION and not job_running():
            out["problem"] = "This drawing was opened before Claude's part was updated."
            out["tell_user"] = "Close the drawing in AutoCAD and open it again, then type claude and press Enter."
            return out
        out["status"] = "Connected: Claude can work in AutoCAD now."
        out["tell_user"] = None
        return out
    out["status"] = "Not connected: AutoCAD has live mode off, which is normal between tasks."
    if out["last_stop"]:
        out["why_it_stopped"] = out["last_stop"]
    out["tell_user"] = ASK_USER
    out["if_typing_claude_does_nothing"] = (
        "If AutoCAD says the command is unknown, ask them to close and reopen the drawing (and click "
        "Always Load if AutoCAD asks about loading a file). Nothing else: no APPLOAD, no terminal.")
    return out
