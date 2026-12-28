"""Python that runs inside Rhino. It must stay Python 2.7 compatible: Rhino 7 runs it in IronPython."""
from __future__ import annotations

import json

_OPEN_DOCUMENTS = """
import Rhino
try:
    _docs = list(Rhino.RhinoDoc.OpenDocuments())
except Exception:
    _docs = [Rhino.RhinoDoc.ActiveDoc]
_act = Rhino.RhinoDoc.ActiveDoc
"""

# result = {"docs": [{"path", "unsaved", "serial", "active"}], "mac": bool}
LIST_DOCUMENTS = _OPEN_DOCUMENTS + """
_mac = False
try:
    _mac = bool(Rhino.Runtime.HostUtils.RunningOnOSX)
except Exception:
    pass
_out = []
for _d in _docs:
    if _d is None or not _d.Path:
        continue
    _out.append({"path": _d.Path, "unsaved": bool(_d.Modified), "serial": int(_d.RuntimeSerialNumber),
                 "active": _act is not None and _d.RuntimeSerialNumber == _act.RuntimeSerialNumber})
result = {"docs": _out, "mac": _mac}
"""

_SAVE_DOCUMENTS = """
import json
""" + _OPEN_DOCUMENTS + """
_want = PATHS
_out = []
for _d in _docs:
    if _d is None or not _d.Path or _d.Path not in _want:
        continue
    try:
        if hasattr(_d, "Save"):
            _ok = _d.Save()
        else:
            _ok = _d.WriteFile(_d.Path, Rhino.FileIO.FileWriteOptions())
            if _ok:
                _d.Modified = False
        _out.append({"path": _d.Path, "ok": bool(_ok), "error": "" if _ok else "Rhino didn't save it."})
    except Exception as _e:
        _out.append({"path": _d.Path, "ok": False, "error": "%s" % _e})
result = _out
"""


def save_documents(paths: list[str]) -> str:
    """Script that saves these open documents. result = [{"path", "ok", "error"}]"""
    return _SAVE_DOCUMENTS.replace("PATHS", f"json.loads({json.dumps(json.dumps(paths))})")
