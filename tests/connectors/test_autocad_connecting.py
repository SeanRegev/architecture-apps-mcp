"""AutoCAD for Mac: Claude connects by itself (nobody types claude), and says why when it can't. The
AutoCAD side is the real archapps_live.lsp in a tiny AutoLISP interpreter; the Mac side is a fake `open`."""
import os
import plistlib
import re
import threading
import time
from pathlib import Path

import pytest
from fakes.autocad import APP, Cad, Mac, fresh_computer, old_script, set_up

from arch_apps_mcp.connectors import addons
from arch_apps_mcp.connectors.autocad import AutocadConnector, setup
from arch_apps_mcp.connectors.autocad.mac import app as mac_app
from arch_apps_mcp.connectors.autocad.mac import connecting, folder, knock_log, live, messages
from arch_apps_mcp.core import settings
from arch_apps_mcp.core.errors import BridgeError


@pytest.fixture(autouse=True)
def on_a_mac(tmp_path, monkeypatch):
    fresh_computer(monkeypatch, tmp_path, "mac")
    monkeypatch.setattr(connecting, "KNOCK_WAIT", 0.5)


# ------------------------------------------------------------------ the AutoCAD side
@pytest.fixture
def cad(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path / "Sean Regev" / "ArchApps")  # a space, as on many Macs
    support = tmp_path / "Application Support"
    support.mkdir()
    (folder.create() / "knock.txt").write_text("1")
    return lambda drawings=("Plan.dwg",), **k: Cad(support, drawings, **k)


def in_drawing() -> bool:
    return folder.path("live.txt").exists()


@pytest.mark.parametrize("dirty", [False, True])
def test_helper_closes_and_claude_connects_in_the_users_drawing(cad, dirty):
    c = cad(["Site.dwg", "Plan.dwg"], dirty=dirty)
    c.open_helper()
    assert c.commands == [("_.SCRIPT", "archapps_knock.scr")]
    c.run_script()
    assert c.names() == ["Site.dwg", "Plan.dwg"] and in_drawing() and not folder.path("knock.txt").exists()
    assert c.commands[-1] == ("_.SCRIPT", "archapps_live.scr") and not c.loaded   # already today's script
    assert c.steps() == ["helper opened", "closing helper", "connecting"]


def test_connects_in_a_drawing_opened_with_an_older_version(cad):
    c = cad(holds=old_script())
    assert "aa-connect" not in c.open[0].fns
    c.open_helper()
    c.run_script()
    assert c.names() == ["Plan.dwg"] and in_drawing() and c.loaded == [("Plan.dwg", "archapps_claude.lsp")]
    assert "s::startup" not in c.open[0].fns           # the user's own startup is never touched
    assert c.steps() == ["helper opened", "closing helper", "script loaded in drawing", "connecting"]
    folder.path("live.txt").unlink()
    folder.path("knock.txt").write_text("1")
    c.open_helper()
    c.run_script()
    assert in_drawing() and len(c.loaded) == 1         # it is loaded once


@pytest.mark.parametrize("holds", ["", '(setq *aa-dir* "/old/" *aa-version* "old") (defun aa-connect () (gone))'])
def test_connects_in_a_drawing_without_our_script_or_with_another_folder(cad, holds):
    c = cad(holds=holds)
    c.open_helper()
    c.run_script()
    assert in_drawing() and len(c.loaded) == 1


def test_the_users_own_startup_file_is_not_loaded_again(cad, tmp_path):
    mine = '(setq *mine* "yes")\n'
    (tmp_path / "Application Support" / "acaddoc.lsp").write_text(mine, encoding="utf-8")
    c = cad(holds="")
    c.open_helper()
    c.run_script()
    assert in_drawing() and "*mine*" not in c.open[0].vars
    assert (c.support / "acaddoc.lsp").read_text(encoding="utf-8").startswith(mine)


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
    assert not in_drawing() and folder.path("knock-busy.txt").exists() and c.steps()[-1] == "user in a command"


def test_a_late_helper_only_closes_itself(cad):
    c = cad()
    folder.path("knock.txt").unlink()                # Claude gave up waiting
    c.open_helper()
    c.run_script()
    assert c.names() == ["Plan.dwg"] and not in_drawing()


def test_nothing_is_open_but_the_helper(cad):
    c = cad([])
    c.open_helper()
    c.open[0].run("(aa-connect)")
    assert not in_drawing() and c.steps()[-1] == "helper still open"     # never works in the helper itself
    c.run_script()
    assert c.names() == [] and not in_drawing()


@pytest.mark.parametrize("old", [False, True])
def test_a_file_with_our_name_next_to_the_drawing_never_runs(cad, old):
    c = cad(holds=old_script() if old else None)
    for name in ("archapps_claude.lsp", "archapps_knock.scr", "archapps_live.scr", "archapps_stop.scr"):
        (c.project / name).write_text("(setq *planted* 1)\n", encoding="utf-8")
    assert Path(c.findfile("archapps_live.scr")).parent == c.project   # by name alone it would be found
    c.open_helper()
    helper = c.open[-1]
    c.run_script()
    assert in_drawing() and len(c.loaded) == old
    c.open[-1].run('(aa-stop-now "x")')
    c.run_script()
    assert not in_drawing()                                            # our own stop script ran
    assert "*planted*" not in {**helper.vars, **c.open[-1].vars}


def test_every_step_the_script_writes_is_explained():
    shipped = (addons.ADDONS / "autocad" / "archapps_live.lsp").read_text(encoding="utf-8")
    written = re.findall(r'\(aa-step "([^"]+)"\)', shipped + setup.LOADED_LINE)
    assert set(written) == set(knock_log.STOPPED_AFTER)


# ------------------------------------------------------------------ the Mac side
@pytest.fixture
def mac(tmp_path, monkeypatch):
    fake = Mac(monkeypatch, ["/Applications/Old.app", APP])
    fake.support = set_up(tmp_path, monkeypatch)
    return fake


@pytest.fixture
def app(mac):
    return AutocadConnector()


@pytest.fixture
def connection(app):
    return app._mac._connection


def fails(app, match="type claude"):
    with pytest.raises(BridgeError, match=match):
        app.connect()


def test_connects_by_itself(app, mac):
    assert app.status() == {"connected": False, "mode": "Mac: ready", "note": messages.READY}
    app.connect()
    assert mac.opened == [["open", "-a", APP, str(folder.path(folder.HELPER))]]     # the version that is open
    assert not folder.path("knock.txt").exists() and folder.knock_works()
    app.before_change()
    assert len(mac.opened) == 1
    folder.path("live.txt").unlink()
    assert app.status()["connected"] is True         # proven on this computer


@pytest.mark.parametrize("why", live.USER_STOPS)
def test_never_takes_autocad_back_from_the_user(app, mac, why):
    stopped = folder.path("stopped.txt")
    stopped.write_text(why)
    fails(app, "took AutoCAD back")
    assert app.check_connection()["tell_user"] is None and not mac.opened
    old = time.time() - 60
    os.utime(stopped, (old, old))                    # later, when they ask to go on
    app.connect()
    assert mac.opened


def test_after_two_failures_it_waits_a_minute_and_tries_again(app, mac, connection):
    mac.answers = False
    for _ in range(3):
        fails(app)
    assert len(mac.opened) == connecting.KNOCK_TRIES == 2 and not folder.path("knock.txt").exists()
    assert app.status()["note"] == messages.LIVE_HINT and not connection.can_knock()
    connection._last_failure -= connecting.KNOCK_PAUSE
    fails(app)
    fails(app)
    assert len(mac.opened) == 3                      # one more try, then the next pause
    connection._last_failure -= connecting.KNOCK_PAUSE
    mac.answers = True
    app.connect()
    assert len(mac.opened) == 4 and connection._failures == 0


def test_checking_the_connection_ends_the_pause(app, mac):
    mac.answers = False
    fails(app)
    fails(app)
    mac.answers = True
    assert app.check_connection()["status"].startswith("Connected") and len(mac.opened) == 3


@pytest.mark.parametrize("answers,says", [(True, "Call the tool again"), (False, "type claude")])
def test_one_tool_call_opens_the_helper_once(app, mac, connection, answers, says):
    mac.answers = answers
    with app.one_call():
        for attempt in range(3):
            if answers and attempt == 0:
                app.connect()
            else:
                fails(app, says)
            folder.path("live.txt").unlink(missing_ok=True)   # live mode ended in the middle of the call
        assert not connection.can_knock()
    assert len(mac.opened) == 1 and connection.can_knock()    # the next call may


def test_nothing_runs_when_the_user_is_in_a_command(app, mac, connection):
    mac.user_in_command = True
    fails(app, "press Esc")
    with pytest.raises(BridgeError, match="press Esc"):
        app.run_lisp("(+ 1 1)")
    assert connection._failures == 0 and not list(folder.path().glob("knock*.txt"))
    assert not folder.path("pending.txt").exists() and not app._mac._live.worked_here()
    assert "press Esc" in app.check_connection()["tell_user"]


def test_two_calls_at_once_open_one_helper(app, mac):
    calls = [threading.Thread(target=app.connect) for _ in range(4)]
    for call in calls:
        call.start()
    for call in calls:
        call.join()
    assert len(mac.opened) == 1


def test_a_broken_open_is_a_failed_try(app, mac, connection, monkeypatch):
    def boom(cmd):
        raise OSError("no")

    monkeypatch.setattr(mac, "_open", boom)
    fails(app)
    assert connection._failures == 1 and "couldn't be asked" in knock_log.stopped_at()


@pytest.mark.parametrize("code", [2, 3])
def test_when_macos_cant_tell_it_never_says_closed_and_opens_nothing(app, mac, code):
    mac.pgrep = code
    fails(app)
    out = app.check_connection()
    assert out["tell_user"] == messages.ASK_USER and "isn't open" not in str(out.get("problem"))
    assert "couldn't see whether" in out["connecting_stopped_at"] and not mac.opened


# ------------------------------------------------------------------ both sides together
def test_python_and_autocad_connect_in_a_drawing_from_the_old_version(app, mac):
    mac.cad = Cad(mac.support, holds=old_script())
    app.connect()
    assert mac.cad.steps() == ["asked AutoCAD to open the helper", "helper opened", "closing helper",
                               "script loaded in drawing", "connecting", "connected"]
    assert app.check_connection()["connecting_stopped_at"] is None


def test_the_steps_survive_typing_claude(app, mac):
    mac.cad = Cad(mac.support, [])                   # nothing to connect to: only the helper was open
    fails(app)
    mac.cad.open_drawing("Secret villa.dwg")
    mac.cad.open[-1].run("(c:claude)")
    mac.cad.run_script()
    out = app.check_connection()
    assert out["status"].startswith("Connected") and "Maybe no drawing is open" in out["connecting_stopped_at"]
    assert out["connecting_steps"][-1].endswith("no answer after 0.5 s")
    text = folder.read("knock.log")
    assert "Secret" not in text and "ArchApps" not in text and "/" not in text


# ------------------------------------------------------------------ where connecting stopped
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
def test_says_in_plain_words_where_connecting_stopped(steps, says):
    words = {"asked": knock_log.ASKED, "open failed": knock_log.OPEN_FAILED, "busy": knock_log.WAS_BUSY,
             "no answer": f"{knock_log.NO_ANSWER} 25 s", "can't tell": knock_log.CANT_TELL,
             "connected": knock_log.CONNECTED}
    for step in steps:
        knock_log.add(words.get(step, step))
    got = knock_log.stopped_at()
    assert got is None if says is None else says in got


def test_the_step_log_stays_short(app, mac):
    old = "".join(f"20261228.1 old {i}\n" for i in range(500))
    folder.path("knock.log").write_text(old, encoding="utf-8")
    app.connect()
    lines = folder.read("knock.log").splitlines()
    assert len(lines) <= 202 and "old 499" in lines[-3]
    assert len(app.check_connection()["connecting_steps"]) == 12


# ------------------------------------------------------------------ which AutoCAD is open
def test_only_the_main_program_counts(app, mac, tmp_path):
    copy = tmp_path / "AutoCAD 2026 (x64+).app"
    (copy / "Contents").mkdir(parents=True)
    (copy / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": "AutoCAD"}))
    mac.copies = [str(copy)]
    main = f"{copy}/Contents/MacOS/AutoCAD"
    for other in (f"{copy}/Contents/MacOS/AutoCAD Helper --type=gpu", f"/bin/sh -c {main}", f"{main}Crash",
                  f"{copy}/Contents/Helpers/Web.app/Contents/MacOS/Web {main}"):
        mac.processes = [other]
        assert app.running_copy() is None, other
    for line in (main, f"{main} -psn_0_1234", f"{main} /Users/a/Plan.dwg"):
        mac.processes = [line]
        assert app.running_copy() == str(copy), line


def test_the_pattern_is_plain_for_macos():
    pattern = mac_app._process_pattern(APP)
    assert "\\ " not in pattern and pattern.startswith("^/Applications/Autodesk/AutoCAD 2026/AutoCAD 2026\\.app/")


@pytest.mark.parametrize("copies", [[], [APP]])
def test_an_autocad_outside_the_usual_folder_is_not_called_closed(mac, copies):
    """2026 sits in the usual folder and is closed; the 2027 the user works in is somewhere else."""
    mac.copies, mac.processes = copies, []
    assert mac_app.look() == (None, True)
    mac.processes = ["/Users/a/Apps/AutoCAD 2027.app/Contents/MacOS/AutoCAD"]
    assert mac_app.look() == (None, False)


# ------------------------------------------------------------------ the connection check
def damage(support, how):
    if how == "other folder":
        startup = support / "acaddoc.lsp"
        mine = str(folder.path()).replace("\\", "/") + "/"
        startup.write_text(startup.read_text(encoding="utf-8").replace(mine, "/elsewhere/"), encoding="utf-8")
    else:
        (support / "archapps_claude.lsp").unlink()


@pytest.fixture
def repairs(mac, monkeypatch):
    done = []
    monkeypatch.setattr(setup, "install", lambda: done.append(1) or [{"status": "installed"}])
    return done


def test_check_when_connected(app, repairs):
    folder.path("live.txt").write_text("2 46000.5")
    out = app.check_connection()
    assert out["status"].startswith("Connected") and out["tell_user"] is None and not repairs


def test_check_when_off_explains_and_gives_the_one_line(app, mac, repairs):
    mac.answers = False
    folder.path("stopped.txt").write_text("no work from Claude for a while")
    out = app.check_connection()
    assert out["live_mode"] == "off" and out["tell_user"] == "Click in AutoCAD, type claude and press Enter."
    assert out["why_it_stopped"] == "no work from Claude for a while" and not repairs
    assert "no APPLOAD, no terminal" in out["if_typing_claude_does_nothing"]


def test_check_when_closed_and_when_open(app, mac):
    processes, mac.processes = mac.processes, []
    out = app.check_connection()
    assert out["next"] == messages.NOT_OPEN and out["tell_user"] is None and not mac.opened
    mac.processes = processes
    out = app.check_connection()
    assert out["status"].startswith("Connected") and out["live_mode"] == "on" and out["tell_user"] is None


@pytest.mark.parametrize("how,installed,same_folder", [("other folder", True, False), ("file gone", False, True)])
def test_check_repairs_a_wrong_folder_or_a_broken_setup(app, mac, repairs, how, installed, same_folder):
    mac.answers = False
    damage(mac.support, how)
    out = app.check_connection()
    assert repairs and out["repair"] == [{"status": "installed"}] and "pointed at another folder" in out["problem"]
    assert out["tell_user"].startswith("Close the drawing in AutoCAD and open it again")
    state = out["setup"][0]
    assert (state["installed"], state["same_folder"], state["current"]) == (installed, same_folder, False)


@pytest.mark.parametrize("live_now", [True, False])
def test_check_repairs_without_reopening_the_drawing(app, mac, repairs, live_now):
    damage(mac.support, "file gone")
    if live_now:
        folder.path("live.txt").write_text("2 46000.5")
    out = app.check_connection()
    assert repairs and out["status"].startswith("Connected")
    assert out["tell_user"] is None and "problem" not in out


def test_check_a_drawing_opened_with_the_old_version(app, mac):
    folder.path("live.txt").write_text("46000.5")      # old live mode: no version mark
    out = app.check_connection()
    assert "opened before" in out["problem"] and "open it again" in out["tell_user"] and not mac.opened


def test_check_when_autocad_was_never_set_up(app, repairs, monkeypatch):
    monkeypatch.setattr(setup, "support_folders", lambda: [])
    out = app.check_connection()
    assert "settings folder wasn't found" in out["problem"] and "Open AutoCAD" in out["tell_user"] and repairs
