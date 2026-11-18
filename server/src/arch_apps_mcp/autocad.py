"""AutoCAD bridge.

Windows: talks to the running AutoCAD through its COM automation interface.
Mac: AutoCAD can't be controlled from outside, so it works through live mode
(see autocad_mac.py): the user types claude in AutoCAD.
"""
from __future__ import annotations

import subprocess
import sys
import time
import uuid
from collections import Counter
from pathlib import Path

from . import autocad_mac as mac
from .util import BridgeError, home

IS_WIN = sys.platform == "win32"
_BUSY = (-2147418111, -2147417846)  # call rejected / app busy



def _retry(fn, tries: int = 20, wait: float = 0.5):
    for i in range(tries):
        try:
            return fn()
        except Exception as e:  # pywin32 com_error
            code = getattr(e, "hresult", None) or (e.args[0] if e.args else None)
            if code in _BUSY and i < tries - 1:
                time.sleep(wait)
                continue
            raise


def _app():
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    try:
        return win32com.client.GetActiveObject("AutoCAD.Application")
    except Exception:
        raise BridgeError(
            "AutoCAD isn't open (or it's AutoCAD LT, which can't be automated). "
            "Ask the user to open AutoCAD with their drawing and try again."
        )


def _doc():
    app = _app()
    from . import glow
    glow.mark_active()  # the blue frame shows while Claude works in AutoCAD
    try:
        if _retry(lambda: app.Documents.Count) == 0:
            raise BridgeError("AutoCAD is open but no drawing is open.")
        return _retry(lambda: app.ActiveDocument)
    except BridgeError:
        raise
    except Exception as e:
        raise BridgeError(f"AutoCAD didn't answer ({e}). It may be in the middle of a command; press Esc and retry.")


def running() -> dict:
    if not IS_WIN:
        if mac.is_live():
            return {"connected": True, "mode": "live mode (Mac)"}
        return {"connected": False, "mode": "Mac: live mode is off", "note": mac.LIVE_HINT}
    try:
        app = _app()
        return {"connected": True, "version": str(_retry(lambda: app.Version))}
    except BridgeError as e:
        return {"connected": False, "note": str(e)}


_UNITS = {0: "unitless", 1: "inches", 2: "feet", 4: "mm", 5: "cm", 6: "m"}


def info() -> dict:
    if not IS_WIN:
        return mac.info()
    d = _doc()
    ins = int(_retry(lambda: d.GetVariable("INSUNITS")))
    return {
        "name": d.Name,
        "path": d.FullName,
        "saved": bool(d.Saved),
        "units": _UNITS.get(ins, f"INSUNITS={ins}"),
        "layer_count": d.Layers.Count,
        "layouts": [d.Layouts.Item(i).Name for i in range(d.Layouts.Count)],
        "modelspace_entities": d.ModelSpace.Count,
        "blocks": d.Blocks.Count,
    }


def layers() -> list[dict]:
    if not IS_WIN:
        return mac.layers()
    d = _doc()
    out = []
    for i in range(d.Layers.Count):
        l = d.Layers.Item(i)
        out.append(
            {
                "name": l.Name,
                "color": int(l.color),
                "on": bool(l.LayerOn),
                "frozen": bool(l.Freeze),
                "locked": bool(l.Lock),
                "linetype": l.Linetype,
            }
        )
    return out


def entities(layer: str = "", limit: int = 20000) -> dict:
    if not IS_WIN:
        return mac.entities(layer, limit)
    d = _doc()
    ms = d.ModelSpace
    total = ms.Count
    by_type: Counter = Counter()
    by_layer: Counter = Counter()
    n = min(total, limit)
    for i in range(n):
        e = ms.Item(i)
        lay = e.Layer
        if layer and lay.lower() != layer.lower():
            continue
        by_type[e.ObjectName.replace("AcDb", "")] += 1
        by_layer[lay] += 1
    return {
        "total_in_modelspace": total,
        "scanned": n,
        "truncated": total > n,
        "by_type": dict(by_type.most_common()),
        "by_layer": dict(by_layer.most_common()),
    }


def _counts(d) -> dict:
    try:
        return {"modelspace_entities": int(d.ModelSpace.Count), "layers": int(d.Layers.Count)}
    except Exception:
        return {}


def changes(before: dict, after: dict) -> dict:
    return {k: f"{before[k]} -> {after[k]}" for k in before if k in after and before[k] != after[k]}


def run_commands(commands: list[str]) -> dict:
    if not IS_WIN:
        out = mac.run("\n".join(mac.command_to_lisp(c) for c in commands))
        return {"sent": len(commands), "changes": out["changes"]}
    d = _doc()
    before = _counts(d)
    for c in commands:
        _retry(lambda c=c: d.SendCommand(c if c.endswith(("\n", " ")) else c + "\n"))
    return {"sent": len(commands), "changes": changes(before, _counts(d))}


# Undo marks (Windows): a mark is set before each change, so UNDO Back returns to the state just
# before it, including any views or pictures taken since. Only when undo is fully on (UNDOCTL),
# so the command never asks a question.
_UNDO_ON = '(= 1 (logand (getvar "UNDOCTL") 3))'
UNDO_MARK = f'(if {_UNDO_ON} (command "_.UNDO" "_M")) '
UNDO_BACK = f'(if {_UNDO_ON} (command "_.UNDO" "_B")) '


def set_undo_mark() -> bool:
    """Windows: set an undo mark before a change. Returns False where undo marks aren't used."""
    if not IS_WIN:
        return False
    d = _doc()
    _retry(lambda: d.SendCommand(UNDO_MARK))
    return True


def undo_to_mark() -> dict:
    if not IS_WIN:
        raise BridgeError("Automatic undo isn't available in AutoCAD for Mac.")
    d = _doc()
    before = _counts(d)
    _retry(lambda: d.SendCommand(UNDO_BACK))
    return {"changes": changes(before, _counts(d))}


def _lisp_wrapper(code: str, out: Path) -> str:
    out_s = str(out).replace("\\", "/")
    return (
        "(vl-load-com)\n"
        "(setq *aa-res* (vl-catch-all-apply (function (lambda ()\n"
        f"{code}\n"
        "))))\n"
        f'(setq *aa-f* (open "{out_s}" "w"))\n'
        "(if (vl-catch-all-error-p *aa-res*)\n"
        '  (progn (princ "ERROR: " *aa-f*) (princ (vl-catch-all-error-message *aa-res*) *aa-f*))\n'
        "  (prin1 *aa-res* *aa-f*))\n"
        "(close *aa-f*)\n(princ)\n"
    )


def run_lisp(code: str, timeout: float = 60) -> dict:
    if not IS_WIN:
        return mac.run(code, timeout)
    job = uuid.uuid4().hex[:8]
    folder = home("autocad")
    lsp, out = folder / f"job-{job}.lsp", folder / f"job-{job}.result.txt"
    # AutoCAD reads .lsp files in the system code page unless they carry a BOM.
    lsp.write_text(_lisp_wrapper(code, out), encoding="utf-8-sig")
    d = _doc()
    before = _counts(d)
    lsp_s = str(lsp).replace("\\", "/")
    _retry(lambda: d.SendCommand(f'(load "{lsp_s}") '))
    end = time.time() + timeout
    while time.time() < end:
        if out.exists():
            time.sleep(0.1)
            res = read_result(job)
            res["changes"] = changes(before, _counts(d))
            return res
        time.sleep(0.25)
    raise BridgeError(
        "AutoCAD didn't finish within the time limit. It may be waiting for input in its "
        "command line; ask the user to look at AutoCAD (Esc cancels)."
    )


def read_result(job: str) -> dict:
    out = home("autocad") / f"job-{job}.result.txt"
    if not out.exists():
        raise BridgeError("No result yet. The script hasn't been run in AutoCAD, or it is still running.")
    text = out.read_text(encoding="utf-8", errors="replace")
    if text.startswith("ERROR: "):
        raise BridgeError(f"AutoCAD reported an error: {text[7:]}")
    return {"result": text}


def open_file(path: str) -> dict:
    p = Path(path).expanduser()
    if not p.is_file():
        raise BridgeError(f"File not found: {p}")
    if IS_WIN:
        app = _app()
        _retry(lambda: app.Documents.Open(str(p)))
    else:
        from . import launcher
        copies = launcher.find("autocad")
        subprocess.run(["open", "-a", copies[0], str(p)] if copies else ["open", str(p)], check=True)
    return {"opened": str(p)}


def capture(zoom_extents: bool = False) -> bytes:
    """Picture of AutoCAD's drawing area (PNGOUT). The view is put back afterwards."""
    if not IS_WIN:
        from . import launcher
        from .util import take_image
        copies = launcher.find("autocad")
        return take_image(str(mac.capture(zoom_extents, copies[0] if copies else None)), prefix_fallback=False)
    png = home("autocad") / f"view-{uuid.uuid4().hex[:8]}.png"
    p = str(png).replace("\\", "/")
    zoom = '(command "_.ZOOM" "_E")' if zoom_extents else ""
    back = '(command "_.ZOOM" "_P")' if zoom_extents else ""
    code = (
        '(setq *aa-fd* (getvar "FILEDIA")) (setvar "FILEDIA" 0) '
        f'{zoom} (command "_.PNGOUT" "{p}" "") {back} '
        '(setvar "FILEDIA" *aa-fd*) T'
    )
    run_lisp(code, timeout=90)
    from .util import take_image
    return take_image(str(png), prefix_fallback=False)


def check_connection() -> dict:
    """Plain-words diagnosis of the AutoCAD connection, with the line to tell the user."""
    if not IS_WIN:
        return mac.check_connection()
    st = running()
    if st["connected"]:
        try:
            _doc()
            return {"status": "Connected: Claude can work in AutoCAD now.", "version": st.get("version"), "tell_user": None}
        except BridgeError as e:
            return {"status": "AutoCAD is open but not ready.", "problem": str(e),
                    "tell_user": "Open a drawing in AutoCAD (or press Esc once if a command is running), then tell me."}
    return {"status": "Not connected.", "problem": st.get("note"),
            "tell_user": "Open AutoCAD with your drawing, then tell me. (AutoCAD LT can't be connected.)"}


def end_live() -> dict:
    """Mac: leave live mode so the user can draw again. Windows has no live mode."""
    if IS_WIN:
        return {"live_mode": "not used on Windows; AutoCAD is always available to the user"}
    return mac.end_live()
