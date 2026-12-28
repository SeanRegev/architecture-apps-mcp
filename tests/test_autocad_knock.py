"""AutoCAD for Mac: Claude connects by itself (nobody types claude). The AutoCAD side is the real
archapps_live.lsp, run by a tiny AutoLISP interpreter; the Mac side runs against a fake `open`."""
import os
import re
import sys
import threading
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import autocad, autocad_mac, installer, keeper, launcher, server  # noqa: E402
from arch_apps_mcp.core import safety, settings  # noqa: E402
from arch_apps_mcp.core.errors import BridgeError  # noqa: E402
from glow_util import replace_ensure_running  # noqa: E402

ADDONS = ROOT / "server" / "src" / "arch_apps_mcp" / "addons" / "autocad"
APP = "/Applications/Autodesk/AutoCAD 2026/AutoCAD 2026.app"


# ------------------------------------------------------------ the AutoCAD side
class Str(str):
    """A text in AutoLISP code (a plain str is a symbol)."""


def read_lisp(code: str) -> list:
    tokens = re.findall(r';[^\n]*|"(?:\\.|[^"\\])*"|[()\']|[^\s()\'";]+', code)
    tokens = [t for t in tokens if not t.startswith(";")]
    pos = 0

    def one():
        nonlocal pos
        t = tokens[pos]
        pos += 1
        if t == "(":
            out = []
            while tokens[pos] != ")":
                out.append(one())
            pos += 1
            return out
        if t == "'":
            return ["quote", one()]
        if t[0] == '"':
            return Str(t[1:-1])
        try:
            return float(t)
        except ValueError:
            return t.lower()

    forms = []
    while pos < len(tokens):
        forms.append(one())
    return forms


class FakeCAD:
    """Drawings, and the commands the connecting code uses."""

    def __init__(self, drawings, knocked=True, dirty=False, cmdactive=4):  # 4: a script is running
        self.cmdactive = float(cmdactive)
        self.open, self.files = list(drawings), {"knock.txt"} if knocked else set()
        self.dirty, self.commands, self.claude_in, self.fns = dirty, [], [], {}

    def load(self):
        """AutoCAD loads acaddoc.lsp into the drawing that was just opened."""
        self.fns = {}
        self.vars = {"t": True, "nil": None}
        for form in read_lisp((ADDONS / "archapps_live.lsp").read_text(encoding="utf-8")):
            self.eval(form)
        self.vars["*aa-dir*"] = ""
        del self.fns["c:claude"], self.fns["aa-log"], self.fns["aa-write"]    # stand-ins in eval

    def eval(self, x):
        if isinstance(x, (Str, float)):
            return x
        if isinstance(x, str):
            return self.vars.get(x)
        op, args = x[0], x[1:]
        if op in ("defun", "defun-q"):
            self.fns[args[0]] = args[2:]
            return args[0]
        if op == "if":
            return self.eval(args[1]) if self.eval(args[0]) else (self.eval(args[2]) if len(args) > 2 else None)
        if op == "and":
            return all(self.eval(a) for a in args) or None
        if op == "setq":
            for k, v in zip(args[::2], args[1::2]):
                self.vars[k] = self.eval(v)
            return self.vars[args[-2]]
        if op == "c:claude":
            return self.claude_in.append(self.open[-1])
        if op == "aa-log":
            return None
        if op in self.fns:
            return self.body(self.fns[op])
        vals = [self.eval(a) for a in args]
        return {
            "progn": lambda: vals[-1], "not": lambda: not vals[0] or None, "=": lambda: vals[0] == vals[1] or None,
            "/=": lambda: vals[0] != vals[1] or None, "strcat": lambda: Str("".join(vals)),
            "logand": lambda: float(int(vals[0]) & int(vals[1])), "aa-write": lambda: self.files.add(vals[0]),
            "strcase": lambda: Str(vals[0].upper()), "princ": lambda: None,
            "findfile": lambda: vals[0] if vals[0] in self.files or vals[0].endswith(".scr") else None,
            "vl-file-delete": lambda: self.files.discard(vals[0]),
            "getvar": lambda: {"DWGNAME": Str(self.open[-1]), "DBMOD": 1.0 if self.dirty else 0.0,
                                "CMDACTIVE": self.cmdactive}[vals[0]],
            "command": lambda: self.command(*vals),
        }[op]()

    def body(self, forms):
        out = None
        for f in forms:
            out = self.eval(f)
        return out

    def command(self, *c):
        self.commands.append(c)
        if c[0] == "_.QSAVE":
            self.dirty = False
        if c[0] == "_.CLOSE":
            assert not self.dirty, "AutoCAD would ask about saving"
            self.open.pop()

    def open_helper(self):
        self.open.append(autocad_mac.HELPER)
        self.load()
        if "s::startup" in self.fns:
            self.body(self.fns["s::startup"])

    def run_script(self):
        for line in (ADDONS / "archapps_knock.scr").read_text().splitlines():
            for form in read_lisp(line):
                self.eval(form)


@pytest.mark.parametrize("dirty", [False, True])
def test_helper_closes_and_claude_connects_in_the_users_drawing(dirty):
    cad = FakeCAD(["Site.dwg", "Plan.dwg"], dirty=dirty)
    cad.open_helper()
    assert cad.commands == [("_.SCRIPT", "archapps_knock.scr")]
    cad.run_script()
    assert cad.open == ["Site.dwg", "Plan.dwg"] and cad.claude_in == ["Plan.dwg"]
    assert "knock.txt" not in cad.files


def test_the_users_drawing_is_never_closed():
    cad = FakeCAD(["Plan.dwg"])
    cad.open_helper()
    cad.open.append(cad.open.pop(0))                 # the user clicks back into their drawing meanwhile
    cad.run_script()
    assert "Plan.dwg" in cad.open and ("_.CLOSE",) not in cad.commands
    cad.load()                                       # opening an ordinary drawing: no startup action
    assert "s::startup" not in cad.fns


@pytest.mark.parametrize("cmdactive", [5, 6])
def test_never_types_into_a_command_the_user_is_in(cmdactive):
    cad = FakeCAD(["Plan.dwg"], cmdactive=cmdactive)
    cad.open_helper()
    cad.run_script()
    assert cad.claude_in == [] and cad.files == {"knock-busy.txt"}


def test_a_late_helper_does_nothing():
    cad = FakeCAD(["Plan.dwg"], knocked=False)       # Claude gave up waiting
    cad.open_helper()
    cad.run_script()
    assert cad.commands == [("_.CLOSE",)] and cad.claude_in == []


def test_nothing_is_open_but_the_helper():
    cad = FakeCAD([])
    cad.open_helper()
    cad.eval(["aa-connect"])
    assert cad.claude_in == []                       # never works in the helper itself


# ------------------------------------------------------------ the Mac side
@pytest.fixture
def mac(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    sup = tmp_path / "Support"
    sup.mkdir()
    (sup / "acaddoc.lsp").write_text(installer.autocad_block(), encoding="utf-8")
    (sup / "archapps_live.scr").write_text("x")
    monkeypatch.setattr(installer, "_autocad_support_dirs", lambda: [sup])
    monkeypatch.setattr(autocad, "IS_WIN", False)
    replace_ensure_running(monkeypatch, lambda: False)
    monkeypatch.setattr(autocad_mac, "KNOCK_WAIT", 0.5)
    monkeypatch.setattr(autocad_mac, "_knock", {"failed": 0})
    monkeypatch.setattr(autocad_mac, "_keep", {"thread": None, "last_step": 0.0, "last_check": None})
    monkeypatch.setattr(autocad_mac, "_start_keepalive", lambda: None)
    for v in ("ARCH_APPS_AUTOCAD_IDLE_SECONDS", "ARCH_APPS_HOST", "ARCH_APPS_KEEPALIVE_MAX"):
        monkeypatch.delenv(v, raising=False)
    d = settings.home("autocad")
    (d / autocad_mac.HELPER).write_text("dwg")
    m = types.SimpleNamespace(d=d, opened=[], running=True, answers=True)
    monkeypatch.setattr(launcher, "find", lambda app, version="": ["/Applications/Old.app", APP])

    def fake_run(cmd, **kw):
        if cmd[0] == "pgrep":
            return types.SimpleNamespace(returncode=0 if m.running and "2026" in cmd[2] else 1)
        assert cmd[0] == "open" and (d / "knock.txt").exists()
        m.opened.append(cmd)
        if m.answers:
            (d / "live.txt").write_text("2 1")
            (d / "stopped.txt").unlink(missing_ok=True)
        return types.SimpleNamespace(returncode=0)

    monkeypatch.setattr(autocad_mac.subprocess, "run", fake_run)
    return m


def test_connects_by_itself(mac):
    assert autocad.running() == {"connected": False, "mode": "Mac: ready", "note": autocad_mac.READY}
    assert not mac.opened                            # only looking never opens anything
    autocad_mac.ensure_live()
    assert mac.opened == [["open", "-a", APP, str(mac.d / autocad_mac.HELPER)]]     # the version that is open
    assert not (mac.d / "knock.txt").exists() and autocad_mac.knock_works()
    autocad_mac.ensure_live()
    assert len(mac.opened) == 1
    (mac.d / "live.txt").unlink()
    assert autocad.running()["connected"] is True    # proven on this computer


def test_autocad_comes_back_sooner_once_claude_can_return_by_itself(mac, monkeypatch):
    assert (autocad_mac.idle_seconds(), autocad_mac.keepalive_max()) == (600, 7200)
    autocad_mac.ensure_live()
    monkeypatch.setenv("ARCH_APPS_AUTOCAD_IDLE_SECONDS", "600")         # what the extension always sends
    assert (autocad_mac.idle_seconds(), autocad_mac.keepalive_max()) == (60, 120)
    monkeypatch.setenv("ARCH_APPS_AUTOCAD_IDLE_SECONDS", "900")         # the user's own choice
    assert autocad_mac.idle_seconds() == 900


@pytest.mark.parametrize("why", autocad_mac.USER_STOPS)
def test_never_takes_autocad_back_from_the_user(mac, why):
    (mac.d / "stopped.txt").write_text(why)
    with pytest.raises(BridgeError, match="took AutoCAD back"):
        autocad_mac.ensure_live()
    assert not mac.opened and autocad.check_connection()["tell_user"] is None and not mac.opened
    old = time.time() - 60
    os.utime(mac.d / "stopped.txt", (old, old))      # later, when they ask to go on
    autocad_mac.ensure_live()
    assert mac.opened


def test_falls_back_to_the_one_line_and_stops_trying(mac):
    mac.answers = False
    for _ in range(3):
        with pytest.raises(BridgeError, match="type claude"):
            autocad_mac.ensure_live()
    assert len(mac.opened) == autocad_mac.KNOCK_TRIES and not (mac.d / "knock.txt").exists()
    assert autocad.running()["note"] == autocad_mac.LIVE_HINT


def test_busy_with_a_command_asks_for_esc_and_is_not_a_failure(mac, monkeypatch):
    mac.answers = False
    real = autocad_mac.subprocess.run

    def busy(cmd, **kw):
        if cmd[0] == "open":
            (mac.d / "knock-busy.txt").write_text("1")
        return real(cmd, **kw)
    monkeypatch.setattr(autocad_mac.subprocess, "run", busy)
    with pytest.raises(BridgeError, match="press Esc"):
        autocad_mac.ensure_live()
    assert autocad_mac._knock["failed"] == 0 and not list(mac.d.glob("knock*"))
    assert "press Esc" in autocad.check_connection()["tell_user"]


def test_autocad_closed(mac):
    mac.running = False
    with pytest.raises(BridgeError, match="isn't open"):
        autocad_mac.ensure_live()
    assert autocad.running()["note"] == autocad_mac.NOT_OPEN and not mac.opened


def test_two_calls_at_once_open_one_helper(mac):
    ts = [threading.Thread(target=autocad_mac.ensure_live) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(mac.opened) == 1


def test_a_broken_open_is_a_failed_try(mac, monkeypatch):
    def boom(*a, **k):
        raise OSError("no")
    monkeypatch.setattr(autocad_mac.subprocess, "run", boom)
    assert autocad_mac.running_app() is None and autocad_mac.knock(APP) is False


def test_check_connection_connects(mac):
    mac.running = False
    assert autocad.check_connection()["next"] == autocad_mac.NOT_OPEN
    mac.running, mac.answers = True, False
    assert autocad.check_connection()["tell_user"] == autocad_mac.ASK_USER
    autocad_mac._knock["failed"] = 9
    mac.answers = True
    out = autocad.check_connection()
    assert out["status"].startswith("Connected") and out["tell_user"] is None


def test_the_app_connects_autocad_by_itself(mac, monkeypatch):
    monkeypatch.setattr(installer, "install_all", lambda: [])
    monkeypatch.setattr(keeper, "_process_open", lambda app: True)
    assert keeper.connect("autocad", 1)["state"] == "connected" and len(mac.opened) == 1
    (mac.d / "live.txt").unlink()
    mac.answers = False
    assert keeper.connect("autocad", 0)["state"] == "needs_you"


def test_helper_drawing_is_a_copy_of_autocads_own_template(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.setattr(installer, "_user_home", lambda: tmp_path)
    assert installer.install_helper_drawing() is None or sys.platform == "darwin"
    t = tmp_path / "Library" / "Application Support" / "Autodesk" / "roaming"
    for ver, name in (("AutoCAD 2026", "acadiso.dwt"), ("AutoCAD 2024", "acad.dwt"), ("AutoCAD 2024", "acadiso.dwt")):
        f = t / ver / "Template" / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f"{ver} {name}")
        f.chmod(0o444)
    made = installer.install_helper_drawing()
    assert made.name == autocad_mac.HELPER and made.read_text() == "AutoCAD 2024 acadiso.dwt"
    assert os.access(made, os.W_OK) and installer.install_helper_drawing() == made


# ------------------------------------------------------------ what the architect is asked
def test_guides_never_send_the_user_to_a_technical_step():
    for g in (ROOT / "server" / "src" / "arch_apps_mcp" / "guides").glob("*.md"):
        text = g.read_text(encoding="utf-8")
        assert "RunPythonScript" not in text and "arch_apps_rhino_bridge.py" not in text, g.name
    assert "ARCH_APPS" not in server.rhino_open.__doc__


def test_look_only_message_is_plain(monkeypatch):
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError, match="Look only is switched on") as e:
        safety.guard("rhino", "x", False)
    assert "ARCH_APPS" not in str(e.value)
