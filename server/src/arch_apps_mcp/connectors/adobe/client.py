"""How the Adobe apps are reached: ExtendScript (JavaScript) in the open app, through COM on Windows
and AppleScript (osascript) on a Mac. No add-in is needed inside the apps."""
from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from ...core.errors import BridgeError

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
    """Make `code` the body of a function whose result or error comes back as JSON text."""
    return (
        JSX_PRELUDE
        + "(function(){try{var __r=(function(){\n"
        + code
        + "\n})();return __s({ok:true,result:__r});}"
        "catch(e){return __s({ok:false,error:String(e),line:(e&&e.line)||null});}})();"
    )


def read_answer(label: str, raw: Any) -> Any:
    """The value a wrapped script returned, or its error in words the user can act on."""
    try:
        answer = json.loads(raw)
    except (TypeError, ValueError) as e:
        raise BridgeError(f"Unexpected answer from {label}: {str(raw)[:300]}") from e
    if not answer.get("ok"):
        line = f" (line {answer['line']})" if answer.get("line") else ""
        raise BridgeError(f"{label} script error{line}: {answer.get('error')}")
    return answer.get("result")


# ------------------------------------------------------------------ Windows
def attach(progid: str) -> Any:
    """The COM object of the app that is open now."""
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    try:
        return win32com.client.GetActiveObject(progid)
    except Exception:  # noqa: BLE001 - it runs but isn't listed as active: attach the other way
        return win32com.client.Dispatch(progid)


# ------------------------------------------------------------------ Mac
def is_running_on_mac(bundle: str) -> bool:
    """Ask macOS, not the app: this never opens it."""
    try:
        out = subprocess.run(["osascript", "-e", f'application id "{bundle}" is running'],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return out.strip() == "true"


def run_on_mac(label: str, bundle: str, verb: str, script: str, timeout: float) -> str:
    """Run a script through a temporary file, so its length and quotes never matter to AppleScript."""
    with tempfile.NamedTemporaryFile("w", suffix=".jsx", delete=False, encoding="utf-8") as f:
        f.write(script)
        path = f.name
    try:
        done = subprocess.run(_osascript(bundle, verb, path, timeout),
                              capture_output=True, text=True, timeout=timeout + 10)
    finally:
        Path(path).unlink(missing_ok=True)
    if done.returncode != 0:
        raise _mac_error(label, done.stderr.strip())
    return done.stdout.strip()


def _osascript(bundle: str, verb: str, path: str, timeout: float) -> list[str]:
    lines = [
        f'set js to read (POSIX file "{path}") as «class utf8»',
        f"with timeout of {int(timeout)} seconds",
        f'tell application id "{bundle}"',
        verb,
        "end tell",
        "end timeout",
    ]
    return ["osascript", *(arg for line in lines for arg in ("-e", line))]


def _mac_error(label: str, problem: str) -> BridgeError:
    if "-1743" in problem or "not authorized" in problem.lower():
        return BridgeError(
            f"macOS blocked Claude from controlling {label}. Ask the user to allow it in "
            "System Settings > Privacy & Security > Automation, then try again."
        )
    return BridgeError(f"{label} reported an error: {problem}")
