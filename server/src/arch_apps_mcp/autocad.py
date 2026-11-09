"""AutoCAD bridge.

Windows: talks to the running AutoCAD through its COM automation interface.
Mac: AutoCAD has no automation interface, so scripts are saved to a folder and the
user loads them with one command; the result is then read back from a file.
"""
from __future__ import annotations

import subprocess
import sys
import time
import uuid
from collections import Counter
from pathlib import Path

from .util import BridgeError, home

IS_WIN = sys.platform == "win32"
_BUSY = (-2147418111, -2147417846)  # call rejected / app busy

MAC_NOTE = (
    "AutoCAD for Mac can't be driven directly. The script was saved to a file; "
    "ask the user to run it, then call autocad_read_result."
)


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
    if not IS_WIN:
        raise BridgeError(
            "Reading AutoCAD directly only works on Windows. On a Mac, use autocad_run_lisp "
            "(it saves a script the user loads) or ask the user for the DWG/DXF file."
        )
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
        return {"connected": False, "mode": "file-based (Mac)", "note": MAC_NOTE}
    try:
        app = _app()
        return {"connected": True, "version": str(_retry(lambda: app.Version))}
    except BridgeError as e:
        return {"connected": False, "note": str(e)}


_UNITS = {0: "unitless", 1: "inches", 2: "feet", 4: "mm", 5: "cm", 6: "m"}


def info() -> dict:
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


def run_commands(commands: list[str]) -> dict:
    d = _doc()
    for c in commands:
        _retry(lambda c=c: d.SendCommand(c if c.endswith(("\n", " ")) else c + "\n"))
    return {"sent": len(commands)}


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
    job = uuid.uuid4().hex[:8]
    folder = home("autocad")
    lsp, out = folder / f"job-{job}.lsp", folder / f"job-{job}.result.txt"
    # AutoCAD reads .lsp files in the system code page unless they carry a BOM.
    lsp.write_text(_lisp_wrapper(code, out), encoding="utf-8-sig")
    if not IS_WIN:
        return {
            "manual_step": f"In AutoCAD type APPLOAD, press Enter, and choose: {lsp}",
            "job": job,
            "note": MAC_NOTE,
        }
    d = _doc()
    lsp_s = str(lsp).replace("\\", "/")
    _retry(lambda: d.SendCommand(f'(load "{lsp_s}") '))
    end = time.time() + timeout
    while time.time() < end:
        if out.exists():
            time.sleep(0.1)
            return read_result(job)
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
        subprocess.run(["open", str(p)], check=True)
    return {"opened": str(p)}
