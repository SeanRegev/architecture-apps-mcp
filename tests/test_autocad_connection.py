"""Tests for the AutoCAD connection fixes: live mode on Mac (stop, hold time, log, busy jobs),
the connection check, the blue glow helper, and the rules Claude follows."""
import os
import sys
import threading
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import autocad, autocad_mac, glow, installer, util  # noqa: E402
from arch_apps_mcp.util import BridgeError  # noqa: E402

ADDONS = ROOT / "server" / "src" / "arch_apps_mcp" / "addons" / "autocad"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(util, "HOME", tmp_path / "ArchApps")
    monkeypatch.setattr(autocad, "IS_WIN", False)
    monkeypatch.setattr(glow, "ensure_running", lambda: False)  # no helper processes in tests
    monkeypatch.setattr(glow, "_cleanup_installed", True)       # no atexit/signal hooks in tests
    monkeypatch.setattr(autocad_mac, "_keep", {"thread": None, "last_step": 0.0, "last_check": None})
    for v in ("ARCH_APPS_GLOW", "ARCH_APPS_AUTOCAD_IDLE_SECONDS"):
        monkeypatch.delenv(v, raising=False)
    yield


def folder() -> Path:
    return util.home("autocad")


# ------------------------------------------------------------ the AutoCAD side (AutoLISP)
def test_live_loop_text():
    live = (ADDONS / "archapps_live.lsp").read_text(encoding="utf-8")
    scr = (ADDONS / "archapps_live.scr").read_text(encoding="utf-8")
    assert scr == "(aa-tick)\n_.DELAY 400\n(aa-after-wait)\n_.RSCRIPT\n"
    # the wait is measured right around DELAY, so a key press anywhere in it is noticed
    assert "(setq *aa-wait-start* (aa-ms))" in live and "(< (- now *aa-wait-start*) 300)" in live
    for snippet in ('(aa-write (strcat "job-" id ".busy") "1")', '"live.log"', '"stopped.txt"',
                    '"key pressed"', '"no work from Claude for a while"', '"the Stop button"',
                    '(strcat "3 " (rtos (getvar "DATE") 2 8))', "(if (< v 5.0) (setq v 600.0))"):
        assert snippet in live, snippet
    # what the user reads in AutoCAD: friendly, no capitals shouting, no setup jargon
    printed = [l for l in live.splitlines() if "(princ \"\\n" in l]
    assert printed and all("CLAUDE" not in l and "APPLOAD" not in l for l in printed)
    assert "type claude" in live


def test_stop_reasons_map_to_plain_words():
    live = (ADDONS / "archapps_live.lsp").read_text(encoding="utf-8")
    assert '(= why "app") "the Stop Claude app"' in live and '(= why "button") "the Stop button"' in live


# ------------------------------------------------------------ the Mac bridge (Python side)
class FakeAutoCAD:
    """Runs the live loop the way archapps_live.lsp does, with controllable timing."""

    def __init__(self, d: Path, slow_job: float = 0.0, beat=True):
        self.d, self.slow, self.beat, self.on = d, slow_job, beat, True
        self.t = threading.Thread(target=self.loop, daemon=True)
        self.t.start()
        time.sleep(0.15)

    def loop(self):
        last = None
        while self.on:
            stop = self.d / "stop.txt"
            if stop.exists():
                why = self.retry(lambda: stop.read_text().strip())
                (self.d / "stopped.txt").write_text({"claude": "Claude finished"}.get(why, "x"))
                self.retry(lambda: stop.unlink(missing_ok=True))
                self.retry(lambda: (self.d / "live.txt").unlink(missing_ok=True))
                self.on = False
                return
            if self.beat:
                (self.d / "live.txt").write_text("2 46000.5")
            p = self.d / "pending.txt"
            jid = p.read_text().strip() if p.exists() else None
            if jid and jid != last:
                last = jid
                (self.d / f"job-{jid}.busy").write_text("1")
                time.sleep(self.slow)            # a long job: no heartbeat meanwhile
                (self.d / f"job-{jid}.tmp").write_text("(T (1 1) (2 1))")
                os.replace(self.d / f"job-{jid}.tmp", self.d / f"job-{jid}.result.txt")
            time.sleep(0.05)

    @staticmethod
    def retry(fn):
        """Windows briefly locks a file the test is writing at the same moment: try again."""
        for _ in range(50):
            try:
                return fn()
            except PermissionError:
                time.sleep(0.02)
        return fn()

    def stop(self):
        self.on = False
        self.t.join(1)


def test_long_job_is_not_mistaken_for_a_stop(monkeypatch):
    monkeypatch.setattr(autocad_mac, "HEARTBEAT_SECONDS", 0.3)
    fake = FakeAutoCAD(folder(), slow_job=1.0)
    try:
        out = autocad_mac.run("(command \"_.LINE\" \"0,0\" \"1,0\" \"\")", timeout=10)
        assert out["changes"] == {"modelspace_entities": "1 -> 2"}
        assert list(folder().glob("job-*")) == []          # busy file cleaned up too
    finally:
        fake.stop()


def test_handed_back_mid_task_says_why(monkeypatch):
    monkeypatch.setattr(autocad_mac, "HEARTBEAT_SECONDS", 0.3)
    d = folder()
    (d / "live.txt").write_text("2 1")

    def vanish():
        time.sleep(0.2)
        (d / "stopped.txt").write_text("key pressed")
        (d / "live.txt").unlink()
    threading.Thread(target=vanish, daemon=True).start()
    with pytest.raises(BridgeError, match=r"handed back to the user before this step ran \(key pressed\).*type claude"):
        autocad_mac.run("(princ)", timeout=5)


def test_more_slack_and_glow_on_live(monkeypatch):
    started = []
    monkeypatch.setattr(glow, "ensure_running", lambda: started.append(1) or True)
    assert autocad_mac.HEARTBEAT_SECONDS >= 10
    (folder() / "live.txt").write_text("2 1")
    old = time.time() - 8
    os.utime(folder() / "live.txt", (old, old))
    assert autocad_mac.is_live() and started     # 8 s without a heartbeat is still connected
    old = time.time() - 30
    os.utime(folder() / "live.txt", (old, old))
    assert not autocad_mac.is_live()


def test_end_live_says_claude_finished():
    fake = FakeAutoCAD(folder())
    try:
        assert autocad.end_live() == {"live_mode": "off; AutoCAD is the user's again"}
        assert autocad_mac.last_stop_reason() == "Claude finished"
    finally:
        fake.stop()


# ------------------------------------------------------------ the connection check
@pytest.fixture
def support(tmp_path, monkeypatch):
    """One AutoCAD settings folder, with Claude's part installed for the current folder."""
    sup = tmp_path / "Support"
    sup.mkdir()
    monkeypatch.setattr(installer, "_autocad_support_dirs", lambda: [sup])
    monkeypatch.setattr(installer, "_autocad_version", lambda d: "autocad 2026")
    repaired = []
    monkeypatch.setattr(installer, "install_autocad_mac", lambda: repaired.append(1) or [{"status": "installed"}])

    def install(dir_text=None):
        block = installer.autocad_block()
        if dir_text:  # the block holds the folder with forward slashes, on every system
            mine = str(folder()).replace("\\", "/").rstrip("/") + "/"
            assert mine in block
            block = block.replace(mine, dir_text)
        (sup / "acaddoc.lsp").write_text(block, encoding="utf-8")
        (sup / "archapps_live.scr").write_text("x")
    return types.SimpleNamespace(dir=sup, install=install, repaired=repaired)


def test_check_when_connected(support):
    support.install()
    (folder() / "live.txt").write_text("3 46000.5")
    out = autocad.check_connection()
    assert out["status"].startswith("Connected") and out["tell_user"] is None and not support.repaired


def test_check_when_off_explains_and_gives_the_one_line(support):
    support.install()
    (folder() / "stopped.txt").write_text("no work from Claude for a while")
    out = autocad.check_connection()
    assert out["live_mode"] == "off" and out["tell_user"] == "Click in AutoCAD, type claude and press Enter."
    assert out["why_it_stopped"] == "no work from Claude for a while"
    assert "no APPLOAD, no terminal" in out["if_typing_claude_does_nothing"]


def test_check_repairs_wrong_folder_or_old_setup(support):
    support.install(dir_text="/Users/someone/elsewhere/autocad/")
    out = autocad.check_connection()
    assert support.repaired and "pointed at another folder" in out["problem"]
    assert out["tell_user"].startswith("Close the drawing in AutoCAD and open it again")
    assert out["setup"][0]["same_folder"] is False


def test_check_drawing_opened_with_the_old_version(support):
    support.install()
    (folder() / "live.txt").write_text("46000.5")      # old live mode: no version mark
    out = autocad.check_connection()
    assert "opened before" in out["problem"] and "open it again" in out["tell_user"]


def test_check_when_autocad_never_set_up(monkeypatch):
    monkeypatch.setattr(installer, "_autocad_support_dirs", lambda: [])
    monkeypatch.setattr(installer, "install_autocad_mac", lambda: [])
    out = autocad.check_connection()
    assert "settings folder wasn't found" in out["problem"] and "Open AutoCAD" in out["tell_user"]


# ------------------------------------------------------------ the blue glow (AutoCAD; all apps: test_glow.py)
def test_glow_shows_while_claude_works(tmp_path):
    home = tmp_path
    (home / "autocad").mkdir()
    (home / "glow").mkdir()
    d = home / "autocad"
    now = time.time()
    assert not glow.should_show(home, "autocad", "mac", now)
    (d / "live.txt").write_text("2 1")
    assert glow.should_show(home, "autocad", "mac", time.time())
    assert not glow.should_show(home, "autocad", "mac", time.time() + 10)
    (d / "job-ab.busy").write_text("1")                   # a long job keeps it on
    assert glow.should_show(home, "autocad", "mac", time.time() + 10)
    os.utime(d / "live.txt", (now - 60, now - 60))     # heartbeat gone quiet during the job
    assert glow.should_show(home, "autocad", "mac", time.time())
    (d / "live.txt").unlink()                             # live mode over: a leftover job doesn't count
    assert not glow.should_show(home, "autocad", "mac", time.time())
    (home / "glow" / "active-autocad.txt").write_text(f"{os.getpid()} {now}")
    assert glow.should_show(home, "autocad", "win", time.time() + glow.LINGER - 1)
    assert not glow.should_show(home, "autocad", "win", time.time() + glow.LINGER + 1)


def test_glow_stop_button_on_mac_ends_live_mode(tmp_path):
    (tmp_path / "autocad").mkdir()
    glow.press_stop(tmp_path, "autocad", "mac")
    assert (tmp_path / "autocad" / "stop.txt").read_text() == "button\n"   # read by AutoCAD itself


def test_glow_drawing_math():
    assert all(0.60 <= glow.pulse(t / 10) <= 1.0 for t in range(60))
    assert glow.cocoa_frame({"X": 100, "Y": 50, "Width": 800, "Height": 600}, 1000, 10) == (90, 340, 820, 620)
    assert glow.edge_rects(10, 20, 110, 70, 5) == [(10, 20, 100, 5), (10, 65, 100, 5), (10, 20, 5, 50), (105, 20, 5, 50)]


def test_glow_helper_started_once(monkeypatch):
    import importlib
    g = importlib.reload(glow)  # the real ensure_running
    spawned = []
    monkeypatch.setattr(g, "platform", lambda: "mac")
    monkeypatch.setattr(g.subprocess, "Popen", lambda cmd, **kw: spawned.append((cmd, kw)))
    monkeypatch.setattr(g, "_last_spawn", 0.0)
    assert g.ensure_running() and len(spawned) == 1
    cmd, kw = spawned[0]
    assert cmd[1:4] == ["-m", "arch_apps_mcp.glow", "--home"] and kw["start_new_session"]
    assert g.ensure_running() is False and len(spawned) == 1          # not again right away
    (util.home("glow") / g.ALIVE_FILE).write_text("1")
    monkeypatch.setattr(g, "_last_spawn", 0.0)
    assert g.ensure_running() and len(spawned) == 1                   # already running
    monkeypatch.setenv("ARCH_APPS_GLOW", "false")
    (util.home("glow") / g.ALIVE_FILE).unlink()
    assert g.ensure_running() is False and len(spawned) == 1          # switched off


def test_glow_on_windows_marks_activity(monkeypatch):
    import importlib
    g = importlib.reload(glow)
    monkeypatch.setattr(g, "platform", lambda: "win")
    monkeypatch.setattr(g, "_cleanup_installed", True)
    calls = []
    monkeypatch.setattr(g, "ensure_running", lambda: calls.append(1) or True)
    marker = util.home("glow") / "active-autocad.txt"
    g.mark_active()
    assert marker.exists() and calls
    monkeypatch.setattr(g, "platform", lambda: "mac")
    marker.unlink()
    g.mark_active()                                                   # only Windows needs it
    assert not marker.exists()


def test_glow_helper_exits_cleanly_where_there_is_nothing_to_draw(tmp_path, monkeypatch):
    monkeypatch.setattr(glow, "platform", lambda: None)
    assert glow.main(["--home", str(tmp_path)]) == 0
    assert not (tmp_path / "glow" / glow.ALIVE_FILE).exists()


# ------------------------------------------------------------ the rules Claude follows
def test_rulebook():
    guides = ROOT / "server" / "src" / "arch_apps_mcp" / "guides"
    core = (guides / "core.md").read_text(encoding="utf-8")
    assert "## The AutoCAD connection: rules" in core
    for rule in ("Check, never guess", "Never** write commands or instructions in capitals",
                 "Never** ask the user to use APPLOAD, the terminal", "autocad_check_connection",
                 "Click in AutoCAD, type claude and press Enter.", "blue frame", "autocad_end_live"):
        assert rule in core, rule
    for g in guides.glob("*.md"):
        text = g.read_text(encoding="utf-8")
        assert "type CLAUDE" not in text and "type `CLAUDE`" not in text, g.name
    assert "APPLOAD" not in autocad_mac.ASK_USER and autocad_mac.ASK_USER.islower() is False


# ------------------------------------------------------------ health checks keep live mode on
def test_health_checks_keep_live_mode_on_and_stop_when_they_should(monkeypatch):
    monkeypatch.setattr(autocad_mac, "HEARTBEAT_SECONDS", 0.5)
    monkeypatch.setattr(autocad_mac, "KEEPALIVE_EVERY", 0.2)
    jobs = []
    real_run = autocad_mac._run
    monkeypatch.setattr(autocad_mac, "_run", lambda code, timeout=60: jobs.append(code) or real_run(code, timeout))
    fake = FakeAutoCAD(folder())
    try:
        autocad_mac.run("(princ)", timeout=5)                     # a real step starts the checks
        time.sleep(1.0)
        checks = [c for c in jobs if c == "T"]
        assert len(checks) >= 2                                   # each check is a job: the wait resets
        assert autocad_mac.keepalive_state()["health_checks"] == "on, every 30 s"
        autocad_mac.end_live(wait=2)                              # Claude finished: checks stop
        time.sleep(0.6)
        n = len(jobs)
        time.sleep(0.6)
        assert len(jobs) == n and autocad_mac.keepalive_state()["health_checks"] == "off"
    finally:
        fake.stop()


def test_health_checks_stop_when_the_user_takes_autocad_back(monkeypatch):
    monkeypatch.setattr(autocad_mac, "HEARTBEAT_SECONDS", 0.3)
    monkeypatch.setattr(autocad_mac, "KEEPALIVE_EVERY", 0.2)
    fake = FakeAutoCAD(folder())
    try:
        autocad_mac.run("(princ)", timeout=5)
        fake.stop()                                               # Esc: live mode ends
        (folder() / "live.txt").unlink()
        time.sleep(1.0)
        assert autocad_mac.keepalive_state()["health_checks"] == "off"
    finally:
        fake.stop()


def test_health_checks_end_two_hours_after_the_last_step(monkeypatch):
    monkeypatch.setattr(autocad_mac, "HEARTBEAT_SECONDS", 0.5)
    monkeypatch.setattr(autocad_mac, "KEEPALIVE_EVERY", 0.2)
    fake = FakeAutoCAD(folder())
    try:
        autocad_mac.run("(princ)", timeout=5)
        autocad_mac._keep["last_step"] = time.time() - autocad_mac.KEEPALIVE_MAX - 1
        time.sleep(0.8)
        assert autocad_mac.keepalive_state()["health_checks"] == "off"
    finally:
        fake.stop()


def test_health_check_never_cuts_into_a_running_step():
    with autocad_mac._lock:                                       # a real step is running
        assert autocad_mac.health_check() is True                 # skipped, no second job sent
    assert not (folder() / "pending.txt").exists()


# ------------------------------------------------------------ Esc / Stop always end the frame (pilot, AutoCAD for Mac)
def test_live_mode_cleans_up_on_every_stop_route():
    live = (ADDONS / "archapps_live.lsp").read_text(encoding="utf-8")
    end = live.split("(defun aa-end-files")[1].split("(defun ")[0]
    # stopped.txt first (the frame goes at once), then the heartbeat, the job's busy file, the request
    assert end.index('"stopped.txt"') < end.index('"live.txt"') < end.index('".busy"') < end.index('"stop.txt"')
    assert "(aa-end-files why)" in live.split("(defun aa-stop-now")[1].split("(defun ")[0]
    run = live.split("(defun aa-run")[1].split("(defun ")[0]
    assert '(vl-file-delete (strcat *aa-dir* "job-" id ".busy"))' in run    # done: busy file goes
    assert '"*CANCEL*"' in run and "(*aa-cancelled* (aa-stop-now" in live   # Esc during a step
    err = live.split("(defun aa-error")[1].split("(defun ")[0]                # Esc in live mode's own code
    assert "(aa-end-files" in err and "(aa-stopped)" in err and "*aa-old-error*" in err
    claude = live.split("(defun c:CLAUDE")[1]
    assert "(setq *error* aa-error)" in claude and "*aa-on* T" in claude
    assert "(setq *error* *aa-old-error*)" in live.split("(defun aa-stopped")[1].split("(defun ")[0]
    # what AutoCAD prints stays English (not verified that Hebrew shows right in its command line)
    printed = [l for l in live.splitlines() if "(princ \"\\n" in l]
    assert printed and all(not any("\u0590" <= ch <= "\u05ff" for ch in l) for l in printed)


def test_esc_mid_step_with_old_files_left_hides_the_frame_at_once(tmp_path):
    """The pilot's case: Esc during a step left live.txt and a job busy file. Then a stop."""
    a = tmp_path / "autocad"
    a.mkdir()
    now = time.time()
    (a / "live.txt").write_text("3 1")
    os.utime(a / "live.txt", (now - 30, now - 30))
    (a / "job-aa.busy").write_text("1")                    # the step cut short: newer than the heartbeat
    os.utime(a / "job-aa.busy", (now - 20, now - 20))
    assert glow.should_show(tmp_path, "autocad", "mac", now)        # looks like a long job ...
    (a / "stopped.txt").write_text("key pressed")          # ... until any stop is written
    assert not glow.should_show(tmp_path, "autocad", "mac", time.time())
    assert not glow.should_show(tmp_path, "autocad", "mac", time.time() + 0.5)


def test_stop_button_with_nobody_listening_hides_within_5_s(tmp_path):
    """Stop pressed while live mode's script was already gone: nobody reads stop.txt."""
    a = tmp_path / "autocad"
    a.mkdir()
    now = time.time()
    (a / "live.txt").write_text("3 1")
    os.utime(a / "live.txt", (now - 30, now - 30))
    (a / "job-aa.busy").write_text("1")
    glow.press_stop(tmp_path, "autocad", "mac")
    assert glow.should_show(tmp_path, "autocad", "mac", time.time())       # live mode may still answer
    assert not glow.should_show(tmp_path, "autocad", "mac", time.time() + glow.GIVE_BACK_MAX + 0.5)


def test_busy_file_older_than_the_heartbeat_or_the_last_stop_is_left_over(tmp_path):
    a = tmp_path / "autocad"
    a.mkdir()
    now = time.time()
    (a / "job-old.busy").write_text("1")
    os.utime(a / "job-old.busy", (now - 60, now - 60))     # an earlier step's leftover
    (a / "live.txt").write_text("3 1")
    os.utime(a / "live.txt", (now - 10, now - 10))          # heartbeats came after it
    assert not glow.mac_job_running(a, now) and not glow.should_show(tmp_path, "autocad", "mac", now)
    (a / "job-new.busy").write_text("1")
    assert glow.mac_job_running(a)
    (a / "stopped.txt").write_text("x")
    os.utime(a / "stopped.txt", (now + 5, now + 5))         # a stop after the job started ends it
    os.utime(a / "live.txt", (now - 10, now - 10))
    assert not glow.mac_job_running(a, now + 6)
    assert glow.mac_live_over(a, now + 6)
    (a / "live.txt").unlink()
    assert not glow.mac_job_running(a) and glow.mac_live_over(a)


def test_server_sees_live_mode_off_after_a_stop_despite_leftovers():
    d = folder()
    (d / "live.txt").write_text("3 1")
    (d / "job-aa.busy").write_text("1")
    assert autocad_mac.is_live() and autocad_mac.job_running()
    (d / "stopped.txt").write_text("key pressed")
    assert not autocad_mac.is_live() and not autocad_mac.job_running()
    assert autocad_mac.stopped_at() is not None


def test_step_ends_at_once_when_the_user_stops_mid_step(monkeypatch):
    """Esc during a step: AutoCAD wrote stopped.txt but (old live mode) left live.txt and busy."""
    d = folder()
    (d / "live.txt").write_text("3 1")

    def esc():
        for _ in range(100):
            if (d / "pending.txt").exists():
                break
            time.sleep(0.02)
        jid = (d / "pending.txt").read_text().strip()
        (d / f"job-{jid}.busy").write_text("1")
        time.sleep(0.2)
        (d / "stopped.txt").write_text("key pressed during a step")
    threading.Thread(target=esc, daemon=True).start()
    t = time.time()
    with pytest.raises(BridgeError, match=r"handed back to the user .*key pressed during a step"):
        autocad_mac.run("(princ)", timeout=30)
    assert time.time() - t < 3
    assert not list(d.glob("job-*")) and not (d / "pending.txt").exists()    # nothing left to run later


def test_step_that_times_out_is_taken_back_from_pending():
    d = folder()
    (d / "live.txt").write_text("3 1")
    with pytest.raises(BridgeError, match="didn't answer in time"):
        autocad_mac.run("(princ)", timeout=0.3)
    assert not (d / "pending.txt").exists() and not list(d.glob("job-*"))


def test_health_checks_never_revive_after_the_user_stopped(monkeypatch):
    monkeypatch.setattr(autocad_mac, "HEARTBEAT_SECONDS", 5)
    monkeypatch.setattr(autocad_mac, "KEEPALIVE_EVERY", 0.2)
    jobs = []
    real_run = autocad_mac._run
    monkeypatch.setattr(autocad_mac, "_run", lambda code, timeout=60: jobs.append(code) or real_run(code, timeout))
    fake = FakeAutoCAD(folder())
    try:
        autocad_mac.run("(princ)", timeout=5)
        time.sleep(0.5)
        assert "T" in jobs
        fake.stop()                                              # the user pressed Esc ...
        (folder() / "stopped.txt").write_text("key pressed")     # ... live.txt is still there
        time.sleep(0.6)
        n = len(jobs)
        time.sleep(0.6)
        assert len(jobs) == n and autocad_mac.keepalive_state()["health_checks"] == "off"
        assert not autocad_mac.is_live()
    finally:
        fake.stop()


def test_setup_counts_as_current_only_with_the_new_live_mode(support):
    support.install()
    assert autocad_mac._setup_state()[0]["current"]
    (folder() / "live.txt").write_text("2 46000.5")          # a drawing opened with the old live mode
    out = autocad.check_connection()
    assert "opened before" in out["problem"]
