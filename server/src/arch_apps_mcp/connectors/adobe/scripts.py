"""ExtendScript that all three Adobe apps share. What differs per app comes in as a Dialect."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from string import Template


@dataclass(frozen=True)
class Dialect:
    """How one app says the things that saving and reloading need. `d` is the document."""

    unsaved: str  # expression: does d have unsaved changes?
    quiet: str    # statements: no dialogs from here on
    loud: str     # statements: dialogs as they were
    close: str    # statement: close d without saving
    reopen: str   # statements: show the file at t.path again
    front: str    # statement: bring document x to the front


ACTIVE_PATH = "try{return app.activeDocument.fullName.fsName;}catch(e){return '';}"

_INFO = Template("""
var o={app:'$label',version:app.version,open_documents:app.documents.length};
if(!app.documents.length)return o;var d=app.activeDocument;\
var p='';try{p=d.fullName.fsName;}catch(e){p='(not saved yet)';}""")

_PATH_OF = "function __p(d){try{return d.fullName.fsName;}catch(e){return '';}}"

_LIST = Template(_PATH_OF + """
var a='';try{a=app.activeDocument.fullName.fsName;}catch(e){}
var o=[];for(var i=0;i<app.documents.length;i++){var d=app.documents[i],p=__p(d);if(!p)continue;
o.push({path:p,unsaved:!!($unsaved),active:p===a});}return o;""")

_SAVE = Template(_PATH_OF + """
var P=$paths,o=[];$quiet
try{for(var i=0;i<app.documents.length;i++){var d=app.documents[i],p=__p(d),hit=false;
for(var j=0;j<P.length;j++)if(P[j]===p)hit=true;if(!p||!hit)continue;
try{d.save();var q=__p(d);
if(q!==p)o.push({path:p,ok:false,error:'it was saved under another name: '+q});else o.push({path:p,ok:true});}
catch(e){o.push({path:p,ok:false,error:String(e)});}}}finally{$loud}
return o;""")

_RELOAD = Template(_PATH_OF + """
var T=$items,o=[],act='';try{act=app.activeDocument.fullName.fsName;}catch(e){}
$quiet
try{for(var j=0;j<T.length;j++){var t=T[j],d=null;
for(var i=0;i<app.documents.length;i++)if(__p(app.documents[i])===t.path){d=app.documents[i];break;}
if(d===null)continue;
if($unsaved){o.push({path:t.path,status:'failed',why:'unsaved'});continue;}
try{if(t.exists){$reopen o.push({path:t.path,status:'reloaded'});}
else{$close o.push({path:t.path,status:'closed'});}}
catch(e){o.push({path:t.path,status:'failed',error:String(e)});}}}finally{$loud}
try{if(act){for(var k=0;k<app.documents.length;k++){var x=app.documents[k];
if(__p(x)===act){$front break;}}}}catch(e){}
return o;""")


def info(label: str, details: str) -> str:
    """What every app tells about its active document (d, with path p), then the app's own `details`."""
    return _INFO.substitute(label=label) + details


def list_documents(dialect: Dialect) -> str:
    return _LIST.substitute(asdict(dialect))


def save_documents(dialect: Dialect, paths: list[str]) -> str:
    return _SAVE.substitute(asdict(dialect), paths=json.dumps(paths))


def reload_documents(dialect: Dialect, items: list[dict]) -> str:
    """items: [{"path", "exists"}]"""
    return _RELOAD.substitute(asdict(dialect), items=json.dumps(items))


def open_file(path: str) -> str:
    return f"app.open(new File({json.dumps(path)}));return app.activeDocument.name;"


def capture(template: Template, path: str, max_size: int, which: str) -> str:
    """An app's own picture script, writing a PNG of `which` page or artboard to `path`."""
    return "if(!app.documents.length) throw new Error('No document is open.');" + template.substitute(
        path=json.dumps(path), max=max_size, which=json.dumps(which))
