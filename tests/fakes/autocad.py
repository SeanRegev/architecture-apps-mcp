"""Stand-ins for AutoCAD: its COM objects (Windows), the live loop and the programs of a Mac, and drawings
that run the real archapps_live.lsp in a tiny AutoLISP interpreter."""
import re
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

from glow_util import replace_ensure_running
from mini_lisp import Lisp, NoFunction, Str

from arch_apps_mcp.connectors.autocad import setup
from arch_apps_mcp.connectors.autocad.mac import folder, knock_log, live
from arch_apps_mcp.core import programs, settings, system

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
APP = "/Applications/Autodesk/AutoCAD 2026/AutoCAD 2026.app"
OLD_APP = "/Applications/Autodesk/AutoCAD 2025/AutoCAD 2025.app"
SETTINGS = ("ARCH_APPS_READ_ONLY", "ARCH_APPS_AUTOCAD_IDLE_SECONDS", "ARCH_APPS_HOST", "ARCH_APPS_KEEPALIVE_MAX")


def fresh_computer(monkeypatch, tmp_path, kind: str) -> None:
    """An empty ArchApps folder and no settings on a "win" or "mac" computer; no blue frame."""
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.setattr(system, "name", lambda: kind)
    replace_ensure_running(monkeypatch, lambda: False)
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)


# ------------------------------------------------------------------ Windows: COM
BUSY = -2147418111  # "call rejected": AutoCAD is busy for a moment


class ComError(Exception):
    def __init__(self, hresult):
        super().__init__(hresult)
        self.hresult = hresult


class Items(list):
    """A COM collection."""

    @property
    def Count(self):
        return len(self)

    def Item(self, i):
        return self[i]


class Drawings(Items):
    def __init__(self, app):
        super().__init__()
        self.app = app

    def Open(self, path):
        self.app.opened.append(path)
        return self.app.add(path, front=True)


def ns(**kw):
    return types.SimpleNamespace(**kw)


class ComDrawing:
    def __init__(self, app, path, saved=True, read_only=False):
        self.app, self.FullName, self.Saved, self.ReadOnly = app, path, saved, read_only
        self.Name = re.split(r"[\\/]", path)[-1] or "Drawing1.dwg"
        self.fail_save = self.fail_close = None
        self.Layers = Items([
            ns(Name="0", color=7, LayerOn=True, Freeze=False, Lock=False, Linetype="Continuous"),
            ns(Name="A-WALL", color=1, LayerOn=True, Freeze=False, Lock=True, Linetype="Continuous")])
        self.Layouts = Items([ns(Name="Model"), ns(Name="A3")])
        self.ModelSpace = Items([ns(Layer="A-WALL", ObjectName="AcDbLine"),
                                 ns(Layer="A-WALL", ObjectName="AcDbLine"),
                                 ns(Layer="0", ObjectName="AcDbCircle")])
        self.Blocks = Items([1, 2, 3])
        self.units = 5
        self.sent: list[str] = []
        self.busy_times = 0          # how many calls are rejected before AutoCAD answers
        self.lisp_answer = "42"      # what the next (load "...") writes back; None = never answers

    def GetVariable(self, name):
        return {"INSUNITS": self.units}[name]

    def Save(self):
        if self.fail_save:
            raise self.fail_save
        self.Saved = True

    def Close(self, save):
        assert save is False
        if self.fail_close:
            raise self.fail_close
        self.app.Documents.remove(self)
        if self.app.front is self:
            self.app.front = next(iter(self.app.Documents), None)

    def SendCommand(self, text):
        if self.busy_times:
            self.busy_times -= 1
            raise ComError(BUSY)
        self.sent.append(text)
        loaded = re.match(r'\(load "(.+)"\) $', text)
        if loaded and self.lisp_answer is None:
            return
        self.ModelSpace.append(ns(Layer="0", ObjectName="AcDbLine"))
        if loaded:
            code = Path(loaded.group(1)).read_text(encoding="utf-8-sig")
            picture = re.search(r'"_\.PNGOUT" "(.+?)"', code)
            if picture:
                Path(picture.group(1)).write_bytes(b"\x89PNG fake")
            answer = re.search(r'\(open "(.+?)" "w"\)', code).group(1)
            Path(answer).write_text(self.lisp_answer, encoding="utf-8")


class ComAutocad:
    """The AutoCAD.Application object. `is_open` False: nobody answers."""

    def __init__(self, monkeypatch):
        self.is_open, self.Version = True, "25.0s (LMS Tech)"
        self.Documents, self.front, self.opened = Drawings(self), None, []
        client = types.ModuleType("win32com.client")
        client.GetActiveObject = self._get_active
        win32com = types.ModuleType("win32com")
        win32com.client = client
        pythoncom = types.ModuleType("pythoncom")
        pythoncom.CoInitialize = lambda: None
        for name, module in (("win32com", win32com), ("win32com.client", client), ("pythoncom", pythoncom)):
            monkeypatch.setitem(sys.modules, name, module)

    def _get_active(self, progid):
        assert progid == "AutoCAD.Application"
        if not self.is_open:
            raise ComError(-2147221021)  # "operation unavailable": AutoCAD isn't running
        return self

    def add(self, path, front=False, **kw):
        drawing = ComDrawing(self, str(path), **kw)
        self.Documents.append(drawing)
        if front or self.front is None:
            self.front = drawing
        return drawing

    @property
    def ActiveDocument(self):
        if self.front is None:
            raise ComError(-1)
        return self.front

    @ActiveDocument.setter
    def ActiveDocument(self, drawing):
        self.front = drawing


# ------------------------------------------------------------------ Mac: the live loop
def patiently(fn):
    """Windows briefly locks a file the test is writing at the same moment: try again."""
    for _ in range(50):
        try:
            return fn()
        except PermissionError:
            time.sleep(0.02)
    return fn()


class LiveLoop:
    """Live mode in the drawing `path`, the way archapps_live.lsp runs it, with controllable timing."""

    def __init__(self, path="/Users/s/Plan.dwg", dbmod=0, titled=1, slow=0.0):
        self.folder = folder.create()
        self.prefix, _, self.name = path.rpartition("/")
        self.dbmod, self.titled, self.slow = dbmod, titled, slow
        self.qsave_works, self.entities, self.jobs, self.on = True, 10, [], True
        self.write("live.txt", "2 46000.5")
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def write(self, name, text):
        patiently(lambda: (self.folder / name).write_text(text, encoding="utf-8"))

    def _loop(self):
        last = None
        while self.on:
            if (self.folder / "stop.txt").exists():
                why = patiently(lambda: (self.folder / "stop.txt").read_text().strip())
                self.write("stopped.txt", {"claude": "Claude finished"}.get(why, why))
                for name in ("stop.txt", "live.txt"):
                    patiently(lambda name=name: (self.folder / name).unlink(missing_ok=True))
                self.on = False
                return
            self.write("live.txt", "2 46000.5")
            job = patiently(self._pending)
            if job and job != last:
                last = job
                self._run(job)
            time.sleep(0.03)

    def _pending(self):
        pending = self.folder / "pending.txt"
        return pending.read_text().strip() if pending.exists() else None

    def _run(self, job):
        self.write(f"job-{job}.busy", "1")
        code = (self.folder / f"job-{job}.lsp").read_text(encoding="utf-8")
        self.jobs.append(code)
        time.sleep(self.slow)            # a long job: no heartbeat meanwhile
        self.write(f"job-{job}.tmp", self._answer(code))
        patiently(lambda: (self.folder / f"job-{job}.tmp").replace(self.folder / f"job-{job}.result.txt"))

    def _answer(self, code):
        if "boom" in code:
            return "ERROR: bad argument type: numberp: nil"
        before = self.entities
        result = self._result(code)
        return f"({result} ({before} 12) ({self.entities} 12))"

    def _result(self, code):
        if "INSUNITS" in code:
            return f'("{self.name}" "{self.prefix}/" 5 "Model" 12 10 {self.dbmod} ("Layout1"))'
        if "DWGTITLED" in code:
            return f'("{self.prefix}/" "{self.name}" {self.dbmod} {self.titled})'
        if "QSAVE" in code:
            if f'"{self.prefix}/{self.name}"' not in code:
                return "-1"
            self.dbmod = 0 if self.qsave_works else self.dbmod
            return str(self.dbmod)
        if "tblnext" in code:
            return '(("0" 7 1 0 0 "Continuous") ("A-WALL-EXT" 7 0 1 1 "Continuous"))'
        if "ssget" in code:
            return '(10 10 (("LINE" . 8) ("ARC" . 2)) (("A-WALL-EXT" . 10)))'
        self.entities += "_.LINE" in code
        return "T"

    def stop(self):
        self.on = False
        self.thread.join(2)


# ------------------------------------------------------------------ Mac: drawings with the real AutoLISP
class Drawing(Lisp):
    """One open drawing. Like in AutoCAD, each has its own AutoLISP variables and functions."""

    def __init__(self, cad, name, dirty=False, cmdactive=4):  # 4: a script is running
        super().__init__(sysvars={"DWGNAME": Str(name), "DBMOD": int(dirty), "CMDACTIVE": cmdactive, "CMDECHO": 1,
                                  "DATE": 2461403.5, "CDATE": 20261228.143015, "MILLISECS": 1000})
        self.cad, self.name = cad, name

    def calls(self):
        def opened(path, mode):
            return open(path, mode, encoding="utf-8") if mode != "r" or Path(path).exists() else None

        return {**super().calls(),
                "findfile": self.cad.findfile, "load": self.load, "open": opened, "close": lambda f: f.close(),
                "read-line": lambda f: Str(f.readline().rstrip("\n")) or None, "redraw": lambda: None,
                "princ": lambda text=None, f=None: f.write(text) and None if f else None,
                "vl-file-delete": lambda p: Path(p).unlink(missing_ok=True)}

    def load(self, path, onfailure=None):
        self.cad.loaded.append((self.name, Path(path).name))
        return self.run(Path(path).read_text(encoding="utf-8"))

    def command(self, *c):
        self.cad.commands.append((c[0], Path(c[1]).name) if len(c) > 1 else c)
        if c[0] == "_.SCRIPT":
            self.cad.script = Path(c[1])
        elif c[0] == "_.QSAVE":
            self.sysvars["DBMOD"] = 0
        elif c[0] == "_.CLOSE":
            assert self.sysvars["DBMOD"] == 0, "AutoCAD would ask about saving"
            self.cad.open.remove(self)


class Cad:
    """AutoCAD with its open drawings (the last one is in front), running the files Claude installs."""

    def __init__(self, support, drawings=("Plan.dwg",), holds=None, dirty=False, cmdactive=4):
        setup.write_files(support)
        self.support, self.dirty, self.cmdactive = support, dirty, cmdactive
        self.project = support.parent / "Project"        # where the drawings are
        self.project.mkdir(exist_ok=True)
        self.open, self.commands, self.loaded, self.script = [], [], [], None
        for name in drawings:
            self.open_drawing(name, holds, cmdactive=cmdactive)

    def findfile(self, name):
        """Like AutoCAD: a full path is just checked; a name alone is looked for in the start folder and
        next to the drawing first, and only then in Support."""
        found = (d / name for d in (self.project, self.support))  # d / a full path is that path
        return next((Str(p) for p in found if p.exists()), None)

    def open_drawing(self, name, holds=None, **k):
        """Opens a drawing. holds: the script that was installed at that time (default: today's)."""
        drawing = Drawing(self, name, **k)
        self.open.append(drawing)
        startup = self.support / "acaddoc.lsp"
        drawing.run(startup.read_text(encoding="utf-8") if holds is None else holds)
        if "s::startup" in drawing.fns:
            drawing.apply(drawing.fns["s::startup"], [])

    def open_helper(self):
        self.open_drawing(folder.HELPER, dirty=self.dirty)

    def run_script(self):
        """Each line goes to the drawing in front; an error, or no drawing at all, ends the script."""
        while self.script:
            script, self.script = self.script, None
            for line in script.read_text(encoding="utf-8").splitlines():
                if self.script or not self.open or not line.startswith("("):
                    break  # another script took over, nothing is open, or the live loop waits (DELAY)
                try:
                    self.open[-1].run(line)
                except NoFunction:
                    return

    def names(self):
        return [d.name for d in self.open]

    def steps(self):
        return [line.split(" ", 1)[1] for line in knock_log.tail(200)]


def old_script() -> str:
    """What a drawing holds that was opened with version 0.7.5."""
    text = (FIXTURES / "archapps_live_0_7_5.lsp").read_text(encoding="utf-8")
    return text.replace("{DIR}", str(folder.create()).replace("\\", "/") + "/")


# ------------------------------------------------------------------ Mac: the programs Claude starts
class Mac:
    """Every program Claude starts on this Mac is written down in `ran`; none of them is really started."""

    def __init__(self, monkeypatch, copies=(APP,)):
        self.ran: list[list[str]] = []
        self.processes = [f"{copies[-1]}/Contents/MacOS/AutoCAD"] if copies else []
        self.copies = list(copies)   # installed, newest first
        self.pgrep: int | None = None  # its exit code, when it doesn't tell the truth
        self.answers = True          # AutoCAD lets Claude in when it opens the helper drawing
        self.user_in_command = False
        self.screen_allowed = True
        self.cad: Cad | None = None  # run the real AutoLISP instead of just answering
        monkeypatch.setattr(programs, "find_installed", self._find)
        monkeypatch.setattr(subprocess, "run", self._run)
        monkeypatch.setattr(subprocess, "Popen", lambda cmd, *a, **k: self.ran.append([str(c) for c in cmd]))

    @property
    def opened(self) -> list[list[str]]:
        """The calls that bring AutoCAD to the front."""
        return [c for c in self.ran if c[0] not in ("pgrep", "ps", "screencapture", "osacompile")]

    def _find(self, program, version=""):
        return [c for c in self.copies if version in c]

    def _run(self, cmd, **kw):
        cmd = [str(c) for c in cmd]
        self.ran.append(cmd)
        done = getattr(self, "_" + cmd[0])(cmd)
        return subprocess.CompletedProcess(cmd, done or 0, "", "")

    def _pgrep(self, cmd):
        if self.pgrep is not None:
            return self.pgrep
        return 0 if any(re.search(cmd[2], p) for p in self.processes) else 1

    def _open(self, cmd):
        if cmd[-1] != str(folder.path(folder.HELPER)):
            return
        assert folder.path("knock.txt").exists()
        if self.user_in_command:
            folder.path("knock-busy.txt").write_text("1")
        elif self.cad:
            self.cad.open_helper()
            self.cad.run_script()
        elif self.answers:
            folder.path("live.txt").write_text(f"{live.LIVE_VERSION} 1")
            folder.path("stopped.txt").unlink(missing_ok=True)

    def _screencapture(self, cmd):
        if not self.screen_allowed:
            return 1
        Path(cmd[-1]).write_bytes(b"\x89PNG-acad")

    def _osacompile(self, cmd):
        Path(cmd[cmd.index("-o") + 1]).mkdir(parents=True, exist_ok=True)


def set_up(tmp_path, monkeypatch) -> Path:
    """One AutoCAD Support folder with Claude's part in it, and the helper drawing."""
    support = tmp_path / "AutoCAD 2026" / "Support"
    support.mkdir(parents=True)
    setup.write_files(support)
    monkeypatch.setattr(setup, "support_folders", lambda: [support])
    (folder.create() / folder.HELPER).write_text("dwg")
    return support
