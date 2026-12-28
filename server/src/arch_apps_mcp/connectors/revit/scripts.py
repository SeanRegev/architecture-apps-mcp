"""Python that runs inside Revit (IronPython, through the add-in's "run" operation).

PATHS and ITEMS are replaced by the connector before a script is sent."""

_DOCS = """
import json
_uid = uiapp.ActiveUIDocument
_act = _uid.Document if _uid is not None else None
def _docs():
    return [_x for _x in uiapp.Application.Documents
            if not _x.IsLinked and not _x.IsFamilyDocument and _x.PathName]
"""

LIST_DOCUMENTS = _DOCS + """
result = [{"path": _d.PathName, "unsaved": bool(_d.IsModified),
           "active": _act is not None and _d.Equals(_act)} for _d in _docs()]
"""

SAVE = _DOCS + """
_out = []
for _d in _docs():
    if _d.PathName not in PATHS:
        continue
    try:
        if _d.IsReadOnly:
            raise Exception("it is open read-only")
        _d.Save()
        _out.append({"path": _d.PathName, "ok": True})
    except Exception as _e:
        _out.append({"path": _d.PathName, "ok": False, "error": str(_e)})
result = _out
"""

RELOAD = _DOCS + """
_out = []
_moved = False
for _t in ITEMS:
    _d = None
    for _x in _docs():
        if _x.PathName == _t["path"]:
            _d = _x
            break
    if _d is None:
        continue
    if _d.IsModified:
        _out.append({"path": _t["path"], "status": "failed", "why": "unsaved"})
        continue
    if _act is not None and _d.Equals(_act):
        _out.append({"path": _t["path"], "status": "failed", "why": "reopen" if _t["exists"] else "close"})
        continue
    try:
        _d.Close(False)
        if _t["exists"]:
            uiapp.OpenAndActivateDocument(_t["path"])
            _moved = True
            _out.append({"path": _t["path"], "status": "reloaded"})
        else:
            _out.append({"path": _t["path"], "status": "closed"})
    except Exception as _e:
        _out.append({"path": _t["path"], "status": "failed", "error": str(_e)})
if _moved and _act is not None and _act.PathName:
    try:
        uiapp.OpenAndActivateDocument(_act.PathName)
    except Exception:
        pass
result = _out
"""

ACTIVE_PATH = "result = doc.PathName if doc is not None else ''"
