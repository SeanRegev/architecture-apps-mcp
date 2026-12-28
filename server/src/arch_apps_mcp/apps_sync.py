"""Keep the apps and the project versions in step (Phase 2, missions 2A + 2B).

2A  Before a version is saved, documents that are open in the apps and belong to the project are
    saved, so the version holds what the user sees. Before files are changed on disk (go back,
    switch option, undo...), the harness refuses while an open document has unsaved changes, so no
    work in an app is lost. After files changed on disk, open documents are reloaded so the user
    never keeps working on an old copy.
2B  Before the AI's first change to a drawing since the last version, a version is saved
    automatically ("Before Claude's changes"). This replaces the old `_backup` copies.

How the apps are reached: only through the existing bridges, no new add-in commands needed:
  Rhino    rhino.call("python", code=...)   (RhinoCommon: doc.Path, doc.Modified, doc.Save...)
  AutoCAD  Windows: COM via autocad._app()/_doc() (Documents, FullName, Saved, Save, Close, Open)
           Mac: autocad.run_lisp in live mode (DWGPREFIX/DWGNAME, DBMOD, _.QSAVE); reload by
           autocad.open_file. When live mode is off, Mac AutoCAD is "skipped" with a plain reason.
  Revit    revit.call("run", {"code": ..., "transaction": ""}) (IronPython: doc.PathName,
           doc.IsModified, doc.Save(); reload = close + uiapp.OpenAndActivateDocument)
  Adobe    adobe.run_jsx(app, ...)  (app.documents[i].fullName, .saved, .save(), .revert() / close
           + open). Apps: illustrator, indesign, photoshop.
An app that isn't running is skipped silently (not listed). An app that is running but can't be
asked (bridge not installed, timeout, live mode off) goes in "skipped" with a short plain reason;
it never raises. Only documents whose file is inside the project root count. Unsaved documents
that have never been saved to a file are ignored.

CONTRACT. Paths in results are relative to the project root with forward slashes, like project.py.
`app` values: "rhino", "autocad", "revit", "illustrator", "indesign", "photoshop".
Every function returns plain JSON-safe values.

IMPLEMENTATION NOTES
  Safety first: a document with unsaved changes is never closed or reopened (that would lose the
  user's work); reload reports it as "failed" instead. Where an app can't reload a document
  safely (Revit's active document, AutoCAD on Mac, a Rhino document that isn't in front) the
  result is "failed" with the one line to tell the user.
  Every question to an app runs in a worker thread with a time limit (ASK_SECONDS to look,
  WORK_SECONDS to save or reopen), so an app that is open but stuck can't hang the tool.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

from . import adobe, autocad, project, revit, rhino
from . import autocad_mac as mac

APPS = ("rhino", "autocad", "revit", "illustrator", "indesign", "photoshop")
AUTO_MESSAGE = "Before Claude's changes"
AUTO_AUTHOR = "Claude (automatic)"
AUTO_FILE = "auto_versions.json"  # in <root>/.archgit

ASK_SECONDS = 10.0    # an open app gets this long to say which documents it has
WORK_SECONDS = 120.0  # ... and this long to save or reopen them (big drawings take a while)
_GRACE = 2.0          # extra time over the bridges' own time limits before a call is given up on

LABELS = {"rhino": "Rhino", "autocad": "AutoCAD", "revit": "Revit", "illustrator": "Illustrator",
          "indesign": "InDesign", "photoshop": "Photoshop"}
ADOBE = ("illustrator", "indesign", "photoshop")


class _Skip(Exception):
    """The app is open but can't be asked right now; the message is the plain reason."""


class _Timeout(Exception):
    pass


# ------------------------------------------------------------------ small helpers
def _timed(fn, seconds: float):
    """Run fn() with a time limit. A stuck app call is left behind in its own thread."""
    box: dict = {}

    def run():
        try:
            box["value"] = fn()
        except BaseException as e:  # noqa: BLE001 - handed to the caller below
            box["error"] = e

    t = threading.Thread(target=run, name="apps-sync", daemon=True)
    t.start()
    t.join(seconds)
    if t.is_alive():
        raise _Timeout()
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _reason(app: str, e: BaseException, seconds: float | None = None) -> str:
    label = LABELS[app]
    seconds = ASK_SECONDS if seconds is None else seconds
    if isinstance(e, _Timeout):
        return (f"{label} didn't answer within {int(seconds)} seconds. It may be busy or showing a "
                f"dialog; ask the user to look at {label}.")
    if isinstance(e, _Skip):
        return str(e)
    text = str(e).strip() or type(e).__name__
    if text.startswith(label):
        return text
    return f"{label} didn't answer: {text}"


def _js(value) -> str:
    """A JSON literal: valid in JavaScript, and a string literal for Python's json.loads."""
    return json.dumps(value)


def _py_json(value) -> str:
    """Python source that evaluates (inside Rhino or Revit) to `value`."""
    return "json.loads(" + json.dumps(json.dumps(value)) + ")"


def _lisp_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _norm(p: str) -> str:
    return os.path.normcase(p).lower()


def _resolve(p: str) -> Path | None:
    try:
        return Path(os.path.expanduser(str(p))).resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def _real_case(root: Path, parts: list[str]) -> str:
    """The parts as they are spelled on disk (Mac and Windows don't care about upper/lower case)."""
    out, here = [], root
    for part in parts:
        name = part
        try:
            if not (here / part).exists() or part not in os.listdir(here):
                low = part.lower()
                name = next((n for n in os.listdir(here) if n.lower() == low), part)
        except OSError:
            pass
        out.append(name)
        here = here / name
    return "/".join(out)


def _rel(root: Path, doc_path: str) -> str | None:
    """Path of a document relative to the project root, or None when it is outside."""
    if not doc_path or not isinstance(doc_path, str):
        return None
    p = _resolve(doc_path)
    if p is None:
        return None
    r, d = str(root), str(p)
    rn, dn = _norm(r).rstrip("/\\"), _norm(d)
    if len(dn) <= len(rn) + 1 or not dn.startswith(rn) or dn[len(rn)] not in "/\\":
        return None
    tail = d[len(rn) + 1:].replace("\\", "/")
    parts = [x for x in tail.split("/") if x]
    if not parts or parts[0].lower() == project.REPO_DIR:
        return None
    return _real_case(root, parts)


def _wanted(root: Path, rel: str, files) -> bool:
    if files is None:
        return True
    low = rel.lower()
    for f in files:
        s = str(f).strip().replace("\\", "/")
        if os.path.isabs(s) or (len(s) > 1 and s[1] == ":"):
            s = _rel(root, s) or ""
            if not s:
                continue
        s = "/".join(x for x in s.split("/") if x not in ("", ".")).lower()
        if not s or low == s or low.startswith(s + "/"):
            return True
    return False


# ------------------------------------------------------------------ is the app there?
def _not_running_note(note: str | None, not_running: str) -> bool:
    return not note or note.strip() == not_running.strip()


def _autocad_surely_closed_on_mac() -> bool:
    """True only when this is a Mac and AutoCAD is known not to run (live mode off)."""
    if sys.platform != "darwin":
        return False
    try:
        r = subprocess.run(["pgrep", "-f", r"AutoCAD [0-9]{4}\.app/Contents/MacOS"],
                           capture_output=True, text=True, timeout=5)
        return r.returncode == 1  # 1 = no such process; anything else = can't tell
    except (OSError, subprocess.SubprocessError):
        return False


def _reachable(app: str) -> bool:
    """False: not running (skip silently). Raises _Skip: running but can't be asked."""
    if app == "rhino":
        st = rhino.running()
        if not st.get("connected"):
            if _not_running_note(st.get("note"), rhino.NOT_RUNNING):
                return False
            raise _Skip(st["note"])
        return True
    if app == "revit":
        st = revit.running()
        if not st.get("connected"):
            if _not_running_note(st.get("note"), revit.NOT_RUNNING):
                return False
            raise _Skip(st["note"])
        return True
    if app == "autocad":
        if autocad.IS_WIN:
            return bool(autocad.running().get("connected"))
        if mac.is_live():
            return True
        if _autocad_surely_closed_on_mac():
            return False
        raise _Skip("Claude can't see the drawing that is open in AutoCAD right now. If it belongs to "
                    "this project, ask the user to save it first.")
    return bool(adobe.is_running(app))


# ------------------------------------------------------------------ Rhino
_RH_DOCS = """
import Rhino
try:
    _docs = list(Rhino.RhinoDoc.OpenDocuments())
except Exception:
    _docs = [Rhino.RhinoDoc.ActiveDoc]
_act = Rhino.RhinoDoc.ActiveDoc
"""

_RH_LIST = _RH_DOCS + """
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

_RH_SAVE = """
import json
""" + _RH_DOCS + """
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


def _rhino_list() -> tuple[list[dict], bool]:
    data = rhino.call("python", timeout=ASK_SECONDS, wait=ASK_SECONDS, code=_RH_LIST)
    res = (data or {}).get("result") or {}
    if isinstance(res, list):  # tolerate a plain list of documents
        return res, False
    return list(res.get("docs") or []), bool(res.get("mac"))


def _rhino_save(paths: list[str]) -> list[dict]:
    code = _RH_SAVE.replace("PATHS", _py_json(paths))
    data = rhino.call("python", timeout=WORK_SECONDS, wait=WORK_SECONDS, code=code)
    return list((data or {}).get("result") or [])


def _rhino_reload(items: list[dict]) -> list[dict]:
    docs, on_mac = _rhino_list()
    by_path = {d["path"]: d for d in docs}
    out = []
    for t in items:
        d = by_path.get(t["path"])
        if d is None:
            continue
        if d.get("unsaved"):
            out.append({"path": t["path"], "status": "failed", "why": "unsaved"})
            continue
        if not d.get("active", True) or (on_mac and not t["exists"]):
            out.append({"path": t["path"], "status": "failed",
                        "why": "reopen" if t["exists"] else "close"})
            continue
        try:
            if t["exists"]:
                rhino.call("open", timeout=WORK_SECONDS, wait=WORK_SECONDS, path=t["path"])
            else:
                rhino.call("command", timeout=WORK_SECONDS, wait=WORK_SECONDS, command="_-New _None _Enter")
            after = {x["path"]: x for x in _rhino_list()[0]}
        except Exception as e:  # noqa: BLE001
            out.append({"path": t["path"], "status": "failed", "error": _reason("rhino", e, WORK_SECONDS)})
            continue
        now = after.get(t["path"])
        if not t["exists"]:
            ok = now is None
            out.append({"path": t["path"], "status": "closed" if ok else "failed", "why": "close"})
        else:
            ok = now is not None and now.get("serial") != d.get("serial")
            out.append({"path": t["path"], "status": "reloaded" if ok else "failed", "why": "reopen"})
    return out


def _rhino_active() -> str | None:
    p = (rhino.call("info", timeout=ASK_SECONDS, wait=ASK_SECONDS) or {}).get("path")
    return p if p and p != "(not saved yet)" else None


# ------------------------------------------------------------------ Revit
_RV_DOCS = """
import json
_uid = uiapp.ActiveUIDocument
_act = _uid.Document if _uid is not None else None
def _docs():
    return [_x for _x in uiapp.Application.Documents
            if not _x.IsLinked and not _x.IsFamilyDocument and _x.PathName]
"""

_RV_LIST = _RV_DOCS + """
result = [{"path": _d.PathName, "unsaved": bool(_d.IsModified),
           "active": _act is not None and _d.Equals(_act)} for _d in _docs()]
"""

_RV_SAVE = _RV_DOCS + """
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

_RV_RELOAD = _RV_DOCS + """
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


def _revit_run(code: str, seconds: float):
    data = revit.call("run", {"code": code, "transaction": ""}, timeout=seconds)
    return (data or {}).get("result")


def _revit_list() -> list[dict]:
    return list(_revit_run(_RV_LIST, ASK_SECONDS) or [])


def _revit_save(paths: list[str]) -> list[dict]:
    return list(_revit_run(_RV_SAVE.replace("PATHS", _py_json(paths)), WORK_SECONDS) or [])


def _revit_reload(items: list[dict]) -> list[dict]:
    return list(_revit_run(_RV_RELOAD.replace("ITEMS", _py_json(items)), WORK_SECONDS) or [])


def _revit_active() -> str | None:
    return _revit_run("result = doc.PathName if doc is not None else ''", ASK_SECONDS) or None


# ------------------------------------------------------------------ AutoCAD
def _acad_docs(app) -> list:
    docs = app.Documents
    n = int(autocad._retry(lambda: docs.Count))
    return [autocad._retry(lambda i=i: docs.Item(i)) for i in range(n)]


def _acad_active_name(app) -> str:
    try:
        return str(autocad._retry(lambda: app.ActiveDocument.FullName) or "")
    except Exception:  # noqa: BLE001 - no drawing open
        return ""


_MAC_STATE = '(list (getvar "DWGPREFIX") (getvar "DWGNAME") (getvar "DBMOD") (getvar "DWGTITLED"))'


def _mac_state() -> dict | None:
    v = autocad.run_lisp(_MAC_STATE, ASK_SECONDS).get("result")
    v = (list(v) if isinstance(v, list) else []) + [None] * 4
    prefix, name, dbmod, titled = v[:4]
    if not name or titled == 0:
        return None
    return {"path": f"{prefix or ''}{name}", "unsaved": dbmod not in (0, None), "active": True}


def _autocad_list() -> list[dict]:
    if not autocad.IS_WIN:
        st = _mac_state()
        return [st] if st else []
    app = autocad._app()
    act = _acad_active_name(app)
    out = []
    for d in _acad_docs(app):
        p = str(d.FullName or "")
        if p:
            out.append({"path": p, "unsaved": not bool(d.Saved), "active": p == act})
    return out


def _autocad_save(paths: list[str]) -> list[dict]:
    if not autocad.IS_WIN:
        out = []
        for p in paths:
            code = (f'(if (= (strcat (getvar "DWGPREFIX") (getvar "DWGNAME")) {_lisp_str(p)}) '
                    '(progn (command "_.QSAVE") (getvar "DBMOD")) -1)')
            v = autocad.run_lisp(code, WORK_SECONDS).get("result")
            if v == 0:
                out.append({"path": p, "ok": True})
            elif v == -1:
                out.append({"path": p, "ok": False, "error": "it is no longer the drawing in front in AutoCAD"})
            else:
                out.append({"path": p, "ok": False, "error": "AutoCAD didn't save it (a message may be open)"})
        return out
    app = autocad._app()
    out = []
    for d in _acad_docs(app):
        p = str(d.FullName or "")
        if p not in paths:
            continue
        try:
            if bool(getattr(d, "ReadOnly", False)):
                raise RuntimeError("it is open read-only")
            autocad._retry(d.Save)
            ok = bool(d.Saved)
            out.append({"path": p, "ok": ok, "error": "" if ok else "AutoCAD didn't save it"})
        except Exception as e:  # noqa: BLE001
            out.append({"path": p, "ok": False, "error": str(e)})
    return out


def _autocad_reload(items: list[dict]) -> list[dict]:
    if not autocad.IS_WIN:
        open_now = {d["path"]: d for d in _autocad_list()}
        return [{"path": t["path"], "status": "failed",
                 "why": "unsaved" if open_now[t["path"]]["unsaved"] else ("reopen" if t["exists"] else "close")}
                for t in items if t["path"] in open_now]
    app = autocad._app()
    act = _acad_active_name(app)
    out = []
    for t in items:
        d = next((x for x in _acad_docs(app) if str(x.FullName or "") == t["path"]), None)
        if d is None:
            continue
        if not bool(d.Saved):
            out.append({"path": t["path"], "status": "failed", "why": "unsaved"})
            continue
        try:
            autocad._retry(lambda d=d: d.Close(False))
            if t["exists"]:
                autocad._retry(lambda: app.Documents.Open(t["path"]))
                out.append({"path": t["path"], "status": "reloaded"})
            else:
                out.append({"path": t["path"], "status": "closed"})
        except Exception as e:  # noqa: BLE001
            out.append({"path": t["path"], "status": "failed", "error": str(e)})
    if act:  # bring the drawing the user was on back to the front
        try:
            front = next((x for x in _acad_docs(app) if str(x.FullName or "") == act), None)
            if front is not None and _acad_active_name(app) != act:
                app.ActiveDocument = front
        except Exception:  # noqa: BLE001
            pass
    return out


def _autocad_active() -> str | None:
    if not autocad.IS_WIN:
        if not mac.is_live():
            return None
        st = _mac_state()
        return st["path"] if st else None
    return str(autocad._doc().FullName or "") or None


# ------------------------------------------------------------------ Illustrator, InDesign, Photoshop
_AD = {
    "photoshop": {
        "unsaved": "!d.saved",
        "quiet": "var __k=app.displayDialogs;app.displayDialogs=DialogModes.NO;",
        "loud": "app.displayDialogs=__k;",
        "close": "d.close(SaveOptions.DONOTSAVECHANGES);",
        "reopen": ("try{app.activeDocument=d;d.revert();}catch(e){d.close(SaveOptions.DONOTSAVECHANGES);"
                   "app.open(new File(t.path));}"),
        "front": "app.activeDocument=x;",
    },
    "illustrator": {
        "unsaved": "!d.saved",
        "quiet": "var __k=app.userInteractionLevel;app.userInteractionLevel=UserInteractionLevel.DONTDISPLAYALERTS;",
        "loud": "app.userInteractionLevel=__k;",
        "close": "d.close(SaveOptions.DONOTSAVECHANGES);",
        "reopen": "d.close(SaveOptions.DONOTSAVECHANGES);app.open(new File(t.path));",
        "front": "x.activate();",
    },
    "indesign": {
        "unsaved": "d.modified",
        "quiet": ("var __k=app.scriptPreferences.userInteractionLevel;"
                  "app.scriptPreferences.userInteractionLevel=UserInteractionLevels.NEVER_INTERACT;"),
        "loud": "app.scriptPreferences.userInteractionLevel=__k;",
        "close": "d.close(SaveOptions.NO);",
        "reopen": "d.close(SaveOptions.NO);app.open(new File(t.path));",
        "front": "app.activeDocument=x;",
    },
}

_JSX_PATH = "function __p(d){try{return d.fullName.fsName;}catch(e){return '';}}"

_JSX_LIST = _JSX_PATH + """
var a='';try{a=app.activeDocument.fullName.fsName;}catch(e){}
var o=[];for(var i=0;i<app.documents.length;i++){var d=app.documents[i],p=__p(d);if(!p)continue;
o.push({path:p,unsaved:!!(UNSAVED),active:p===a});}return o;"""

_JSX_SAVE = _JSX_PATH + """
var P=PATHS,o=[];QUIET
try{for(var i=0;i<app.documents.length;i++){var d=app.documents[i],p=__p(d),hit=false;
for(var j=0;j<P.length;j++)if(P[j]===p)hit=true;if(!p||!hit)continue;
try{d.save();var q=__p(d);
if(q!==p)o.push({path:p,ok:false,error:'it was saved under another name: '+q});else o.push({path:p,ok:true});}
catch(e){o.push({path:p,ok:false,error:String(e)});}}}finally{LOUD}
return o;"""

_JSX_RELOAD = _JSX_PATH + """
var T=ITEMS,o=[],act='';try{act=app.activeDocument.fullName.fsName;}catch(e){}
QUIET
try{for(var j=0;j<T.length;j++){var t=T[j],d=null;
for(var i=0;i<app.documents.length;i++)if(__p(app.documents[i])===t.path){d=app.documents[i];break;}
if(d===null)continue;
if(UNSAVED){o.push({path:t.path,status:'failed',why:'unsaved'});continue;}
try{if(t.exists){REOPEN o.push({path:t.path,status:'reloaded'});}
else{CLOSE o.push({path:t.path,status:'closed'});}}
catch(e){o.push({path:t.path,status:'failed',error:String(e)});}}}finally{LOUD}
try{if(act){for(var k=0;k<app.documents.length;k++){var x=app.documents[k];if(__p(x)===act){FRONT break;}}}}catch(e){}
return o;"""


def _jsx(app: str, template: str, **values) -> str:
    spec = _AD[app]
    out = template
    for key in ("unsaved", "quiet", "loud", "close", "reopen", "front"):
        out = out.replace(key.upper(), spec[key])
    for key, v in values.items():
        out = out.replace(key, _js(v))
    return out


def _adobe_list(app: str) -> list[dict]:
    return list(adobe.run_jsx(app, _jsx(app, _JSX_LIST), ASK_SECONDS) or [])


def _adobe_save(app: str, paths: list[str]) -> list[dict]:
    return list(adobe.run_jsx(app, _jsx(app, _JSX_SAVE, PATHS=paths), WORK_SECONDS) or [])


def _adobe_reload(app: str, items: list[dict]) -> list[dict]:
    return list(adobe.run_jsx(app, _jsx(app, _JSX_RELOAD, ITEMS=items), WORK_SECONDS) or [])


def _adobe_active(app: str) -> str | None:
    if not adobe.is_running(app):
        return None
    return adobe.run_jsx(app, "try{return app.activeDocument.fullName.fsName;}catch(e){return '';}",
                         ASK_SECONDS) or None


# ------------------------------------------------------------------ one place for all apps
def _list(app: str) -> list[dict]:
    if app == "rhino":
        return _rhino_list()[0]
    if app == "revit":
        return _revit_list()
    if app == "autocad":
        return _autocad_list()
    return _adobe_list(app)


def _save(app: str, paths: list[str]) -> list[dict]:
    if app == "rhino":
        return _rhino_save(paths)
    if app == "revit":
        return _revit_save(paths)
    if app == "autocad":
        return _autocad_save(paths)
    return _adobe_save(app, paths)


def _reload(app: str, items: list[dict]) -> list[dict]:
    if app == "rhino":
        return _rhino_reload(items)
    if app == "revit":
        return _revit_reload(items)
    if app == "autocad":
        return _autocad_reload(items)
    return _adobe_reload(app, items)


def _active(app: str) -> str | None:
    if app == "rhino":
        return _rhino_active()
    if app == "revit":
        return _revit_active()
    if app == "autocad":
        return _autocad_active()
    return _adobe_active(app)


def _scan(root: str, files=None) -> tuple[Path | None, list[dict], list[dict]]:
    """-> (resolved root, [{"app", "path" (relative), "app_path", "unsaved", ...}], skipped)."""
    base = _resolve(root)
    docs: list[dict] = []
    skipped: list[dict] = []
    if base is None:
        return None, docs, skipped
    for app in APPS:
        try:
            if not _timed(lambda app=app: _reachable(app), ASK_SECONDS + _GRACE):
                continue
            found = _timed(lambda app=app: _list(app), ASK_SECONDS + _GRACE)
        except Exception as e:  # noqa: BLE001 - any problem with one app only skips that app
            skipped.append({"app": app, "reason": _reason(app, e)})
            continue
        seen = set()
        for d in found or []:
            if not isinstance(d, dict):
                continue
            rel = _rel(base, d.get("path"))
            if rel is None or (app, rel) in seen or not _wanted(base, rel, files):
                continue
            seen.add((app, rel))
            docs.append({"app": app, "path": rel, "app_path": d["path"], "unsaved": bool(d.get("unsaved"))})
    return base, docs, skipped


# ------------------------------------------------------------------ the contract
def open_documents(root: str) -> dict:
    """Documents open in any app whose file is inside the project `root`.
    -> {"documents": [{"app", "path", "unsaved": bool}], "skipped": [{"app", "reason"}]}"""
    _, docs, skipped = _scan(root)
    return {"documents": [{"app": d["app"], "path": d["path"], "unsaved": d["unsaved"]} for d in docs],
            "skipped": skipped}


def save_documents(root: str, files: list[str] | None = None) -> dict:
    """Save the open documents of the project that have unsaved changes (only those in `files`
    when given). -> {"saved": [{"app", "path"}], "failed": [{"app", "path", "reason"}],
    "skipped": [{"app", "reason"}]}"""
    connected = _connect_autocad_on_mac(files)
    try:
        return _save_documents(root, files)
    finally:
        if connected:  # Claude only came in to save: AutoCAD is the user's again at once
            try:
                mac.end_live()
            except Exception:  # noqa: BLE001 - it also ends by itself after a short while
                pass


def _connect_autocad_on_mac(files) -> bool:
    """Before saving: let Claude into an open AutoCAD by itself, so unsaved work there is kept too.
    Connecting brings AutoCAD to the front, so only when the save is about AutoCAD: a .dwg is named,
    or Claude already worked there. Otherwise AutoCAD is reported as skipped.
    True if this connected it (it was off before)."""
    if autocad.IS_WIN or (files is not None and not any(_may_hold_dwg(f) for f in files)):
        return False
    if not (mac.claude_worked_here() or any(Path(str(f)).suffix.lower() == ".dwg" for f in files or [])):
        return False
    try:
        if mac.is_live() or not mac.can_knock():
            return False
        mac.ensure_live()
        return True
    except Exception:  # noqa: BLE001 - then AutoCAD is reported as skipped, with the reason
        return False


def _may_hold_dwg(f) -> bool:
    return Path(str(f)).suffix.lower() in ("", ".dwg")


def _save_documents(root: str, files: list[str] | None) -> dict:
    _, docs, skipped = _scan(root, files)
    saved: list[dict] = []
    failed: list[dict] = []
    for app in APPS:
        todo = [d for d in docs if d["app"] == app and d["unsaved"]]
        if not todo:
            continue
        by_app_path = {d["app_path"]: d["path"] for d in todo}
        try:
            answers = _timed(lambda app=app: _save(app, list(by_app_path)), WORK_SECONDS + _GRACE)
        except Exception as e:  # noqa: BLE001
            reason = _reason(app, e, WORK_SECONDS)
            failed += [{"app": app, "path": rel, "reason": reason} for rel in by_app_path.values()]
            continue
        done = set()
        for a in answers or []:
            rel = by_app_path.get(a.get("path")) if isinstance(a, dict) else None
            if rel is None or rel in done:
                continue
            done.add(rel)
            if a.get("ok"):
                saved.append({"app": app, "path": rel})
            else:
                failed.append({"app": app, "path": rel, "reason": (
                    f"{LABELS[app]} couldn't save {rel}: {str(a.get('error') or 'no reason given').rstrip('.')}. "
                    "Ask the user to save it there.")})
        for rel in by_app_path.values():
            if rel not in done:
                failed.append({"app": app, "path": rel, "reason": (
                    f"{LABELS[app]} no longer has {rel} open as it was, so it wasn't saved. "
                    "Ask the user to check it there.")})
    return {"saved": saved, "failed": failed, "skipped": skipped}


def unsaved_documents(root: str, files: list[str] | None = None) -> list[dict]:
    """Open documents of the project with unsaved changes (only those in `files` when given).
    -> [{"app", "path"}]"""
    _, docs, _ = _scan(root, files)
    return [{"app": d["app"], "path": d["path"]} for d in docs if d["unsaved"]]


def _reload_reason(app: str, rel: str, why: str | None, error: str | None) -> str:
    label = LABELS[app]
    if why == "unsaved":
        return (f"{rel} has unsaved changes in {label}, so it was left as it is (nothing was lost). "
                f"It doesn't show the restored version: ask the user to close it in {label} without "
                "saving and open it again, or to save it if they want to keep those changes.")
    if why == "close":
        return f"{rel} isn't in this version any more: ask the user to close it in {label} without saving."
    if error:
        return (f"{label} couldn't reopen {rel} ({error}). Close and reopen {rel} in {label} to see the "
                "restored version.")
    return f"Close and reopen {rel} in {label} to see the restored version."


def reload_documents(root: str, files: list[str]) -> dict:
    """After `files` changed on disk: reopen each one that is open in an app so it shows the new
    content; a file that no longer exists is closed in its app (without saving). A document with
    unsaved changes is never closed or reopened (that would lose work): it goes in "failed".
    -> {"reloaded": [{"app", "path"}], "closed": [{"app", "path"}],
        "failed": [{"app", "path", "reason"}], "skipped": [{"app", "reason"}]}"""
    out: dict = {"reloaded": [], "closed": [], "failed": [], "skipped": []}
    if not files:
        return out
    base, docs, out["skipped"] = _scan(root, list(files))
    if base is None:
        return out
    for app in APPS:
        todo = [d for d in docs if d["app"] == app]
        if not todo:
            continue
        by_app_path = {d["app_path"]: d["path"] for d in todo}
        items = [{"path": d["app_path"], "exists": (base / d["path"]).is_file()} for d in todo]
        try:
            answers = _timed(lambda app=app: _reload(app, items), WORK_SECONDS * max(1, len(items)) + ASK_SECONDS * 2 + _GRACE)
        except Exception as e:  # noqa: BLE001
            reason = _reason(app, e, WORK_SECONDS)
            out["failed"] += [{"app": app, "path": rel, "reason": f"{reason} {rel} wasn't reopened: close "
                               f"and reopen it in {LABELS[app]} to see the restored version."}
                              for rel in by_app_path.values()]
            continue
        for a in answers or []:
            rel = by_app_path.get(a.get("path")) if isinstance(a, dict) else None
            if rel is None:
                continue
            status = a.get("status")
            if status in ("reloaded", "closed"):
                out[status].append({"app": app, "path": rel})
            else:
                out["failed"].append({"app": app, "path": rel,
                                      "reason": _reload_reason(app, rel, a.get("why"), a.get("error"))})
    return out


# ------------------------------------------------------------------ 2B: a version before the AI's change
def _auto_file(root: Path) -> Path:
    return root / project.REPO_DIR / AUTO_FILE


def _auto_read(root: Path) -> dict:
    try:
        data = json.loads(_auto_file(root).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _auto_write(root: Path, key: str, files: list[str]) -> None:
    """Remember which files already had their automatic version for `key` (option@base version).
    Only the newest entry per option is kept."""
    option = key.rsplit("@", 1)[0]
    data = {k: v for k, v in _auto_read(root).items() if k.rsplit("@", 1)[0] != option}
    data[key] = sorted(set(files))
    tmp = _auto_file(root).with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, _auto_file(root))


def _is_auto(v: dict) -> bool:
    return v.get("message", "").strip() == AUTO_MESSAGE or v.get("author") == AUTO_AUTHOR


def _base_version(root: Path) -> str:
    """Short id of the last version on the current option that wasn't made automatically
    ("none" when there is none: no versions yet, or only automatic ones)."""
    for v in project.log(str(root), limit=1000):
        if not _is_auto(v):
            return v["short"]
    return "none"


def version_before_change(app: str) -> dict | None:
    """Called just before the AI changes the active document of `app` (2B).
    If that document's file is inside a project, and on disk it differs from the project's last
    version, and no automatic version was made for that file since the last version on the current
    option, save a version of just that file with message AUTO_MESSAGE (author "Claude (automatic)")
    and remember it (in the project's .archgit folder) so it happens once per file per version.
    Does not save the document in the app (what is on disk is what gets kept).
    -> None when nothing was needed (not in a project, unsaved new document, file unchanged, already
       done, app not reachable); else {"auto_version": short id, "file": relative path,
       "project": name}. Never raises: problems return None."""
    try:
        key = str(app).strip().lower()
        if key not in APPS:
            return None
        path = _timed(lambda: _active(key), ASK_SECONDS + _GRACE)
        if not path or not isinstance(path, str):
            return None
        p = _resolve(path)
        if p is None or not p.is_file():
            return None
        root_s = project.find_project(str(p))
        if root_s is None:
            return None
        root = Path(root_s).resolve()
        rel = _rel(root, str(p))
        if rel is None:
            return None
        st = project.status(str(root))
        if rel not in st["added"] and rel not in st["changed"]:
            return None  # same as the last version (or ignored): nothing to keep
        key = f"{st['branch']}@{_base_version(root)}"
        done = _auto_read(root).get(key, [])
        if rel in done:
            return None
        saved = project.commit(str(root), AUTO_MESSAGE, files=[rel], author=AUTO_AUTHOR)
        _auto_write(root, key, [*done, rel])
        return {"auto_version": saved["short"], "file": rel, "project": st["project"]}
    except Exception:  # noqa: BLE001 - versioning must never stop the user's work
        return None
