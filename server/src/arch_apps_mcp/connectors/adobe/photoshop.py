"""Photoshop: pictures are taken of a small copy of the image, which is closed again."""
from __future__ import annotations

from string import Template

from ...app_windows import PHOTOSHOP
from ...core.programs import Program
from .base import AdobeConnector
from .scripts import Dialect

_INFO = """
var L=[];for(var i=0;i<d.layers.length;i++)L.push(d.layers[i].name);
o.name=d.name;o.path=p;o.width_px=d.width.as('px');o.height_px=d.height.as('px');
o.resolution_dpi=d.resolution;o.color_mode=String(d.mode);o.top_level_layers=L;return o;"""

_CAPTURE = Template("""
var d=app.activeDocument, f=new File($path), MAX=$max;
var keep=app.preferences.rulerUnits; app.preferences.rulerUnits=Units.PIXELS;
var dup=d.duplicate('archapps-preview', true), w, h;
try {
  w=dup.width.as('px'); h=dup.height.as('px'); var m=Math.max(w,h);
  if (dup.mode!=DocumentMode.RGB) dup.changeMode(ChangeMode.RGB);
  if (dup.bitsPerChannel!=BitsPerChannelType.EIGHT) dup.bitsPerChannel=BitsPerChannelType.EIGHT;
  if (m>MAX) dup.resizeImage(UnitValue(Math.round(w*MAX/m),'px'), UnitValue(Math.round(h*MAX/m),'px'),
    dup.resolution, ResampleMethod.BICUBIC);
  dup.saveAs(f, new PNGSaveOptions(), true);
} finally {
  dup.close(SaveOptions.DONOTSAVECHANGES); app.activeDocument=d; app.preferences.rulerUnits=keep;
}
return {document:d.name, full_size_px:[w,h]};""")


class PhotoshopConnector(AdobeConnector):
    name = "photoshop"
    label = PHOTOSHOP.label
    program = Program(
        windows=(r"{pf}\Adobe\Adobe Photoshop *\Photoshop.exe",),
        mac=("/Applications/Adobe Photoshop */Adobe Photoshop*.app",),
        start_seconds=90,
        windows_exe=PHOTOSHOP.exe,
        mac_window_names=PHOTOSHOP.mac,
    )
    progid = "Photoshop.Application"
    bundle = "com.adobe.Photoshop"
    dialect = Dialect(
        unsaved="!d.saved",
        quiet="var __k=app.displayDialogs;app.displayDialogs=DialogModes.NO;",
        loud="app.displayDialogs=__k;",
        close="d.close(SaveOptions.DONOTSAVECHANGES);",
        reopen=("try{app.activeDocument=d;d.revert();}catch(e){d.close(SaveOptions.DONOTSAVECHANGES);"
                "app.open(new File(t.path));}"),
        front="app.activeDocument=x;",
    )
    info_details = _INFO
    capture_script = _CAPTURE
