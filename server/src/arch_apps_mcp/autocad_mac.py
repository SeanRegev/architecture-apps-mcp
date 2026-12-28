"""AutoCAD for Mac: live mode.

AutoCAD for Mac can't be controlled by other programs, but it loads our AutoLISP with every
drawing it opens. So when Claude has work, knock() opens a tiny helper drawing; that closes itself
and starts live mode in the drawing the user was in (loading our current AutoLISP there first, if the
drawing was opened with an older one). If that fails, the user types claude instead.
Live mode is a self-repeating AutoCAD script (archapps_live.scr) which,
a few times a second, calls aa-tick (from archapps_live.lsp, added to acaddoc.lsp by
the installer): it runs any job Claude put in the folder, redraws and writes the result.
A script keeps AutoCAD responsive between steps. It ends when Claude calls end_live()
(stop.txt), after a while without jobs (idle.txt, default 10 minutes), or when the user
presses a key. While it runs, a blue glow around AutoCAD shows it (glow/).

Every job resets that wait. Between Claude's steps a health check (a tiny job) runs every
30 seconds, so live mode stays on while Claude works on a big project. The checks stop when
Claude calls end_live(), when live mode ends (Esc, Stop), or two hours after Claude's last
real step, so AutoCAD can never stay locked for good.

The blue frame (glow/) shows only while Claude really works in AutoCAD: while a real job runs,
and for a few seconds after it ends. The live-mode heartbeat alone doesn't show it, and health
checks never do. A health check's job id starts with "check-", so its busy file is
job-check-<id>.busy; a real job's is job-<id>.busy. The last real job's end time is kept in
last-job.txt.

Host: with ARCH_APPS_HOST=app (Parti runs the bridge) the checks stop 15 minutes after Claude's
last step, and live mode ends after 2 minutes without work, unless ARCH_APPS_KEEPALIVE_MAX or
ARCH_APPS_AUTOCAD_IDLE_SECONDS say otherwise.

Files in ~/ArchApps/autocad: live.txt (heartbeat, "2 <date>"), job-<id>.lsp/.busy/.result.txt,
live.log (what live mode did; it starts over each time), knock.log (the steps of connecting, written by
both sides; it is kept), stopped.txt (why it last stopped), last-job.txt.
"""
from __future__ import annotations

import contextlib
import os
import plistlib
import re
import subprocess
import threading
import time
import uuid
from contextvars import ContextVar
from pathlib import Path

from .core import settings
from .core.errors import BridgeError
from .core.settings import home

KEEPALIVE_EVERY = 30.0          # seconds between health checks while live mode is on
CHECK_PREFIX = "check-"         # job id prefix of health checks (their busy file: job-check-<id>.busy)
_lock = threading.Lock()        # one job at a time: AutoCAD reads one pending job
_keep = {"thread": None, "last_step": 0.0, "last_check": None}
_worked = {"at": 0.0}  # when a real job last ran in AutoCAD (end_live keeps it)
WORKED_RECENTLY = 15 * 60  # seconds: after this, saving no longer comes into AutoCAD by itself
HEARTBEAT_SECONDS = 10.0  # live mode writes every half second; this leaves room for slow moments
LIVE_VERSION = "2"  # what live.txt starts with when the current archapps_live.lsp is loaded

ASK_USER = "Click in AutoCAD, type claude and press Enter."
KNOCK_WAIT = 25.0       # seconds AutoCAD gets to open the helper drawing and let Claude in
KNOCK_TRIES = 2         # after this many failures in a row, ask the user instead for a while
KNOCK_PAUSE = 60.0      # how long (seconds) before Claude tries by itself again
HELPER = "Claude is connecting.dwg"  # the same name is in archapps_live.lsp
USER_STOPS = ("key pressed", "the Stop button", "the Stop Claude app")
TAKEN_HOLD = 20.0       # seconds Claude stays out after the user takes AutoCAD back
_knock_lock = threading.Lock()
_knock = {"failed": 0, "last": 0.0}  # failures in a row, when the last one was (monotonic)
_this_call: ContextVar[dict | None] = ContextVar("autocad_tool_call", default=None)

NOT_OPEN = "AutoCAD isn't open. Open it with open_app, with the user's drawing if you know which one."
READY = ("AutoCAD is open. Just call the AutoCAD tool you need: Claude connects by itself. Don't ask the "
         "user to type or click anything first.")
BUSY = ("The user is in the middle of a command in AutoCAD, so nothing was done. Ask them in one line to "
        "finish it or press Esc, then call the tool again.")
TAKEN = ("The user took AutoCAD back. Stop working in AutoCAD, say in one line what is done so far, and "
         "wait. When they ask you to go on, just call the tool again.")
AGAIN = "AutoCAD was handed back to the user before this step ran. Call the tool again to go on."
LIVE_HINT = (
    "AutoCAD isn't letting Claude in right now, and connecting by itself didn't work. Ask the user exactly this, as one "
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
        if knock_works():
            return 120.0
        return 900.0 if _app_host() else 7200.0


def idle_seconds() -> int:
    default = 120 if _app_host() else 600
    if knock_works() and os.environ.get("ARCH_APPS_AUTOCAD_IDLE_SECONDS", "").strip() in ("", "600"):
        return 60  # Claude can come back by itself, so AutoCAD goes back to the user soon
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
    from . import glow
    live = folder() / "live.txt"
    return any(not glow.job_over(j, live) for j in folder().glob("job-*.busy"))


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


# ------------------------------------------------------------------ connecting without the user
def knock_works() -> bool:
    """True once connecting by itself has worked on this computer (and hasn't failed since)."""
    return (settings.HOME / "autocad" / "knock-ok.txt").exists()


def _process_pattern(app: str) -> str:
    """For pgrep -f (POSIX extended, so a space stays a space): the app's main program at the start of the
    command line, alone or with a file or an option after it. Not its helpers, and not another program
    that merely has this path among its arguments."""
    contents = app.rstrip("/") + "/Contents/"
    try:
        with open(contents + "Info.plist", "rb") as f:
            program = str(plistlib.load(f)["CFBundleExecutable"])
    except Exception:  # noqa: BLE001 - unreadable or damaged: then any program in the app's own folder
        program = ""
    path = re.sub(r"([][\\.^$*+?(){}|])", r"\\\1", contents + "MacOS/" + program)
    return f"^{path}( [-/]|$)" if program else f"^{path}"


def _runs_from_another_folder() -> bool:
    """An AutoCAD that isn't in the usual folder may be open. Claude can't connect to it by itself, but
    the user must hear that work in it wasn't saved. True also when macOS can't tell."""
    try:
        return subprocess.run(["pgrep", "-f", r"AutoCAD [0-9]{4}\.app/Contents/MacOS"],
                              capture_output=True, timeout=10).returncode != 1
    except (OSError, subprocess.SubprocessError):
        return True


def look_for_app() -> tuple[str | None, bool]:
    """(the AutoCAD that is open now, or None; whether macOS could tell)."""
    from . import launcher
    sure = True
    for app in launcher.find("autocad"):
        try:
            code = subprocess.run(["pgrep", "-f", _process_pattern(app)], capture_output=True, timeout=10).returncode
        except (OSError, subprocess.SubprocessError):
            code = -1
        if code == 0:
            return app, True
        sure = sure and code == 1  # 1: no such program; anything else: pgrep itself failed
    return None, sure and not _runs_from_another_folder()


def running_app() -> str | None:
    """The AutoCAD that is open now. With several versions installed, never start another one."""
    return look_for_app()[0]


@contextlib.contextmanager
def one_call():
    """Around one tool call: Claude opens the helper drawing at most once in it."""
    token = _this_call.set({})
    try:
        yield
    finally:
        _this_call.reset(token)


def can_knock() -> bool:
    if (_this_call.get() or {}).get("knocked"):
        return False
    paused = _knock["failed"] >= KNOCK_TRIES and time.monotonic() - _knock.get("last", 0.0) < KNOCK_PAUSE
    return not paused and (folder() / HELPER).exists()


def user_took_over() -> bool:
    """The user pressed Esc or Stop a moment ago: AutoCAD is theirs."""
    try:
        age = time.time() - (folder() / "stopped.txt").stat().st_mtime
    except OSError:
        return False
    return age < TAKEN_HOLD and last_stop_reason() in USER_STOPS


# The steps of connecting, in knock.log. These are Claude's; archapps_live.lsp writes its own there.
KNOCK_LOG_LINES = 200
ASKED = "asked AutoCAD to open the helper"
OPEN_FAILED = "couldn't open the helper"
CONNECTED = "connected"
WAS_BUSY = "busy"
NO_ANSWER = "no answer after"
CANT_TELL = "couldn't tell whether AutoCAD is open"
# AutoCAD's last step -> where connecting stopped.
STOPPED_AFTER = {
    "helper opened": "Claude's small helper drawing opened, but its work didn't start.",
    "closing helper": ("Claude's small helper drawing was closing, but Claude didn't get into the user's drawing "
                       "after it. Maybe no drawing is open."),
    "helper still open": "Claude's small helper drawing didn't close.",
    "script loaded in drawing": "Claude's part was loaded in the user's drawing, but connecting didn't start there.",
    "connecting": "Claude reached the user's drawing, but AutoCAD didn't answer after that.",
    "user in a command": "The user was in the middle of a command in AutoCAD.",
    "part of the setup is missing": "The helper drawing opened, but part of Claude's setup is missing.",
}


def knock_log(lines: int = 12) -> list[str]:
    try:
        text = (folder() / "knock.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return text.splitlines()[-lines:]


def _log_step(step: str) -> None:
    """One line in the same form AutoCAD writes. Never drawing names or folders."""
    try:
        with open(folder() / "knock.log", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y%m%d.%H%M%S')} {step}\n")
    except OSError:
        pass


def _trim_knock_log() -> None:
    try:
        f = folder() / "knock.log"
        if f.exists() and len(f.read_text(encoding="utf-8", errors="replace").splitlines()) > KNOCK_LOG_LINES:
            f.write_text("\n".join(knock_log(KNOCK_LOG_LINES)) + "\n", encoding="utf-8")
    except OSError:
        pass


def stopped_at() -> str | None:
    """At which step the last try to connect stopped, in plain words. None: it worked, or never tried."""
    steps = [line.partition(" ")[2] for line in knock_log(KNOCK_LOG_LINES)]
    if CANT_TELL in steps[-1:]:
        return "Claude couldn't see whether AutoCAD is open."
    if ASKED not in steps:
        return None
    steps = steps[len(steps) - steps[::-1].index(ASKED):]  # only the last try
    if CONNECTED in steps:
        return None
    if OPEN_FAILED in steps:
        return "AutoCAD couldn't be asked to open Claude's small helper drawing."
    if any(s in STOPPED_AFTER for i, s in enumerate(steps) if any(x.startswith(NO_ANSWER) for x in steps[:i])):
        return "AutoCAD was slow: it opened Claude's small helper drawing after Claude had stopped waiting."
    last = next((s for s in reversed(steps) if s in STOPPED_AFTER), None)
    return STOPPED_AFTER[last] if last else (
        "AutoCAD didn't open Claude's small helper drawing, or didn't load Claude's part with it. If a drawing "
        "called Claude is connecting is open, the user can close it.")


def knock(app: str) -> bool:
    """Open the helper drawing, and wait until AutoCAD lets Claude into the user's drawing."""
    d = folder()
    call = _this_call.get()
    if call is not None:
        call["knocked"] = True
    _trim_knock_log()
    _log_step(ASKED)
    ok, busy = d / "knock-ok.txt", d / "knock-busy.txt"
    busy.unlink(missing_ok=True)
    (d / "knock.txt").write_text(f"{time.time()}\n", encoding="utf-8")
    try:
        subprocess.run(["open", "-a", app, str(d / HELPER)], capture_output=True, timeout=15, check=True)
        end = time.time() + KNOCK_WAIT
        while time.time() < end:
            if is_live():
                _knock["failed"] = 0
                ok.write_text("yes\n", encoding="utf-8")
                _log_step(CONNECTED)
                if call is not None:
                    call["connected"] = True
                return True
            if busy.exists():
                _log_step(WAS_BUSY)
                raise BridgeError(BUSY)
            time.sleep(0.2)
        _log_step(f"{NO_ANSWER} {KNOCK_WAIT:g} s")
    except (OSError, subprocess.SubprocessError):
        _log_step(OPEN_FAILED)
    finally:
        busy.unlink(missing_ok=True)
        (d / "knock.txt").unlink(missing_ok=True)  # a late helper must not connect any more
    _knock["failed"] += 1
    _knock["last"] = time.monotonic()
    ok.unlink(missing_ok=True)
    return False


def ensure_live() -> None:
    """Make sure Claude is in the user's drawing, connecting by itself when needed."""
    if is_live():
        return
    if user_took_over():
        raise BridgeError(TAKEN)
    from . import launcher
    if not launcher.find("autocad"):
        raise BridgeError(LIVE_HINT)
    with _knock_lock:
        if is_live():
            return
        app, sure = look_for_app()
        if app is None and sure:
            raise BridgeError(NOT_OPEN)
        if app is None:
            _log_step(CANT_TELL)  # and don't knock: that would open AutoCAD if it is closed
        elif can_knock() and knock(app):
            return
    raise BridgeError(AGAIN if (_this_call.get() or {}).get("connected") else LIVE_HINT)


def state() -> dict:
    """For apps_status: looks only, never connects."""
    if is_live():
        return {"connected": True, "mode": "live mode (Mac)"}
    from . import launcher
    if launcher.find("autocad"):
        app, sure = look_for_app()
        if app is None and sure:
            return {"connected": False, "mode": "Mac", "note": NOT_OPEN}
        if app and can_knock():
            return {"connected": knock_works(), "mode": "Mac: ready", "note": READY}
    return {"connected": False, "mode": "Mac: live mode is off", "note": LIVE_HINT}


# ------------------------------------------------------------------ running jobs
def run(code: str, timeout: float = 60) -> dict:
    """Run AutoLISP in the drawing while live mode is on. Returns result and counts before/after.
    Every step resets live mode's wait, and starts the health checks that keep it on."""
    ensure_live()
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


def claude_worked_here() -> bool:
    """AutoCAD answered a real job of Claude's (not a health check) a short while ago, and the user
    didn't take AutoCAD back since."""
    return time.time() - _worked["at"] < WORKED_RECENTLY and last_stop_reason() not in USER_STOPS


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
                reason = last_stop_reason() or "live mode ended"
                raise BridgeError(f"AutoCAD was handed back to the user before this step ran ({reason}). "
                                  + (TAKEN if reason in USER_STOPS else "Call the tool again to go on."))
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
        _worked["at"] = time.time()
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
    ensure_live()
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
REOPEN = "Close the drawing in AutoCAD and open it again, then ask me once more."


def _setup_state() -> list[dict]:
    """Each AutoCAD settings folder: is Claude's part installed, and does it use Claude's folder?"""
    from . import installer
    want = str(folder()).rstrip("/") + "/"

    def read(f: Path) -> str:
        try:
            return f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    out = []
    for d in installer._autocad_support_dirs():
        block, files = installer.autocad_block(d), installer.autocad_files(d)
        text = read(d / "acaddoc.lsp")
        m = re.search(r'\(setq \*aa-dir\* "([^"]*)"\)', text)
        out.append({
            "autocad": installer._autocad_version(d),
            "installed": installer.BEGIN in text and all((d / name).exists() for name in files),
            "same_folder": bool(m) and m.group(1) == want.replace("\\", "/"),
            "current": block in text and all(read(d / name) == wanted for name, wanted in files.items()),
        })
    return out


def check_connection(repair: bool = True) -> dict:
    """Why Claude can or can't work in AutoCAD for Mac right now, in plain words, with the one
    line to tell the user. Repairs Claude's setup in AutoCAD when it is missing or outdated."""
    out = _check_connection(repair)
    # Kept when connected too: after the user typed "claude" it still tells why Claude couldn't come in by itself.
    return {**out, "connecting_stopped_at": stopped_at(), "connecting_steps": knock_log()}


def _check_connection(repair: bool) -> dict:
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
                          "It has been repaired.")
        out["tell_user"] = REOPEN  # only if Claude can't get into the open drawing below
    if live:
        try:
            first = (folder() / "live.txt").read_text(encoding="utf-8").split(" ", 1)[0]
        except OSError:
            first = ""
        if first != LIVE_VERSION and not job_running():
            out["problem"] = "This drawing was opened before Claude's part was updated."
            out["tell_user"] = REOPEN
            return out
        out["status"] = "Connected: Claude can work in AutoCAD now."
        out["tell_user"] = None
        out.pop("problem", None)
        return out
    if user_took_over():
        out["status"] = "The user took AutoCAD back a moment ago."
        out["tell_user"] = None
        out["next"] = TAKEN
        return out
    from . import launcher
    if launcher.find("autocad"):
        app, sure = look_for_app()
        if app is None and sure:
            out["problem"], out["tell_user"], out["next"] = "AutoCAD isn't open.", None, NOT_OPEN
            return out
        _knock["failed"] = 0  # asked to check: try again even if it failed before
        try:
            with _knock_lock:
                connected = is_live() or (app is not None and can_knock() and knock(app))
        except BridgeError as e:
            out["status"], out["next"] = "Not connected yet.", str(e)
            out["tell_user"] = "Finish the command in AutoCAD or press Esc, then I'll go on."
            return out
        if connected:
            out["live_mode"], out["status"] = "on", "Connected: Claude can work in AutoCAD now."
            out["tell_user"] = None
            out.pop("problem", None)  # repaired, and loaded in the drawing that is open
            return out
        if app is None:
            _log_step(CANT_TELL)
        out["recent_events"] = log_tail()
    out["status"] = "Not connected: AutoCAD has live mode off, and Claude couldn't connect by itself."
    if out["last_stop"]:
        out["why_it_stopped"] = out["last_stop"]
    if "repair" in out:
        return out  # the drawing that is open still has the old part: tell_user says to reopen it
    out["tell_user"] = ASK_USER
    out["if_typing_claude_does_nothing"] = (
        "If AutoCAD says the command is unknown, ask them to close and reopen the drawing (and click "
        "Always Load if AutoCAD asks about loading a file). Nothing else: no APPLOAD, no terminal.")
    return out
