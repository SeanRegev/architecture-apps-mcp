"""Illustrator: pictures are taken of one artboard."""
from __future__ import annotations

from string import Template

from ...app_windows import ILLUSTRATOR
from ...core.programs import Program
from .base import AdobeConnector
from .scripts import Dialect

_INFO = """
var L=[],A=[];for(var i=0;i<d.layers.length;i++)L.push(d.layers[i].name);
for(var j=0;j<d.artboards.length;j++){var r=d.artboards[j].artboardRect;
A.push({name:d.artboards[j].name,width_pt:r[2]-r[0],height_pt:r[1]-r[3]});}
o.name=d.name;o.path=p;o.color_space=String(d.documentColorSpace);o.layers=L;o.artboards=A;
o.page_items=d.pageItems.length;return o;"""

_CAPTURE = Template("""
var d=app.activeDocument, f=new File($path), MAX=$max, which=$which;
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
return {document:d.name, artboard:d.artboards[idx].name, artboard_number:idx+1, of:d.artboards.length};""")


class IllustratorConnector(AdobeConnector):
    name = "illustrator"
    label = ILLUSTRATOR.label
    program = Program(
        windows=(r"{pf}\Adobe\Adobe Illustrator *\Support Files\Contents\Windows\Illustrator.exe",),
        mac=("/Applications/Adobe Illustrator */Adobe Illustrator*.app",),
        start_seconds=90,
        windows_exe=ILLUSTRATOR.exe,
        mac_window_names=ILLUSTRATOR.mac,
    )
    progid = "Illustrator.Application"
    bundle = "com.adobe.illustrator"
    dialect = Dialect(
        unsaved="!d.saved",
        quiet=("var __k=app.userInteractionLevel;"
               "app.userInteractionLevel=UserInteractionLevel.DONTDISPLAYALERTS;"),
        loud="app.userInteractionLevel=__k;",
        close="d.close(SaveOptions.DONOTSAVECHANGES);",
        reopen="d.close(SaveOptions.DONOTSAVECHANGES);app.open(new File(t.path));",
        front="x.activate();",
    )
    info_details = _INFO
    capture_script = _CAPTURE
