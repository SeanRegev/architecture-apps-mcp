"""Illustrator, InDesign and Photoshop bridge.

Runs ExtendScript (JavaScript) in the open app: through COM on Windows and
through AppleScript (osascript) on Mac. No add-in is needed inside the apps.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .core.errors import BridgeError

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

APPS = {
    "illustrator": {
        "label": "Illustrator",
        "progid": "Illustrator.Application",
        "exe": "Illustrator.exe",
        "bundle": "com.adobe.illustrator",
        "verb": "do javascript js",
    },
    "photoshop": {
        "label": "Photoshop",
        "progid": "Photoshop.Application",
        "exe": "Photoshop.exe",
        "bundle": "com.adobe.Photoshop",
        "verb": "do javascript js",
    },
    "indesign": {
        "label": "InDesign",
        "progid": "InDesign.Application",
        "exe": "InDesign.exe",
        "bundle": "com.adobe.InDesign",
        "verb": "do script js language javascript",
    },
}

# ExtendScript has no JSON object, so results are serialised by this small helper.
JSX_PRELUDE = r"""
function __q(s){var o='"';for(var i=0;i<s.length;i++){var c=s.charCodeAt(i),ch=s.charAt(i);
if(ch==='"')o+='\\"';else if(ch==='\\')o+='\\\\';else if(c<32||c>126){var h=c.toString(16);
while(h.length<4)h='0'+h;o+='\\u'+h;}else o+=ch;}return o+'"';}
function __s(v,d){d=d||0;if(v===null||v===undefined)return 'null';var t=typeof v;
if(t==='number')return isFinite(v)?String(v):'null';if(t==='boolean')return String(v);
if(t==='string')return __q(v);if(d>6)return __q(String(v));
try{if(v instanceof Array){var a=[];for(var i=0;i<v.length;i++)a.push(__s(v[i],d+1));
return '['+a.join(',')+']';}
if(t==='object'&&v.constructor===Object){var p=[];for(var k in v){
if(v.hasOwnProperty(k))p.push(__q(k)+':'+__s(v[k],d+1));}return '{'+p.join(',')+'}';}
}catch(e){}return __q(String(v));}
"""


def wrap(code: str) -> str:
    return (
        JSX_PRELUDE
        + "(function(){try{var __r=(function(){\n"
        + code
        + "\n})();return __s({ok:true,result:__r});}"
        "catch(e){return __s({ok:false,error:String(e),line:(e&&e.line)||null});}})();"
    )


def _spec(app: str) -> dict:
    key = app.strip().lower()
    if key not in APPS:
        raise BridgeError("app must be one of: illustrator, indesign, photoshop")
    return APPS[key]


def _not_open(spec: dict) -> BridgeError:
    return BridgeError(f"{spec['label']} isn't open. Ask the user to open it (with their file) and try again.")


def is_running(app: str) -> bool:
    spec = _spec(app)
    try:
        if IS_WIN:
            out = subprocess.run(
                ["tasklist", "/FI", f"IMAGENAME eq {spec['exe']}", "/NH"],
                capture_output=True, text=True, timeout=10,
            ).stdout
            return spec["exe"].lower() in out.lower()
        if IS_MAC:
            out = subprocess.run(
                ["osascript", "-e", f'application id "{spec["bundle"]}" is running'],
                capture_output=True, text=True, timeout=10,
            ).stdout
            return out.strip() == "true"
    except (OSError, subprocess.SubprocessError):
        pass
    return False


def _run_windows(spec: dict, script: str) -> str:
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    try:
        com = win32com.client.GetActiveObject(spec["progid"])
    except Exception:
        com = win32com.client.Dispatch(spec["progid"])  # app is running; attach to it
    if spec["label"] == "InDesign":
        return com.DoScript(script, 1246973031)  # 1246973031 = ScriptLanguage.JAVASCRIPT
    return com.DoJavaScript(script)


def _run_mac(spec: dict, script: str, timeout: float) -> str:
    with tempfile.NamedTemporaryFile("w", suffix=".jsx", delete=False, encoding="utf-8") as f:
        f.write(script)
        path = f.name
    try:
        lines = [
            f'set js to read (POSIX file "{path}") as «class utf8»',
            f"with timeout of {int(timeout)} seconds",
            f'tell application id "{spec["bundle"]}"',
            spec["verb"],
            "end tell",
            "end timeout",
        ]
        args = ["osascript"]
        for line in lines:
            args += ["-e", line]
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout + 10)
        if r.returncode != 0:
            err = r.stderr.strip()
            if "-1743" in err or "not authorized" in err.lower():
                raise BridgeError(
                    f"macOS blocked Claude from controlling {spec['label']}. Ask the user to allow it in "
                    "System Settings > Privacy & Security > Automation, then try again."
                )
            raise BridgeError(f"{spec['label']} reported an error: {err}")
        return r.stdout.strip()
    finally:
        Path(path).unlink(missing_ok=True)


def run_jsx(app: str, code: str, timeout: float = 120):
    spec = _spec(app)
    if not (IS_WIN or IS_MAC):
        raise BridgeError("Adobe apps only run on Windows and Mac.")
    if not is_running(app):
        raise _not_open(spec)
    script = wrap(code)
    from . import glow
    try:
        with glow.working(app.strip().lower()):  # the blue frame shows around the app while Claude works
            raw = _run_windows(spec, script) if IS_WIN else _run_mac(spec, script, timeout)
    except BridgeError:
        raise
    except subprocess.TimeoutExpired:
        raise BridgeError(f"{spec['label']} didn't finish in time. It may be showing a dialog; ask the user to check.")
    except Exception as e:
        raise BridgeError(f"{spec['label']} didn't accept the script: {e}")
    try:
        resp = json.loads(raw)
    except (TypeError, ValueError):
        raise BridgeError(f"Unexpected answer from {spec['label']}: {str(raw)[:300]}")
    if not resp.get("ok"):
        line = f" (line {resp['line']})" if resp.get("line") else ""
        raise BridgeError(f"{spec['label']} script error{line}: {resp.get('error')}")
    return resp.get("result")


_PATH = "var p='';try{p=d.fullName.fsName;}catch(e){p='(not saved yet)';}"

INFO_JSX = {
    "photoshop": """
var o={app:'Photoshop',version:app.version,open_documents:app.documents.length};
if(!app.documents.length)return o;var d=app.activeDocument;"""
    + _PATH
    + """
var L=[];for(var i=0;i<d.layers.length;i++)L.push(d.layers[i].name);
o.name=d.name;o.path=p;o.width_px=d.width.as('px');o.height_px=d.height.as('px');
o.resolution_dpi=d.resolution;o.color_mode=String(d.mode);o.top_level_layers=L;return o;""",
    "illustrator": """
var o={app:'Illustrator',version:app.version,open_documents:app.documents.length};
if(!app.documents.length)return o;var d=app.activeDocument;"""
    + _PATH
    + """
var L=[],A=[];for(var i=0;i<d.layers.length;i++)L.push(d.layers[i].name);
for(var j=0;j<d.artboards.length;j++){var r=d.artboards[j].artboardRect;
A.push({name:d.artboards[j].name,width_pt:r[2]-r[0],height_pt:r[1]-r[3]});}
o.name=d.name;o.path=p;o.color_space=String(d.documentColorSpace);o.layers=L;o.artboards=A;
o.page_items=d.pageItems.length;return o;""",
    "indesign": """
var o={app:'InDesign',version:app.version,open_documents:app.documents.length};
if(!app.documents.length)return o;var d=app.activeDocument;"""
    + _PATH
    + """
var L=[];for(var i=0;i<d.layers.length;i++)L.push(d.layers[i].name);
var dp=d.documentPreferences;o.name=d.name;o.path=p;o.pages=d.pages.length;
o.page_width=String(dp.pageWidth);o.page_height=String(dp.pageHeight);
o.facing_pages=dp.facingPages;o.layers=L;o.links=d.links.length;o.stories=d.stories.length;return o;""",
}


def info(app: str):
    return run_jsx(app, INFO_JSX[app.strip().lower()], timeout=30)


def open_file(app: str, path: str):
    p = Path(path).expanduser()
    if not p.is_file():
        raise BridgeError(f"File not found: {p}")
    return run_jsx(app, f"app.open(new File({json.dumps(str(p))}));return app.activeDocument.name;")


CAPTURE_JSX = {
    "photoshop": """
var d=app.activeDocument, f=new File(%(path)s), MAX=%(max)d;
var keep=app.preferences.rulerUnits; app.preferences.rulerUnits=Units.PIXELS;
var dup=d.duplicate('archapps-preview', true), w, h;
try {
  w=dup.width.as('px'); h=dup.height.as('px'); var m=Math.max(w,h);
  if (dup.mode!=DocumentMode.RGB) dup.changeMode(ChangeMode.RGB);
  if (dup.bitsPerChannel!=BitsPerChannelType.EIGHT) dup.bitsPerChannel=BitsPerChannelType.EIGHT;
  if (m>MAX) dup.resizeImage(UnitValue(Math.round(w*MAX/m),'px'), UnitValue(Math.round(h*MAX/m),'px'), dup.resolution, ResampleMethod.BICUBIC);
  dup.saveAs(f, new PNGSaveOptions(), true);
} finally {
  dup.close(SaveOptions.DONOTSAVECHANGES); app.activeDocument=d; app.preferences.rulerUnits=keep;
}
return {document:d.name, full_size_px:[w,h]};""",
    "illustrator": """
var d=app.activeDocument, f=new File(%(path)s), MAX=%(max)d, which=%(which)s;
var keep=d.artboards.getActiveArtboardIndex(), idx=keep;
if (which!=='') {
  idx=-1;
  for (var i=0;i<d.artboards.length;i++) if (d.artboards[i].name===which || String(i+1)===which) idx=i;
  if (idx<0) throw new Error('No artboard named '+which);
}
d.artboards.setActiveArtboardIndex(idx);
var r=d.artboards[idx].artboardRect, w=r[2]-r[0], h=r[1]-r[3];
var s=Math.max(5, Math.min(400, MAX/Math.max(w,h)*100));
var o=new ExportOptionsPNG24(); o.artBoardClipping=true; o.horizontalScale=s; o.verticalScale=s;
o.antiAliasing=true; o.transparency=false;
try { d.exportFile(f, ExportType.PNG24, o); } finally { d.artboards.setActiveArtboardIndex(keep); }
return {document:d.name, artboard:d.artboards[idx].name, artboard_number:idx+1, of:d.artboards.length};""",
    "indesign": """
var d=app.activeDocument, f=new File(%(path)s), MAX=%(max)d, which=%(which)s, pg;
if (which!=='') { pg=d.pages.itemByName(which); if (!pg.isValid) throw new Error('No page named '+which); }
else { try { pg=app.activeWindow.activePage; } catch(e) { pg=d.pages[0]; } }
var su=app.scriptPreferences.measurementUnit; app.scriptPreferences.measurementUnit=MeasurementUnits.INCHES;
var b=pg.bounds; app.scriptPreferences.measurementUnit=su;
var inches=Math.max(b[3]-b[1], b[2]-b[0]), res=Math.max(36, Math.min(300, Math.round(MAX/inches)));
var p=app.pngExportPreferences;
var keep={r:p.pngExportRange, s:p.pageString, res:p.exportResolution, a:p.antiAlias, t:p.transparentBackground};
try {
  p.pngExportRange=PNGExportRangeEnum.EXPORT_RANGE; p.pageString='+'+(pg.documentOffset+1);
  p.exportResolution=res; p.antiAlias=true; p.transparentBackground=false;
  d.exportFile(ExportFormat.PNG_FORMAT, f, false);
} finally {
  p.pngExportRange=keep.r; p.pageString=keep.s; p.exportResolution=keep.res; p.antiAlias=keep.a; p.transparentBackground=keep.t;
}
return {document:d.name, page:pg.name, of:d.pages.length};""",
}


def capture(app: str, which: str = "", max_size: int = 1600) -> tuple[bytes, dict]:
    """Picture of the open document: Photoshop image, Illustrator artboard, InDesign page."""
    key = _spec(app) and app.strip().lower()
    path = str(Path(tempfile.gettempdir()) / f"archapps-{key}-{int(time.time() * 1000)}.png").replace("\\", "/")
    code = CAPTURE_JSX[key] % {"path": json.dumps(path), "max": int(max_size), "which": json.dumps(str(which))}
    info = run_jsx(app, "if(!app.documents.length) throw new Error('No document is open.');" + code, timeout=120)
    from .core.files import take_image
    return take_image(path), info


def running() -> dict:
    return {k: {"connected": is_running(k)} for k in APPS}
