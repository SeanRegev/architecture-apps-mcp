"""AutoCAD for Mac: live mode's jobs, health checks and time limits, and the blue frame while it works."""
import os
import threading
import time

import pytest
from fakes.autocad import LiveLoop, fresh_computer

from arch_apps_mcp.connectors.autocad.mac import folder, limits, live
from arch_apps_mcp.connectors.autocad.mac.messages import NO_ANSWER
from arch_apps_mcp.core import settings
from arch_apps_mcp.core.errors import BridgeError
from arch_apps_mcp.glow import markers


@pytest.fixture(autouse=True)
def on_a_mac(tmp_path, monkeypatch):
    fresh_computer(monkeypatch, tmp_path, "mac")
    folder.create()


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(live, "HEARTBEAT_SECONDS", 0.5)
    monkeypatch.setattr(live, "KEEPALIVE_EVERY", 0.2)


@pytest.fixture
def loop():
    running = LiveLoop()
    yield running
    running.stop()


@pytest.fixture
def mode():
    return live.LiveMode()


def written_ago(name: str, seconds: float) -> None:
    then = time.time() - seconds
    os.utime(folder.path(name), (then, then))


def frame_shows(later: float = 0.0) -> bool:
    return markers.should_show(settings.HOME, "autocad", "mac", time.time() + later)


# ------------------------------------------------------------------ jobs
def test_one_job(mode, loop):
    assert mode.run('(command "_.LINE" "0,0" "1,0" "") ; a comment') == {
        "result": True, "changes": {"modelspace_entities": "10 -> 11"}}
    assert "; a comment" not in loop.jobs[-1] and not list(folder.path().glob("job-*"))
    with pytest.raises(BridgeError, match="AutoCAD reported an error: bad argument type: numberp"):
        mode.run("(boom)")


def test_a_long_job_is_not_mistaken_for_a_stop(mode, loop, monkeypatch):
    monkeypatch.setattr(live, "HEARTBEAT_SECONDS", 0.3)
    loop.slow = 1.0
    assert mode.run("(princ)", timeout=10)["result"] is True


def test_an_answer_that_never_comes(mode):
    folder.path("live.txt").write_text("2 1")
    with pytest.raises(BridgeError) as e:
        mode.run("(getpoint)", timeout=0.2)
    assert str(e.value) == NO_ANSWER and not list(folder.path().glob("job-*"))


@pytest.mark.parametrize("why,says", [("key pressed", r"\(key pressed\).*took AutoCAD back"),
                                      ("no work", r"\(no work\)\. Call the tool again")])
def test_handed_back_mid_task_says_why(mode, why, says):
    folder.path("live.txt").write_text("2 1")
    folder.path("stopped.txt").write_text(why)
    threading.Timer(0.2, folder.path("live.txt").unlink).start()
    with pytest.raises(BridgeError, match="handed back to the user before this step ran " + says):
        mode.run("(princ)", timeout=5)


def test_a_slow_moment_is_still_connected():
    assert not live.is_live()
    folder.path("live.txt").write_text("2 1")
    written_ago("live.txt", 8)
    assert live.is_live()
    written_ago("live.txt", 30)
    assert not live.is_live()


def test_handing_back(mode, loop):
    assert mode.hand_back() == {"live_mode": "off; AutoCAD is the user's again"}
    assert live.last_stop_reason() == "Claude finished"
    assert mode.hand_back() == {"live_mode": "already off"}
    folder.path("live.txt").write_text("2 1")      # AutoCAD doesn't react
    assert mode.hand_back(wait=0.1) == {"live_mode": "stopping; it ends within a few seconds"}


# ------------------------------------------------------------------ health checks keep live mode on
def test_health_checks_go_on_until_claude_is_done(mode, loop, quick):
    mode.run("(princ)", timeout=5)
    time.sleep(1.0)
    assert loop.jobs.count("T") >= 2                      # each check is a job: the wait resets
    assert mode.keepalive_state()["health_checks"] == "on, every 30 s"
    assert mode.keepalive_state()["last_health_check_seconds_ago"] is not None
    mode.hand_back()
    time.sleep(0.5)
    done = len(loop.jobs)
    time.sleep(0.5)
    assert len(loop.jobs) == done and mode.keepalive_state()["health_checks"] == "off"


def test_health_checks_stop_when_the_user_takes_autocad_back(mode, loop, quick):
    mode.run("(princ)", timeout=5)
    loop.stop()                                           # Esc: live mode ends
    folder.path("live.txt").unlink()
    time.sleep(1.0)
    assert mode.keepalive_state()["health_checks"] == "off"


def test_health_checks_end_some_time_after_the_last_step(mode, loop, quick, monkeypatch):
    monkeypatch.setenv("ARCH_APPS_KEEPALIVE_MAX", "900")
    mode.run("(princ)", timeout=5)
    mode._last_step = time.time() - 899                   # checks go on
    time.sleep(0.5)
    assert mode.keepalive_state()["health_checks"] == "on, every 30 s"
    mode._last_step = time.time() - 901                   # past 900 s: they stop
    time.sleep(0.6)
    assert mode.keepalive_state()["health_checks"] == "off"


def test_a_health_check_never_cuts_into_a_running_step(mode):
    with mode._lock:                                      # a real step is running
        assert mode.health_check() is True                # skipped, no second job sent
    assert not folder.path("pending.txt").exists()
    assert mode.health_check() is False                   # live mode is off


# ------------------------------------------------------------------ did Claude work in AutoCAD
def test_only_a_real_step_counts_as_work(mode, loop, monkeypatch):
    assert mode.health_check() is True and not mode.worked_here()
    mode.run("(princ)", timeout=5)
    mode.hand_back()
    assert mode.worked_here()                             # still known after handing back
    for why in live.USER_STOPS:
        folder.path("stopped.txt").write_text(why)
        assert not mode.worked_here()                     # the user took AutoCAD back
    folder.path("stopped.txt").unlink()
    monkeypatch.setattr(live, "WORKED_RECENTLY", 0)
    assert not mode.worked_here()                         # too long ago


# ------------------------------------------------------------------ the frame shows only while Claude works
def test_the_frame_shows_for_a_real_job_only(mode, loop):
    assert not frame_shows()                              # live mode alone
    assert mode.health_check() is True
    assert not folder.path("last-job.txt").exists() and not frame_shows()
    mode.run("(princ)", timeout=5)
    assert frame_shows(markers.LINGER - 1) and not frame_shows(markers.LINGER + 1)


@pytest.mark.parametrize("busy,shows", [("job-ab12cd34ef.busy", True), ("job-check-ab12cd34ef.busy", False)])
def test_the_frame_while_a_job_runs(busy, shows):
    folder.path("live.txt").write_text("2 1")
    folder.path(busy).write_text("1")
    assert frame_shows() is shows
    written_ago("live.txt", 60)                           # quiet heartbeat during a long job
    assert frame_shows() is shows


# ------------------------------------------------------------------ how long live mode lasts
@pytest.mark.parametrize("value,seconds", [("900", 900), ("10", 60), ("99999", 7200), ("", 7200), ("soon", 7200)])
def test_keepalive_setting(monkeypatch, value, seconds):
    monkeypatch.setenv("ARCH_APPS_KEEPALIVE_MAX", value)
    assert limits.keepalive_max() == seconds


@pytest.mark.parametrize("value,seconds", [("", 600), ("45", 45), ("2", 5), ("99999", 3600), ("soon", 600)])
def test_idle_setting(mode, loop, monkeypatch, value, seconds):
    monkeypatch.setenv("ARCH_APPS_AUTOCAD_IDLE_SECONDS", value)
    mode.run("(princ)", timeout=5)                        # every job tells AutoCAD
    assert folder.read("idle.txt") == f"{seconds}\n"


def test_shorter_under_parti(monkeypatch):
    monkeypatch.setenv("ARCH_APPS_HOST", "app")
    assert (limits.idle_seconds(), limits.keepalive_max()) == (120, 900)
    monkeypatch.setenv("ARCH_APPS_KEEPALIVE_MAX", "300")  # the user's own settings win in any host
    monkeypatch.setenv("ARCH_APPS_AUTOCAD_IDLE_SECONDS", "45")
    assert (limits.idle_seconds(), limits.keepalive_max()) == (45, 300)


def test_autocad_comes_back_sooner_once_claude_can_return_by_itself(monkeypatch):
    folder.path("knock-ok.txt").write_text("yes")
    monkeypatch.setenv("ARCH_APPS_AUTOCAD_IDLE_SECONDS", "600")  # what the extension always sends
    assert (limits.idle_seconds(), limits.keepalive_max()) == (60, 120)
    monkeypatch.setenv("ARCH_APPS_AUTOCAD_IDLE_SECONDS", "900")  # the user's own choice
    assert limits.idle_seconds() == 900
