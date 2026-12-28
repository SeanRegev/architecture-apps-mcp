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

from arch_apps_mcp import autocad, autocad_mac, installer  # noqa: E402
from arch_apps_mcp.core import settings  # noqa: E402
from arch_apps_mcp.core.errors import BridgeError  # noqa: E402
from arch_apps_mcp.glow import animation, apps, helper_process, layout, markers  # noqa: E402
from arch_apps_mcp.glow import __main__ as helper  # noqa: E402
from glow_util import replace_ensure_running  # noqa: E402

REAL_ENSURE_RUNNING = helper_process.ensure_running

ADDONS = ROOT / "server" / "src" / "arch_apps_mcp" / "addons" / "autocad"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.setattr(autocad, "IS_WIN", False)
    replace_ensure_running(monkeypatch, lambda: False)  # no helper processes in tests
    monkeypatch.setattr(markers, "_cleanup_installed", True)       # no atexit/signal hooks in tests
    monkeypatch.setattr(autocad_mac, "_knock", {"failed": 0})
    monkeypatch.setattr(autocad_mac, "_keep", {"thread": None, "last_step": 0.0, "last_check": None})
    monkeypatch.setattr(autocad_mac, "_worked", {"at": 0.0})
    for v in ("ARCH_APPS_GLOW", "ARCH_APPS_AUTOCAD_IDLE_SECONDS", "ARCH_APPS_HOST", "ARCH_APPS_KEEPALIVE_MAX"):
        monkeypatch.delenv(v, raising=False)
    yield


def folder() -> Path:
    return settings.home("autocad")


# ------------------------------------------------------------ the AutoCAD side (AutoLISP)
def test_live_loop_text():
    live = (ADDONS / "archapps_live.lsp").read_text(encoding="utf-8")
    scr = (ADDONS / "archapps_live.scr").read_text(encoding="utf-8")
    assert scr == "(aa-tick)\n_.DELAY 400\n(aa-after-wait)\n_.RSCRIPT\n"
    # the wait is measured right around DELAY, so a key press anywhere in it is noticed
    assert "(setq *aa-wait-start* (aa-ms))" in live and "(< (- now *aa-wait-start*) 300)" in live
    for snippet in ('(aa-write (strcat "job-" id ".busy") "1")', '"live.log"', '"stopped.txt"',
                    '"key pressed"', '"no work from Claude for a while"', '"the Stop button"',
                    '(strcat "2 " (rtos (getvar "DATE") 2 8))', "(if (< v 5.0) (setq v 600.0))"):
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
            jid = self.retry(lambda: p.read_text().strip()) if p.exists() else None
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
    (d / "stopped.txt").write_text("key pressed")

    def vanish():
        time.sleep(0.2)
        (d / "live.txt").unlink()
    threading.Thread(target=vanish, daemon=True).start()
    with pytest.raises(BridgeError, match=r"handed back to the user before this step ran \(key pressed\).*took AutoCAD back"):
        autocad_mac.run("(princ)", timeout=5)


def test_more_slack_and_glow_on_live(monkeypatch):
    started = []
    replace_ensure_running(monkeypatch, lambda: started.append(1) or True)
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
        block = installer.autocad_block(sup)
        if dir_text:  # the block holds the folder with forward slashes, on every system
            mine = str(folder()).replace("\\", "/").rstrip("/") + "/"
            assert mine in block
            block = block.replace(mine, dir_text)
        installer.write_autocad_files(sup)
        (sup / "acaddoc.lsp").write_text(block, encoding="utf-8")
    return types.SimpleNamespace(dir=sup, install=install, repaired=repaired)


def test_check_when_connected(support):
    support.install()
    (folder() / "live.txt").write_text("2 46000.5")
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


def test_check_repairs_while_connected_without_reopening(support):
    (folder() / "live.txt").write_text("2 46000.5")          # it works; only the installed files are old
    out = autocad.check_connection()
    assert support.repaired and out["status"].startswith("Connected")
    assert out["tell_user"] is None and "problem" not in out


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
    assert not markers.should_show(home, "autocad", "mac", now)
    (d / "live.txt").write_text("2 1")
    assert not markers.should_show(home, "autocad", "mac", time.time())   # live mode alone: no frame
    (d / "job-ab.busy").write_text("1")                   # a real job shows the frame
    assert markers.should_show(home, "autocad", "mac", time.time())
    os.utime(d / "live.txt", (now - 60, now - 60))     # heartbeat gone quiet during the job
    assert markers.should_show(home, "autocad", "mac", time.time())
    (d / "live.txt").unlink()                             # live mode over: a leftover job doesn't count
    assert not markers.should_show(home, "autocad", "mac", time.time())
    (home / "glow" / "active-autocad.txt").write_text(f"{os.getpid()} {now}")
    assert markers.should_show(home, "autocad", "win", time.time() + markers.LINGER - 1)
    assert not markers.should_show(home, "autocad", "win", time.time() + markers.LINGER + 1)


def test_glow_stop_button_on_mac_ends_live_mode(tmp_path):
    (tmp_path / "autocad").mkdir()
    markers.press_stop(tmp_path, "autocad", "mac")
    assert (tmp_path / "autocad" / "stop.txt").read_text() == "button\n"   # read by AutoCAD itself


def test_glow_drawing_math():
    assert all(0.60 <= animation.pulse(t / 10) <= 1.0 for t in range(60))
    assert layout.cocoa_frame({"X": 100, "Y": 50, "Width": 800, "Height": 600}, 1000, 10) == (90, 340, 820, 620)
    assert layout.edge_rects(10, 20, 110, 70, 5) == [(10, 20, 100, 5), (10, 65, 100, 5), (10, 20, 5, 50), (105, 20, 5, 50)]


def test_glow_helper_started_once(monkeypatch):
    monkeypatch.setattr(helper_process, "ensure_running", REAL_ENSURE_RUNNING)
    g = helper_process
    spawned = []
    monkeypatch.setattr(apps, "platform", lambda: "mac")
    monkeypatch.setattr(g.subprocess, "Popen", lambda cmd, **kw: spawned.append((cmd, kw)))
    monkeypatch.setattr(g, "_last_spawn", 0.0)
    assert g.ensure_running() and len(spawned) == 1
    cmd, kw = spawned[0]
    assert cmd[1:4] == ["-m", "arch_apps_mcp.glow", "--home"] and kw["start_new_session"]
    assert g.ensure_running() is False and len(spawned) == 1          # not again right away
    (settings.home("glow") / g.ALIVE_FILE).write_text(f"1 {g.BUILD}")
    monkeypatch.setattr(g, "_last_spawn", 0.0)
    assert g.ensure_running() and len(spawned) == 1                   # already running
    monkeypatch.setenv("ARCH_APPS_GLOW", "false")
    (settings.home("glow") / g.ALIVE_FILE).unlink()
    assert g.ensure_running() is False and len(spawned) == 1          # switched off


def test_glow_on_windows_marks_activity(monkeypatch):
    monkeypatch.setattr(apps, "platform", lambda: "win")
    monkeypatch.setattr(markers, "_cleanup_installed", True)
    calls = []
    replace_ensure_running(monkeypatch, lambda: calls.append(1) or True)
    marker = settings.home("glow") / "active-autocad.txt"
    markers.mark_active()
    assert marker.exists() and calls
    monkeypatch.setattr(apps, "platform", lambda: "mac")
    marker.unlink()
    markers.mark_active()                                                   # only Windows needs it
    assert not marker.exists()


def test_glow_helper_exits_cleanly_where_there_is_nothing_to_draw(tmp_path, monkeypatch):
    monkeypatch.setattr(apps, "platform", lambda: None)
    assert helper.main(["--home", str(tmp_path)]) == 0
    assert not (tmp_path / "glow" / helper_process.ALIVE_FILE).exists()


# ------------------------------------------------------------ the rules Claude follows
def test_rulebook():
    guides = ROOT / "server" / "src" / "arch_apps_mcp" / "guides"
    core = (guides / "core.md").read_text(encoding="utf-8")
    assert "## The AutoCAD connection: rules" in core
    for rule in ("Check, never guess", "Never** write commands or instructions in capitals",
                 "## No technical steps", "Never ask for the same thing twice", "last resort",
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
    monkeypatch.setattr(autocad_mac, "_run",
                        lambda code, timeout=60, check=False: jobs.append(code) or real_run(code, timeout, check))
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
        autocad_mac._keep["last_step"] = time.time() - autocad_mac.keepalive_max() - 1
        time.sleep(0.8)
        assert autocad_mac.keepalive_state()["health_checks"] == "off"
    finally:
        fake.stop()


def test_health_check_never_cuts_into_a_running_step():
    with autocad_mac._lock:                                       # a real step is running
        assert autocad_mac.health_check() is True                 # skipped, no second job sent
    assert not (folder() / "pending.txt").exists()


# ------------------------------------------------------------ did Claude work in AutoCAD
def test_a_real_step_counts_as_having_worked_there(monkeypatch):
    monkeypatch.setattr(autocad_mac, "HEARTBEAT_SECONDS", 0.3)
    fake = FakeAutoCAD(folder())
    try:
        assert autocad_mac.health_check() is True
        assert not autocad_mac.claude_worked_here()               # a health check is not work
        autocad_mac.run("(princ)", timeout=5)
        autocad_mac.end_live(wait=2)
    finally:
        fake.stop()
    assert autocad_mac.claude_worked_here()                       # still known after handing back
    (folder() / "stopped.txt").write_text(sorted(autocad_mac.USER_STOPS)[0], encoding="utf-8")
    assert not autocad_mac.claude_worked_here()                   # the user took AutoCAD back
    (folder() / "stopped.txt").unlink()
    monkeypatch.setattr(autocad_mac, "WORKED_RECENTLY", 0)
    assert not autocad_mac.claude_worked_here()                   # too long ago



def test_a_refused_connection_is_not_work(monkeypatch):
    def refused():
        raise BridgeError(autocad_mac.BUSY)
    monkeypatch.setattr(autocad_mac, "ensure_live", refused)
    with pytest.raises(BridgeError):
        autocad_mac.run("(princ)", timeout=1)
    assert not autocad_mac.claude_worked_here()


# ------------------------------------------------------------ the frame shows only while Claude works
def test_mac_frame_off_when_live_mode_idle(tmp_path):
    (folder() / "live.txt").write_text("2 1")                     # fresh heartbeat, no job
    assert not markers.should_show(settings.HOME, "autocad", "mac", time.time())


def test_mac_frame_on_during_real_job(tmp_path):
    d = folder()
    (d / "live.txt").write_text("2 1")
    (d / "job-ab12cd34ef.busy").write_text("1")                   # a real job
    assert markers.should_show(settings.HOME, "autocad", "mac", time.time())
    old = time.time() - 60
    os.utime(d / "live.txt", (old, old))                          # quiet heartbeat during a long job
    assert markers.should_show(settings.HOME, "autocad", "mac", time.time())


def test_mac_frame_lingers_after_real_job(monkeypatch):
    monkeypatch.setattr(autocad_mac, "HEARTBEAT_SECONDS", 0.3)
    fake = FakeAutoCAD(folder())
    try:
        autocad_mac.run("(princ)", timeout=5)                     # a real job, then it ends
    finally:
        fake.stop()
    assert not list(folder().glob("job-*.busy"))
    assert markers.should_show(settings.HOME, "autocad", "mac", time.time() + markers.LINGER - 1)
    assert not markers.should_show(settings.HOME, "autocad", "mac", time.time() + markers.LINGER + 1)


def test_mac_health_check_never_shows_frame(monkeypatch):
    d = folder()
    (d / "live.txt").write_text("2 1")
    (d / "job-check-ab12cd34ef.busy").write_text("1")             # a health check running
    assert not markers.should_show(settings.HOME, "autocad", "mac", time.time())
    (d / "job-check-ab12cd34ef.busy").unlink()
    monkeypatch.setattr(autocad_mac, "HEARTBEAT_SECONDS", 0.3)
    fake = FakeAutoCAD(folder())
    try:
        assert autocad_mac.health_check() is True                 # a finished health check
    finally:
        fake.stop()
    assert not (d / "last-job.txt").exists()                      # and it leaves no linger behind
    assert not markers.should_show(settings.HOME, "autocad", "mac", time.time())


# ------------------------------------------------------------ how long live mode lasts
def test_keepalive_max_from_env(monkeypatch):
    monkeypatch.setenv("ARCH_APPS_KEEPALIVE_MAX", "900")
    assert autocad_mac.keepalive_max() == 900
    monkeypatch.setattr(autocad_mac, "HEARTBEAT_SECONDS", 0.5)
    monkeypatch.setattr(autocad_mac, "KEEPALIVE_EVERY", 0.2)
    fake = FakeAutoCAD(folder())
    try:
        autocad_mac.run("(princ)", timeout=5)
        autocad_mac._keep["last_step"] = time.time() - 899        # 899 s: checks go on
        time.sleep(0.6)
        assert autocad_mac.keepalive_state()["health_checks"] == "on, every 30 s"
        autocad_mac._keep["last_step"] = time.time() - 901        # past 900 s: checks stop
        time.sleep(0.6)
        assert autocad_mac.keepalive_state()["health_checks"] == "off"
    finally:
        fake.stop()


def test_keepalive_max_clamped(monkeypatch):
    monkeypatch.setenv("ARCH_APPS_KEEPALIVE_MAX", "10")
    assert autocad_mac.keepalive_max() == 60
    monkeypatch.setenv("ARCH_APPS_KEEPALIVE_MAX", "99999")
    assert autocad_mac.keepalive_max() == 7200
    monkeypatch.setenv("ARCH_APPS_KEEPALIVE_MAX", "")             # empty counts as not set
    assert autocad_mac.keepalive_max() == 7200
    monkeypatch.setenv("ARCH_APPS_KEEPALIVE_MAX", "soon")         # not a number: not set
    assert autocad_mac.keepalive_max() == 7200


def test_host_app_defaults(monkeypatch):
    monkeypatch.setenv("ARCH_APPS_HOST", "app")
    assert autocad_mac.keepalive_max() == 900 and autocad_mac.idle_seconds() == 120
    monkeypatch.setenv("ARCH_APPS_KEEPALIVE_MAX", "300")          # the env var wins in any host
    assert autocad_mac.keepalive_max() == 300
    monkeypatch.setenv("ARCH_APPS_AUTOCAD_IDLE_SECONDS", "45")    # and so does the idle setting
    assert autocad_mac.idle_seconds() == 45
    monkeypatch.delenv("ARCH_APPS_HOST")
    monkeypatch.delenv("ARCH_APPS_KEEPALIVE_MAX")
    monkeypatch.delenv("ARCH_APPS_AUTOCAD_IDLE_SECONDS")
    assert autocad_mac.keepalive_max() == 7200 and autocad_mac.idle_seconds() == 600
