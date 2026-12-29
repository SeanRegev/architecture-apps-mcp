"""InDesign: pictures are taken of one page, and scripts are started with DoScript."""
from __future__ import annotations

from string import Template
from typing import Any

from ...app_windows import INDESIGN
from ...core.programs import Program
from .base import AdobeConnector
from .scripts import Dialect

_JAVASCRIPT = 1246973031  # ScriptLanguage.JAVASCRIPT; without it DoScript expects VBScript

_INFO = """
var L=[];for(var i=0;i<d.layers.length;i++)L.push(d.layers[i].name);
var dp=d.documentPreferences;o.name=d.name;o.path=p;o.pages=d.pages.length;
o.page_width=String(dp.pageWidth);o.page_height=String(dp.pageHeight);
o.facing_pages=dp.facingPages;o.layers=L;o.links=d.links.length;o.stories=d.stories.length;return o;"""

_CAPTURE = Template("""
var d=app.activeDocument, f=new File($path), MAX=$max, which=$which, pg;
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
  p.pngExportRange=keep.r; p.pageString=keep.s; p.exportResolution=keep.res; p.antiAlias=keep.a;
  p.transparentBackground=keep.t;
}
return {document:d.name, page:pg.name, of:d.pages.length};""")


class InDesignConnector(AdobeConnector):
    name = "indesign"
    label = INDESIGN.label
    program = Program(
        windows=(r"{pf}\Adobe\Adobe InDesign *\InDesign.exe",),
        mac=("/Applications/Adobe InDesign */Adobe InDesign*.app",),
        start_seconds=90,
        windows_exe=INDESIGN.exe,
        mac_window_names=INDESIGN.mac,
    )
    progid = "InDesign.Application"
    bundle = "com.adobe.InDesign"
    mac_verb = "do script js language javascript"
    dialect = Dialect(
        unsaved="d.modified",
        quiet=("var __k=app.scriptPreferences.userInteractionLevel;"
               "app.scriptPreferences.userInteractionLevel=UserInteractionLevels.NEVER_INTERACT;"),
        loud="app.scriptPreferences.userInteractionLevel=__k;",
        close="d.close(SaveOptions.NO);",
        reopen="d.close(SaveOptions.NO);app.open(new File(t.path));",
        front="app.activeDocument=x;",
    )
    info_details = _INFO
    capture_script = _CAPTURE

    def run_com(self, app: Any, script: str) -> str:
        return app.DoScript(script, _JAVASCRIPT)
