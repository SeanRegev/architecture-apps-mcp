"""AutoCAD for Mac: Claude connects by itself (nobody types claude). The AutoCAD side is the real
archapps_live.lsp, run by a tiny AutoLISP interpreter; the Mac side runs against a fake `open`."""
import os
import plistlib
import re
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from arch_apps_mcp import autocad, autocad_mac, installer, keeper, launcher, server  # noqa: E402
from arch_apps_mcp.core import safety, settings  # noqa: E402
from arch_apps_mcp.core.errors import BridgeError  # noqa: E402
from mini_lisp import Lisp, NoFunction, Str  # noqa: E402
from glow_util import replace_ensure_running  # noqa: E402

ADDONS = ROOT / "server" / "src" / "arch_apps_mcp" / "addons" / "autocad"
APP = "/Applications/Autodesk/AutoCAD 2026/AutoCAD 2026.app"


# ------------------------------------------------------------ the AutoCAD side
class Drawing(Lisp):
    """One open drawing. Like in AutoCAD, each has its own AutoLISP variables and functions."""

    def __init__(self, cad, name, dirty=False, cmdactive=4):  # 4: a script is running
        super().__init__(sysvars={"DWGNAME": Str(name), "DBMOD": int(dirty), "CMDACTIVE": cmdactive, "CMDECHO": 1,
                                  "DATE": 2461403.5, "CDATE": 20261228.143015, "MILLISECS": 1000})
        self.cad, self.name = cad, name

    def calls(self):
        def opened(path, mode): return open(path, mode, encoding="utf-8") if mode != "r" or Path(path).exists() else None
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


class FakeCAD:
    """AutoCAD with its open drawings (the last one is in front), running the files Claude installs."""

    def __init__(self, d, sup, drawings=("Plan.dwg",), holds=None, dirty=False, cmdactive=4):
        installer.write_autocad_files(sup)
        self.d, self.sup, self.dirty, self.cmdactive = d, sup, dirty, cmdactive
        self.project = sup.parent / "Project"        # where the drawings are
        self.project.mkdir(exist_ok=True)
        self.open, self.commands, self.loaded, self.script = [], [], [], None
        for name in drawings:
            self.open_drawing(name, holds, cmdactive=cmdactive)

    def findfile(self, name):
        """Like AutoCAD: a full path is just checked; a name alone is looked for in the start folder and
        next to the drawing first, and only then in Support."""
        found = (d / name for d in (self.project, self.sup))  # d / a full path is that path
        return next((Str(p) for p in found if p.exists()), None)

    def open_drawing(self, name, holds=None, **k):
        """Opens a drawing. holds: the script that was installed at that time (default: today's)."""
        dwg = Drawing(self, name, **k)
        self.open.append(dwg)
        dwg.run((self.sup / "acaddoc.lsp").read_text(encoding="utf-8") if holds is None else holds)
        if "s::startup" in dwg.fns:
            dwg.apply(dwg.fns["s::startup"], [])

    def open_helper(self):
        self.open_drawing(autocad_mac.HELPER, dirty=self.dirty)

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
        return [x.name for x in self.open]

    def steps(self):
        return [line.split(" ", 1)[1] for line in autocad_mac.knock_log(200)]

    def live(self):
        return (self.d / "live.txt").exists()


@pytest.fixture
def cad(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path / "Sean Regev" / "ArchApps")  # a space, as on many Macs
    sup = tmp_path / "Application Support"
    sup.mkdir()
    d = settings.home("autocad")
    (d / "knock.txt").write_text("1")
    return lambda drawings=("Plan.dwg",), **k: FakeCAD(d, sup, drawings, **k)


def old_script(folder) -> str:
    text = (ROOT / "tests" / "fixtures" / "archapps_live_0_7_5.lsp").read_text(encoding="utf-8")
    return text.replace("{DIR}", str(folder).replace("\\", "/") + "/")


@pytest.mark.parametrize("dirty", [False, True])
def test_helper_closes_and_claude_connects_in_the_users_drawing(cad, dirty):
    c = cad(["Site.dwg", "Plan.dwg"], dirty=dirty)
    c.open_helper()
    assert c.commands == [("_.SCRIPT", "archapps_knock.scr")]
    c.run_script()
    assert c.names() == ["Site.dwg", "Plan.dwg"] and c.live() and not (c.d / "knock.txt").exists()
    assert c.commands[-1] == ("_.SCRIPT", "archapps_live.scr") and not c.loaded   # already today's script
    assert c.steps() == ["helper opened", "closing helper", "connecting"]


def test_connects_in_a_drawing_opened_with_an_older_version(cad):
    c = cad(holds=old_script(settings.home("autocad")))
    assert "aa-connect" not in c.open[0].fns
    c.open_helper()
    c.run_script()
    assert c.names() == ["Plan.dwg"] and c.live() and c.loaded == [("Plan.dwg", "archapps_claude.lsp")]
    assert "s::startup" not in c.open[0].fns           # the user's own startup is never touched
    assert c.steps() == ["helper opened", "closing helper", "script loaded in drawing", "connecting"]
    (c.d / "live.txt").unlink()
    (c.d / "knock.txt").write_text("1")
    c.open_helper()
    c.run_script()
    assert c.live() and len(c.loaded) == 1             # it is loaded once


@pytest.mark.parametrize("holds", ["", '(setq *aa-dir* "/old/" *aa-version* "old") (defun aa-connect () (gone))'])
def test_connects_in_a_drawing_without_our_script_or_with_another_folder(cad, holds):
    c = cad(holds=holds)
    c.open_helper()
    c.run_script()
    assert c.live() and len(c.loaded) == 1


def test_the_users_own_startup_file_is_not_loaded_again(cad, tmp_path):
    mine = '(setq *mine* "yes")\n'
    (tmp_path / "Application Support" / "acaddoc.lsp").write_text(mine, encoding="utf-8")
    c = cad(holds="")
    c.open_helper()
    c.run_script()
    assert c.live() and "*mine*" not in c.open[0].vars
    assert (c.sup / "acaddoc.lsp").read_text(encoding="utf-8").startswith(mine)


def test_the_users_drawing_is_never_closed(cad):
    c = cad()
    c.open_helper()
    c.open.append(c.open.pop(0))                     # the user clicks back into their drawing meanwhile
    c.run_script()
    assert "Plan.dwg" in c.names() and ("_.CLOSE",) not in c.commands
    c.open_drawing("Other.dwg")                      # opening an ordinary drawing: no startup action
    assert "s::startup" not in c.open[-1].fns


@pytest.mark.parametrize("cmdactive", [5, 6])
def test_never_types_into_a_command_the_user_is_in(cad, cmdactive):
    c = cad(cmdactive=cmdactive)
    c.open_helper()
    c.run_script()
    assert not c.live() and (c.d / "knock-busy.txt").exists() and c.steps()[-1] == "user in a command"


def test_a_late_helper_only_closes_itself(cad):
    c = cad()
    (c.d / "knock.txt").unlink()                     # Claude gave up waiting
    c.open_helper()
    c.run_script()
    assert c.names() == ["Plan.dwg"] and not c.live()


def test_nothing_is_open_but_the_helper(cad):
    c = cad([])
    c.open_helper()
    c.open[0].run("(aa-connect)")
    assert not c.live() and c.steps()[-1] == "helper still open"     # never works in the helper itself
    c.run_script()
    assert c.names() == [] and not c.live()


OUR_FILES = ("archapps_claude.lsp", "archapps_knock.scr", "archapps_live.scr", "archapps_stop.scr")


@pytest.mark.parametrize("old", [False, True])
def test_a_file_with_our_name_next_to_the_drawing_never_runs(cad, old):
    c = cad(holds=old_script(settings.home("autocad")) if old else None)
    for name in OUR_FILES:
        (c.project / name).write_text("(setq *planted* 1)\n", encoding="utf-8")
    assert Path(c.findfile("archapps_live.scr")).parent == c.project   # by name alone it would be found
    c.open_helper()
    helper = c.open[-1]
    c.run_script()
    assert c.live() and len(c.loaded) == old
    c.open[-1].run('(aa-stop-now "x")')
    c.run_script()
    assert not c.live()                                                # our own stop script ran
    assert "*planted*" not in {**helper.vars, **c.open[-1].vars}


def test_our_files_are_named_with_the_full_folder_of_each_autocad(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    a, b = tmp_path / "AutoCAD 2025" / "Support", tmp_path / "AutoCAD 2026" / "Support"
    monkeypatch.setattr(installer, "_autocad_support_dirs", lambda: [a, b])
    versions = set()
    for d in (a, b):
        d.mkdir(parents=True)
        installer.write_autocad_files(d)
        assert {f.name for f in d.glob("archapps_*")} == set(OUR_FILES)
        texts = [f.read_text(encoding="utf-8") for f in d.iterdir()]
        assert not any("{SUPPORT}" in t or "{VERSION}" in t or "{DIR}" in t for t in texts)
        code = "\n".join(re.sub(r"^;;.*", "", t, flags=re.M) for t in texts)
        used = re.findall(r'"([^"]*)archapps_\w+\.(?:scr|lsp)"', code)
        assert len(used) == 7 and set(used) == {str(d).replace("\\", "/") + "/"}
        mine = set(re.findall(r'\*aa-version\* "(\w+)"', code))
        assert len(mine) == 1
        versions |= mine
    assert len(versions) == 2 and all(s["current"] for s in autocad_mac._setup_state())
    (b / "acaddoc.lsp").write_text((a / "acaddoc.lsp").read_text(encoding="utf-8"), encoding="utf-8")
    assert [s["current"] for s in autocad_mac._setup_state()] == [True, False]


def test_a_quote_in_a_folder_name_stays_inside_the_text():
    assert installer._lisp_folder(Path('/Users/a"b')) == '/Users/a\\"b/'


def test_script_lines_fit_the_command_line_and_leave_nothing_behind():
    sup = Path("/Users/a-rather-long-name/Library/Application Support/Autodesk/roaming/AutoCAD 2026/R25.1/enu/Support")
    for line in installer.autocad_files(sup)["archapps_knock.scr"].splitlines():
        assert len(line) < 250 and line.endswith("(princ))")        # a value could answer a user's command


# ------------------------------------------------------------ the Mac side
@pytest.fixture
def mac(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    sup = tmp_path / "Support"
    sup.mkdir()
    installer.write_autocad_files(sup)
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
    m = types.SimpleNamespace(d=d, sup=sup, opened=[], running=True, answers=True, cad=None, pgrep=None,
                              processes=[f"{APP}/Contents/MacOS/AutoCAD"])
    monkeypatch.setattr(launcher, "find", lambda app, version="": ["/Applications/Old.app", APP])

    def fake_run(cmd, **kw):
        if cmd[0] == "pgrep":
            hit = m.running and any(re.search(cmd[2], p) for p in m.processes)
            return types.SimpleNamespace(returncode=m.pgrep or (0 if hit else 1))
        assert cmd[0] == "open" and (d / "knock.txt").exists()
        m.opened.append(cmd)
        if m.cad:
            m.cad.open_helper()
            m.cad.run_script()
        elif m.answers:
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


def fails(match="type claude"):
    with pytest.raises(BridgeError, match=match):
        autocad_mac.ensure_live()


def test_after_two_failures_it_waits_a_minute_and_tries_again(mac):
    mac.answers = False
    for _ in range(3):
        fails()
    assert len(mac.opened) == autocad_mac.KNOCK_TRIES == 2 and not (mac.d / "knock.txt").exists()
    assert autocad.running()["note"] == autocad_mac.LIVE_HINT and not autocad_mac.can_knock()
    autocad_mac._knock["last"] -= autocad_mac.KNOCK_PAUSE
    fails()
    fails()
    assert len(mac.opened) == 3                      # one more try, then the next pause
    autocad_mac._knock["last"] -= autocad_mac.KNOCK_PAUSE
    mac.answers = True
    autocad_mac.ensure_live()
    assert len(mac.opened) == 4 and autocad_mac._knock["failed"] == 0


def test_checking_the_connection_ends_the_pause(mac):
    mac.answers = False
    fails()
    fails()
    mac.answers = True
    assert autocad.check_connection()["status"].startswith("Connected") and len(mac.opened) == 3


@pytest.mark.parametrize("answers,says", [(True, "Call the tool again"), (False, "type claude")])
def test_one_tool_call_opens_the_helper_once(mac, monkeypatch, answers, says):
    mac.answers = answers
    monkeypatch.setattr(server.mcp, "tool", lambda **k: lambda f: f)

    def body():
        for _ in range(3):
            try:
                autocad_mac.ensure_live()
            except BridgeError as e:
                last = e
            (mac.d / "live.txt").unlink(missing_ok=True)      # live mode ended in the middle of the call
        assert not autocad_mac.can_knock()
        raise last
    with pytest.raises(BridgeError, match=says):
        server.tool(body)()
    assert len(mac.opened) == 1 and autocad_mac.can_knock()   # the next call may


# ------------------------------------------------------------ both sides together
def test_python_and_autocad_connect_in_a_drawing_from_the_old_version(mac):
    mac.cad = FakeCAD(mac.d, mac.sup, holds=old_script(mac.d))
    autocad_mac.ensure_live()
    assert mac.cad.steps() == ["asked AutoCAD to open the helper", "helper opened", "closing helper",
                               "script loaded in drawing", "connecting", "connected"]
    assert autocad.check_connection()["connecting_stopped_at"] is None


def test_the_steps_survive_typing_claude(mac):
    mac.cad = FakeCAD(mac.d, mac.sup, [])            # nothing to connect to: only the helper was open
    fails()
    mac.cad.open_drawing("Secret villa.dwg")
    mac.cad.open[-1].run("(c:claude)")
    mac.cad.run_script()
    out = autocad.check_connection()
    assert out["status"].startswith("Connected") and "Maybe no drawing is open" in out["connecting_stopped_at"]
    assert out["connecting_steps"][-1].endswith("no answer after 0.5 s")
    text = (mac.d / "knock.log").read_text(encoding="utf-8")
    assert "Secret" not in text and "ArchApps" not in text and "/" not in text


def test_repaired_setup_connects_without_reopening_the_drawing(mac, monkeypatch):
    (mac.sup / "archapps_claude.lsp").unlink()
    setup = autocad_mac._setup_state()[0]
    assert setup["installed"] is False and setup["same_folder"] is True
    monkeypatch.setattr(installer, "install_autocad_mac", lambda: installer.write_autocad_files(mac.sup) and [])
    out = autocad.check_connection()
    assert out["status"].startswith("Connected") and out["tell_user"] is None and "problem" not in out
    assert autocad_mac._setup_state()[0]["current"] is True


@pytest.mark.parametrize("steps,says", [
    ([], None),
    (["asked"], "didn't open Claude's small helper drawing"),
    (["asked", "open failed"], "couldn't be asked"),
    (["asked", "helper opened"], "didn't start"),
    (["asked", "helper opened", "closing helper"], "Maybe no drawing is open"),
    (["asked", "helper opened", "closing helper", "helper still open"], "didn't close"),
    (["asked", "helper opened", "closing helper", "script loaded in drawing"], "didn't start there"),
    (["asked", "helper opened", "closing helper", "connecting"], "didn't answer after that"),
    (["asked", "helper opened", "closing helper", "user in a command", "busy"], "middle of a command"),
    (["asked", "helper opened", "part of the setup is missing"], "part of Claude's setup is missing"),
    (["asked", "no answer", "helper opened", "closing helper"], "after Claude had stopped waiting"),
    (["asked", "no answer", "can't tell"], "couldn't see whether AutoCAD is open"),
    (["asked", "no answer", "asked", "helper opened", "connecting", "connected"], None),
])
def test_says_in_plain_words_where_connecting_stopped(mac, steps, says):
    words = {"asked": autocad_mac.ASKED, "open failed": autocad_mac.OPEN_FAILED, "busy": autocad_mac.WAS_BUSY,
             "no answer": f"{autocad_mac.NO_ANSWER} 25 s", "can't tell": autocad_mac.CANT_TELL,
             "connected": autocad_mac.CONNECTED}
    for s in steps:
        autocad_mac._log_step(words.get(s, s))
    got = autocad_mac.stopped_at()
    assert got is None if says is None else says in got


def test_every_step_the_script_writes_is_explained():
    text = (ADDONS / "archapps_live.lsp").read_text(encoding="utf-8") + installer.LOADED_LINE
    assert set(re.findall(r'\(aa-step "([^"]+)"\)', text)) == set(autocad_mac.STOPPED_AFTER)


def test_the_step_log_stays_short(mac):
    (mac.d / "knock.log").write_text("".join(f"20261228.1 old {i}\n" for i in range(500)), encoding="utf-8")
    autocad_mac.ensure_live()
    lines = (mac.d / "knock.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) <= 202 and "old 499" in lines[-3]
    assert len(autocad.check_connection()["connecting_steps"]) == 12


# ------------------------------------------------------------ which AutoCAD is open
def test_only_the_main_program_counts(mac, tmp_path, monkeypatch):
    app = tmp_path / "AutoCAD 2026 (x64+).app"
    (app / "Contents").mkdir(parents=True)
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": "AutoCAD"}))
    monkeypatch.setattr(launcher, "find", lambda a, version="": [str(app)])
    main = f"{app}/Contents/MacOS/AutoCAD"
    for other in (f"{app}/Contents/MacOS/AutoCAD Helper --type=gpu", f"/bin/sh -c {main}", f"{main}Crash",
                  f"{app}/Contents/Helpers/Web.app/Contents/MacOS/Web {main}"):
        mac.processes = [other]
        assert autocad_mac.running_app() is None, other
    for line in (main, f"{main} -psn_0_1234", f"{main} /Users/a/Plan.dwg"):
        mac.processes = [line]
        assert autocad_mac.running_app() == str(app), line


def test_the_pattern_is_plain_for_macos():
    p = autocad_mac._process_pattern("/Applications/Autodesk/AutoCAD 2026/AutoCAD 2026.app")
    assert "\\ " not in p and p.startswith("^/Applications/Autodesk/AutoCAD 2026/AutoCAD 2026\\.app/")


@pytest.mark.parametrize("code", [2, 3])
def test_when_macos_cant_tell_it_never_says_closed_and_opens_nothing(mac, code):
    mac.pgrep = code
    fails()
    assert autocad.running()["note"] == autocad_mac.LIVE_HINT and not mac.opened
    out = autocad.check_connection()
    assert out["tell_user"] == autocad_mac.ASK_USER and "isn't open" not in str(out.get("problem"))
    assert "couldn't see whether" in out["connecting_stopped_at"] and not mac.opened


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
    assert autocad_mac._knock["failed"] == 0 and not list(mac.d.glob("knock*.txt"))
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


@pytest.mark.parametrize("code, sure", [(1, True), (0, False), (3, False)])
def test_an_autocad_outside_the_usual_folder_is_not_called_closed(monkeypatch, code, sure):
    monkeypatch.setattr(launcher, "find", lambda app, version="": [])
    monkeypatch.setattr(autocad_mac.subprocess, "run",
                        lambda cmd, **k: subprocess.CompletedProcess(cmd, code, "", ""))
    assert autocad_mac.look_for_app() == (None, sure)


def test_another_copy_outside_the_usual_folder_is_noticed(monkeypatch):
    """2025 sits in the usual folder and is closed; the 2026 the user works in is somewhere else."""
    monkeypatch.setattr(launcher, "find", lambda app, version="": [APP])
    elsewhere = r"AutoCAD [0-9]{4}\.app/Contents/MacOS"
    monkeypatch.setattr(autocad_mac.subprocess, "run",
                        lambda cmd, **k: subprocess.CompletedProcess(cmd, 0 if cmd[-1] == elsewhere else 1, "", ""))
    assert autocad_mac.look_for_app() == (None, False)
