# -*- coding: utf-8 -*-
"""ArchApps bridge for Rhino (Windows and Mac, Rhino 7 and 8).

What it does: lets Claude read and edit the open Rhino document through the
architecture-apps plugin. It listens only on this computer (127.0.0.1) and
never deletes anything by itself.

Starts by itself: the ArchApps Rhino plugin runs this file when Rhino opens.
Connect:          type  ArchApps     in Rhino (safe to repeat: it never switches off).
Switch off:       type  ArchAppsOff  in Rhino.
By hand:          RunPythonScript and choose this file. Needed once at most: it also adds the
                  plugin to Rhino, so from then on Rhino connects by itself.
"""
import json
import os
import socket
import sys
import tempfile
import threading
import time
import traceback

import Rhino
import System
import rhinoscriptsyntax as rs
import scriptcontext as sc

try:
    import Queue as queue  # IronPython 2.7
except ImportError:
    import queue
try:
    from StringIO import StringIO
except ImportError:
    from io import StringIO

PORT = int(os.environ.get("ARCH_APPS_RHINO_PORT", "47820"))
KEY = "arch_apps_bridge"
PLUGIN_ID = "2f7c5a1e-8b3d-4e6a-9c41-5d2e8f0a7b13"
HOME = os.environ.get("ARCH_APPS_HOME") or os.path.join(os.path.expanduser("~"), "ArchApps")
PING_WAIT = 1.5  # seconds a ping waits for Rhino before it answers "busy"
PY2 = sys.version_info[0] == 2


def safe(v, depth=0):
    """Turn any value into something JSON can carry."""
    if v is None or isinstance(v, (bool, int, float)):
        return v
    if PY2 and isinstance(v, (str, unicode, long)):  # noqa: F821
        return v
    if isinstance(v, str):
        return v
    if depth > 6:
        return str(v)
    if isinstance(v, dict):
        return dict((str(k), safe(x, depth + 1)) for k, x in v.items())
    if isinstance(v, (list, tuple, set)):
        return [safe(x, depth + 1) for x in v]
    return str(v)


def op_ping(doc, req):
    return {"rhino_version": str(Rhino.RhinoApp.Version),
            "document": (doc.Name or "(untitled)") if doc else None}


def op_info(doc, req):
    return {
        "name": doc.Name or "(untitled)",
        "path": doc.Path or "(not saved yet)",
        "units": str(doc.ModelUnitSystem),
        "objects": doc.Objects.Count,
        "layers": len([l for l in doc.Layers if not l.IsDeleted]),
        "tolerance": doc.ModelAbsoluteTolerance,
        "rhino_version": str(Rhino.RhinoApp.Version),
    }


def op_layers(doc, req):
    out = []
    for l in doc.Layers:
        if l.IsDeleted:
            continue
        objs = doc.Objects.FindByLayer(l)
        c = l.Color
        out.append({
            "name": l.FullPath,
            "color": "#%02x%02x%02x" % (c.R, c.G, c.B),
            "visible": bool(l.IsVisible),
            "locked": bool(l.IsLocked),
            "objects": len(objs) if objs else 0,
        })
    return {"layers": out}


def make_show(doc):
    def show(pause=0.25):
        """Repaint the viewport now, so the user sees each part appear (live drawing)."""
        doc.Views.Redraw()
        end = time.time() + max(0.0, float(pause))
        while True:
            Rhino.RhinoApp.Wait()
            if time.time() >= end:
                break
            time.sleep(0.02)
    return show


def layer_counts(doc):
    """Objects per layer, to report what a script changed."""
    counts = {}
    for o in doc.Objects:
        try:
            name = doc.Layers[o.Attributes.LayerIndex].FullPath
        except Exception:
            name = "?"
        counts[name] = counts.get(name, 0) + 1
    return counts


def diff_counts(before, after):
    out = {}
    for k in set(before) | set(after):
        d = after.get(k, 0) - before.get(k, 0)
        if d:
            out[k] = d
    return out


def op_python(doc, req):
    ns = {"Rhino": Rhino, "rs": rs, "sc": sc, "doc": doc, "System": System, "result": None,
          "show": make_show(doc)}
    sc.doc = doc
    layers_before = set(l.FullPath for l in doc.Layers if not l.IsDeleted)
    before = layer_counts(doc)
    buf = StringIO()
    old = sys.stdout
    undo = doc.BeginUndoRecord("Claude")
    sys.stdout = buf
    try:
        exec(compile(req["code"], "<claude>", "exec"), ns)
    finally:
        sys.stdout = old
        if undo:
            doc.EndUndoRecord(undo)
        doc.Views.Redraw()
    after = layer_counts(doc)
    changes = {
        "objects_before": sum(before.values()),
        "objects_after": sum(after.values()),
        "objects_by_layer": diff_counts(before, after),
        "new_layers": sorted(set(l.FullPath for l in doc.Layers if not l.IsDeleted) - layers_before),
    }
    return {"result": safe(ns.get("result")), "output": buf.getvalue()[-8000:], "changes": changes}


def op_command(doc, req):
    Rhino.RhinoApp.ClearCommandHistoryWindow()
    ok = Rhino.RhinoApp.RunScript(req["command"], False)
    return {"ran": bool(ok), "history": Rhino.RhinoApp.CommandHistoryWindowText[-4000:]}


def op_capture(doc, req):
    view = doc.Views.ActiveView
    if req.get("zoom_extents"):
        view.ActiveViewport.ZoomExtents()
    doc.Views.Redraw()
    Rhino.RhinoApp.Wait()
    size = System.Drawing.Size(int(req.get("width", 1400)), int(req.get("height", 900)))
    bmp = view.CaptureToBitmap(size)
    path = os.path.join(tempfile.gettempdir(), "arch_apps_rhino_view_%d.png" % int(time.time() * 1000))
    bmp.Save(path, System.Drawing.Imaging.ImageFormat.Png)
    return {"path": path, "view": view.ActiveViewport.Name}


def op_open(doc, req):
    path = req["path"]
    if doc is None:  # commands don't run without a file, so ask Rhino itself to open it
        if not path.lower().endswith(".3dm"):
            raise Exception("No file is open in Rhino. Open a Rhino file first, then bring this one in.")
        Rhino.RhinoDoc.Open(path)
        ok = Rhino.RhinoDoc.ActiveDoc is not None
    elif path.lower().endswith(".3dm"):
        ok = Rhino.RhinoApp.RunScript('_-Open "%s" _Enter' % path, False)
    else:
        ok = Rhino.RhinoApp.RunScript('_-Import "%s" _Enter' % path, False)
    return {"ok": bool(ok), "path": path}


OPS = {"ping": op_ping, "info": op_info, "layers": op_layers, "python": op_python,
       "command": op_command, "capture": op_capture, "open": op_open}


DROPPED = "Rhino was busy and did not get to the request in time. It was dropped; nothing was changed."
STILL_WORKING = ("Rhino started the request but is still working on it, and it may still finish. Do not "
                 "send it again: look at the model first to see whether the change was made.")


class Job(object):
    """One request. It either starts in time or is dropped for good: once Claude has been told it
    didn't run, it must never run later (Claude may have sent it again)."""

    def __init__(self, req):
        self.req = req
        self.box = {}
        self.done = threading.Event()
        self.lock = threading.Lock()
        self.started = False
        self.dropped = False
        self.start_by = float(req.get("start_by") or 0)

    def wait_seconds(self):
        left = max(0.0, self.start_by - time.time()) if self.start_by else 600.0
        return min(left, float(self.req.get("wait", left)))

    def start(self):
        """Main thread: True if the job may run now."""
        with self.lock:
            if self.start_by and time.time() > self.start_by:
                self.dropped = True
            self.started = not self.dropped
            return self.started

    def give_up(self):
        """Listener thread: stop waiting, and say what happened to the job."""
        with self.lock:
            if self.done.is_set():
                return self.box
            if not self.started:
                self.dropped = True
            return {"ok": False, "error": STILL_WORKING if self.started else DROPPED}


class Bridge(object):
    def __init__(self):
        self.jobs = queue.Queue()
        self.alive = True
        self.busy = False
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name == "nt":  # on Windows REUSEADDR would let two Rhino windows share the port
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.port = PORT
        self.sock.bind(("127.0.0.1", self.port))
        self.sock.listen(5)
        self.idle = self.on_idle
        Rhino.RhinoApp.Idle += self.idle
        self.listener = threading.Thread(target=self.serve)
        self.listener.daemon = True
        self.listener.start()

    def serve(self):
        while self.alive:
            try:
                conn, _ = self.sock.accept()
            except Exception:
                break
            t = threading.Thread(target=self.handle, args=(conn,))
            t.daemon = True
            t.start()

    def handle(self, conn):
        try:
            data = b""
            while not data.endswith(b"\n"):
                chunk = conn.recv(65536)
                if not chunk:
                    break
                data += chunk
            req = json.loads(data.decode("utf-8"))
            job = Job(req)
            ping = req.get("op") == "ping"
            self.jobs.put(job)
            self.wake()
            if job.done.wait(min(PING_WAIT, job.wait_seconds()) if ping else job.wait_seconds()):
                box = job.box
            else:
                box = job.give_up()
                if ping:  # connected, but the user is in the middle of a command or a dialog is open
                    box = {"ok": True, "data": {"rhino_version": str(Rhino.RhinoApp.Version), "busy": True}}
            conn.sendall(json.dumps(box).encode("utf-8") + b"\n")
        except Exception:
            try:
                conn.sendall(json.dumps({"ok": False, "error": traceback.format_exc()}).encode("utf-8") + b"\n")
            except Exception:
                pass
        finally:
            conn.close()

    def wake(self):
        """Ask Rhino's main thread to look at the jobs now. Idle alone isn't enough: it may not come
        while Rhino is in the background, which it is whenever the user is typing to Claude."""
        try:
            Rhino.RhinoApp.InvokeOnUiThread(System.Action(self.on_wake))
        except Exception:
            pass  # Idle still picks the job up

    def on_wake(self):
        try:
            if Rhino.Commands.Command.InCommand():
                return  # never touch the model in the middle of the user's command; Idle comes after it
        except Exception:
            return
        self.on_idle(None, None)

    def on_idle(self, sender, e):
        # Runs on Rhino's main thread, which is the only safe place to touch the document.
        # show() lets Rhino process events, which can fire Idle again: never run two jobs at once.
        if self.busy:
            return
        self.busy = True
        try:
            self._drain()
        finally:
            self.busy = False

    def _drain(self):
        while not self.jobs.empty():
            job = self.jobs.get()
            req, box = job.req, job.box
            if not job.start():
                box["ok"] = False
                box["error"] = DROPPED
                job.done.set()
                continue
            try:
                doc = Rhino.RhinoDoc.ActiveDoc
                if doc is None and req.get("op") not in ("ping", "open"):
                    raise Exception("No file is open in Rhino. Ask the user to open one, or open it with open_app.")
                box["data"] = OPS[req.get("op")](doc, req)
                box["ok"] = True
            except Exception:
                box["ok"] = False
                box["error"] = traceback.format_exc()
            job.done.set()

    def stop(self):
        self.alive = False
        Rhino.RhinoApp.Idle -= self.idle
        try:  # wake the waiting listener so the port is released straight away
            socket.create_connection(("127.0.0.1", self.port), 1).close()
            self.listener.join(2)  # while it is still listening, the port can't be used again
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass


def add_plugin():
    """Started by hand because Rhino didn't load the plugin: add it to Rhino, which remembers it."""
    try:
        if Rhino.PlugIns.PlugIn.Find(System.Guid(PLUGIN_ID)) is not None:
            return False
        with open(os.path.join(HOME, "rhino", "plugin.json")) as f:
            path = json.load(f).get(str(Rhino.RhinoApp.ExeVersion))
        if not path or not os.path.exists(path):
            return False
        Rhino.PlugIns.PlugIn.LoadPlugIn(path)
        return Rhino.PlugIns.PlugIn.Find(System.Guid(PLUGIN_ID)) is not None
    except Exception:
        return False


def start():
    """Connect. Safe to repeat: when it is already connected nothing changes."""
    old = sc.sticky.get(KEY)
    if old and old.alive:
        print("Claude is already connected to this Rhino.")
        return
    try:
        sc.sticky[KEY] = Bridge()
    except Exception as ex:
        print("ArchApps could not connect. Is another Rhino window open? Close it, then type ArchApps. (%s)" % ex)
        return
    print("ArchApps bridge is running. Claude can now work with this Rhino.")
    if add_plugin():
        print("From now on Rhino connects to Claude by itself.")


if __name__ == "__main__":
    start()
