"""Keeping the apps and the project in step (versions/sync.py), with made-up apps: the rules that hold
for every app. What each real app does is tested in tests/connectors/."""
import json
import time

import pytest
from fakes.connector import FakeConnector, install

from arch_apps_mcp.connectors import base
from arch_apps_mcp.connectors.base import CantAsk, Reloaded, Saved, ToReload
from arch_apps_mcp.core import settings
from arch_apps_mcp.core.errors import BridgeError
from arch_apps_mcp.tools import project as tools
from arch_apps_mcp.versions import project, sync

EMPTY = {"saved": [], "failed": [], "skipped": []}
NOTHING_RELOADED = {"reloaded": [], "closed": [], "failed": [], "skipped": []}


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_READ_ONLY", raising=False)


@pytest.fixture
def draw(monkeypatch):
    """The first of two apps, both open without documents."""
    app = FakeConnector("draw", "Draw")
    install(monkeypatch, app, FakeConnector("model", "Model Pro"))
    return app


@pytest.fixture
def model(draw):
    return sync.registry.get("model")


@pytest.fixture
def proj(tmp_path):
    """A project folder with two drawings, both saved in a first version."""
    root = tmp_path / "Villa"
    (root / "plans").mkdir(parents=True)
    (root / "plans" / "ground.dwg").write_bytes(b"ground v1")
    (root / "board.ai").write_bytes(b"board v1")
    project.init(str(root), "Villa")
    project.commit(str(root), "first")
    return root


@pytest.fixture
def short_limits(monkeypatch):
    monkeypatch.setattr(sync, "ASK_SECONDS", 1.0)
    monkeypatch.setattr(sync, "WORK_SECONDS", 1.0)
    monkeypatch.setattr(sync, "_GRACE", 0.0)


def activity_log() -> str:
    file = settings.HOME / "logs" / "activity.log"
    return file.read_text(encoding="utf-8") if file.exists() else ""


def reasons(out: dict) -> dict:
    return {f["path"]: f["reason"] for f in out["failed"]}


# ------------------------------------------------------------------ which documents count
def test_a_closed_app_is_not_mentioned_or_asked(draw, model, proj):
    draw.running = model.running = False
    assert sync.open_documents(str(proj)) == {"documents": [], "skipped": []}
    assert sync.save_documents(str(proj)) == EMPTY
    assert sync.reload_documents(str(proj), ["board.ai"]) == NOTHING_RELOADED
    assert draw.asked("documents") == model.asked("documents") == 0


def test_only_this_projects_documents_in_the_order_of_the_apps(draw, model, proj, tmp_path):
    model.add(proj / "house.rvt", unsaved=True)
    draw.add(tmp_path / "elsewhere.dwg", unsaved=True)
    draw.add(tmp_path / "Villa 2" / "plan.dwg", unsaved=True)
    draw.add(proj / "plans" / "ground.dwg", unsaved=True)
    draw.add(proj / "board.ai")
    assert sync.open_documents(str(proj)) == {"skipped": [], "documents": [
        {"app": "draw", "path": "plans/ground.dwg", "unsaved": True},
        {"app": "draw", "path": "board.ai", "unsaved": False},
        {"app": "model", "path": "house.rvt", "unsaved": True}]}
    assert sync.unsaved_documents(str(proj)) == [
        {"app": "draw", "path": "plans/ground.dwg"}, {"app": "model", "path": "house.rvt"}]


@pytest.mark.parametrize("files,found", [
    (None, 2), (["."], 2), (["plans"], 1), (["PLANS\\ground.dwg"], 1), (["./board.ai"], 1), (["plan"], 0),
    ([], 0)])
def test_only_the_files_asked_for(draw, proj, files, found):
    draw.add(proj / "plans" / "ground.dwg", unsaved=True)
    draw.add(proj / "board.ai", unsaved=True)
    assert len(sync.unsaved_documents(str(proj), files)) == found


def test_files_can_be_full_paths(draw, proj, tmp_path):
    draw.add(proj / "plans" / "ground.dwg", unsaved=True)
    assert sync.unsaved_documents(str(proj), [str(tmp_path / "x"), str(proj / "plans")])
    assert not sync.unsaved_documents(str(proj), [str(tmp_path / "x")])


def test_a_file_that_is_open_in_two_apps_is_handled_in_both(draw, model, proj):
    a, b = draw.add(proj / "board.ai", unsaved=True), model.add(proj / "board.ai", unsaved=True)
    both = [{"app": "draw", "path": "board.ai"}, {"app": "model", "path": "board.ai"}]
    assert sync.unsaved_documents(str(proj)) == both
    assert sync.save_documents(str(proj))["saved"] == both and a.saves == b.saves == 1
    assert sync.reload_documents(str(proj), ["board.ai"])["reloaded"] == both


def test_a_file_that_is_open_twice_in_one_app_counts_once(draw, proj):
    draw.add(proj / "board.ai", unsaved=True)
    draw.add(str(proj) + "/plans/../board.ai", unsaved=True)
    assert sync.unsaved_documents(str(proj)) == [{"app": "draw", "path": "board.ai"}]


def test_paths_are_spelled_as_on_disk(draw, proj):
    draw.add(str(proj).upper() + "/PLANS/GROUND.DWG", unsaved=True)
    assert sync.unsaved_documents(str(proj)) == [{"app": "draw", "path": "plans/ground.dwg"}]


def test_the_project_folder_itself_and_its_history_are_not_documents(draw, proj):
    draw.add(proj)
    draw.add(proj / ".archgit" / "HEAD")
    assert sync.open_documents(str(proj))["documents"] == []


def test_relative_paths(tmp_path):
    root = tmp_path.resolve()
    assert sync._rel(root, None) is None and sync._rel(root, "\x00bad") is None
    assert sync._rel(root, str(tmp_path / "New Folder" / "a.dwg")) == "New Folder/a.dwg"
    assert sync._real_case(root / "missing", ["x"]) == "x"


def test_a_folder_that_cannot_be_read_as_a_path(draw, monkeypatch):
    monkeypatch.setattr(sync, "_resolve", lambda path: None)
    assert sync.open_documents("x") == {"documents": [], "skipped": []}
    assert sync.reload_documents("x", ["a"]) == NOTHING_RELOADED and draw.calls == []


# ------------------------------------------------------------------ an app that can't be asked
@pytest.mark.parametrize("method", ["reachable", "documents"])
@pytest.mark.parametrize("error,reason", [
    (CantAsk("Connect it first, then try again."), "Connect it first, then try again."),
    (BridgeError("Draw is showing a dialog."), "Draw is showing a dialog."),
    (BridgeError("no connection"), "Draw didn't answer: no connection"),
])
def test_it_is_skipped_with_a_reason_and_the_others_go_on(draw, model, proj, method, error, reason):
    draw.fail[method] = error
    draw.add(proj / "plans" / "ground.dwg", unsaved=True)
    model.add(proj / "board.ai", unsaved=True)
    skipped = [{"app": "draw", "reason": reason}]
    assert sync.open_documents(str(proj)) == {"skipped": skipped, "documents": [
        {"app": "model", "path": "board.ai", "unsaved": True}]}
    assert sync.save_documents(str(proj)) == {"failed": [], "skipped": skipped,
                                             "saved": [{"app": "model", "path": "board.ai"}]}
    assert sync.reload_documents(str(proj), ["board.ai", "plans/ground.dwg"]) == {
        "failed": [], "closed": [], "skipped": skipped, "reloaded": [{"app": "model", "path": "board.ai"}]}
    assert "FAILED" not in activity_log()  # a known problem, already in words


@pytest.mark.parametrize("error,reason", [(KeyError("x"), "'x'"), (ValueError(""), "ValueError")])
def test_an_unexpected_error_is_also_written_down(draw, proj, error, reason):
    draw.fail["documents"] = error
    assert sync.open_documents(str(proj))["skipped"] == [
        {"app": "draw", "reason": f"Draw didn't answer: {reason}"}]
    assert "draw | documents FAILED" in activity_log() and type(error).__name__ in activity_log()


# ------------------------------------------------------------------ time limits
def test_the_limits_are_the_connectors_own():
    assert (sync.ASK_SECONDS, sync.WORK_SECONDS) == (base.ASK_SECONDS, base.WORK_SECONDS) == (10, 120)
    assert sync._GRACE == 2


@pytest.fixture
def limits(monkeypatch):
    """The time limit of every question to an app, in order."""
    seen = []

    def run(fn, seconds):
        seen.append(seconds)
        return fn()

    monkeypatch.setattr(sync, "run_with_limit", run)
    return seen


def test_every_question_has_its_limit(draw, model, proj, limits):
    model.running = False
    draw.add(proj / "plans" / "ground.dwg", unsaved=True)
    draw.add(proj / "board.ai", unsaved=True)
    sync.save_documents(str(proj))
    assert limits == [12, 12, 12, 122]  # Draw is open, which documents; Model is closed; save
    limits.clear()
    sync.reload_documents(str(proj), ["plans", "board.ai"])
    assert limits == [12, 12, 12, 2 * 120 + 2 * 10 + 2]  # more time when there is more to reopen
    limits.clear()
    sync.version_before_change("draw")
    assert limits == [12]


STUCK = "Draw didn't answer within 1 seconds. It may be busy or showing a dialog; ask the user to look at Draw."


@pytest.mark.parametrize("method", ["reachable", "documents"])
def test_an_app_that_hangs_is_skipped(draw, proj, short_limits, method):
    draw.delay[method] = 3
    started = time.monotonic()
    assert sync.open_documents(str(proj))["skipped"] == [{"app": "draw", "reason": STUCK}]
    assert time.monotonic() - started < 2.9


def test_a_save_that_hangs_fails_its_documents(draw, model, proj, short_limits):
    draw.add(proj / "plans" / "ground.dwg", unsaved=True)
    model.add(proj / "board.ai", unsaved=True)
    draw.delay["save"] = 3
    out = sync.save_documents(str(proj))
    assert reasons(out) == {"plans/ground.dwg": STUCK}
    assert out["saved"] == [{"app": "model", "path": "board.ai"}]


def test_a_reload_that_hangs_fails_its_documents(draw, proj, short_limits):
    draw.add(proj / "board.ai")
    draw.delay["reload"] = 5
    assert reasons(sync.reload_documents(str(proj), ["board.ai"])) == {
        "board.ai": f"{STUCK} board.ai wasn't reopened: close and reopen it in Draw to see the restored version."}


# ------------------------------------------------------------------ saving
def test_only_unsaved_documents_of_the_project_are_saved(draw, proj, tmp_path):
    ground = draw.add(proj / "plans" / "ground.dwg", unsaved=True)
    clean = draw.add(proj / "board.ai")
    outside = draw.add(tmp_path / "elsewhere.dwg", unsaved=True)
    assert sync.save_documents(str(proj)) == {**EMPTY, "saved": [{"app": "draw", "path": "plans/ground.dwg"}]}
    assert (ground.saves, clean.saves, outside.saves) == (1, 0, 0) and outside.unsaved
    assert ("save", [ground.path]) in draw.calls


def test_nothing_unsaved_asks_for_no_save(draw, proj):
    draw.add(proj / "board.ai")
    assert sync.save_documents(str(proj)) == EMPTY and draw.asked("save") == 0


def test_each_document_that_was_not_saved_says_why(draw, proj):
    draw.add(proj / "board.ai", unsaved=True)
    draw.add(proj / "locked.dwg", unsaved=True, save_error="it is open read-only.")
    silent = draw.add(proj / "silent.dwg", unsaved=True)
    gone = draw.add(proj / "gone.dwg", unsaved=True)
    real = draw._save

    def save(doc):
        return Saved("/somewhere/else.dwg", True) if doc is gone else \
            Saved(doc.path, False) if doc is silent else real(doc)

    draw._save = save
    out = sync.save_documents(str(proj))
    assert out["saved"] == [{"app": "draw", "path": "board.ai"}]
    assert reasons(out) == {
        "locked.dwg": "Draw couldn't save locked.dwg: it is open read-only. Ask the user to save it there.",
        "silent.dwg": "Draw couldn't save silent.dwg: no reason given. Ask the user to save it there.",
        "gone.dwg": "Draw no longer has gone.dwg open as it was, so it wasn't saved. "
                    "Ask the user to check it there."}


def test_a_document_answered_twice_counts_once(draw, proj):
    doc = draw.add(proj / "board.ai", unsaved=True)
    draw.answers["save"] = [Saved(doc.path, True), Saved(doc.path, False, "no")]
    assert sync.save_documents(str(proj)) == {**EMPTY, "saved": [{"app": "draw", "path": "board.ai"}]}


def test_an_app_that_breaks_while_saving_fails_its_documents(draw, proj):
    draw.add(proj / "board.ai", unsaved=True)
    draw.fail["save"] = RuntimeError("socket exploded")
    assert reasons(sync.save_documents(str(proj))) == {"board.ai": "Draw didn't answer: socket exploded"}
    assert "draw | save FAILED" in activity_log()


# ------------------------------------------------------------------ what an app does around saving
@pytest.mark.parametrize("files", [None, ["board.ai"]])
def test_every_app_is_told_before_and_after_saving(draw, model, proj, files):
    draw.running = False  # it may have to be connected first, so it is told even when it isn't reachable
    model.add(proj / "board.ai", unsaved=True)
    sync.save_documents(str(proj), files)
    assert draw.calls == [("saving", files), ("reachable",), ("saved",)]
    assert [c[0] for c in model.calls] == ["saving", "reachable", "documents", "save", "saved"]
    assert model.calls[0] == ("saving", files)


@pytest.mark.parametrize("step,action", [("saving", "before saving"), ("saved", "after saving")])
def test_trouble_around_saving_never_stops_it(draw, model, proj, step, action):
    draw.fail[step] = BridgeError("no")
    draw.add(proj / "board.ai", unsaved=True)
    assert sync.save_documents(str(proj)) == {**EMPTY, "saved": [{"app": "draw", "path": "board.ai"}]}
    assert model.asked("saved") == 1 and f"draw | {action} FAILED" in activity_log()


def test_looking_and_reloading_dont_use_the_saving_step(draw, proj):
    draw.add(proj / "board.ai")
    sync.open_documents(str(proj))
    sync.unsaved_documents(str(proj))
    sync.reload_documents(str(proj), ["board.ai"])
    assert draw.asked("saving") == 0


# ------------------------------------------------------------------ reloading
def test_files_that_changed_are_reopened_and_missing_ones_closed(draw, proj):
    ground = draw.add(proj / "plans" / "ground.dwg")
    gone = draw.add(proj / "gone.dwg")
    draw.add(proj / "board.ai")
    out = sync.reload_documents(str(proj), ["plans/ground.dwg", "gone.dwg", "never-open.dwg"])
    assert out == {**NOTHING_RELOADED, "reloaded": [{"app": "draw", "path": "plans/ground.dwg"}],
                   "closed": [{"app": "draw", "path": "gone.dwg"}]}
    assert ("reload", [ToReload(ground.path, True), ToReload(gone.path, False)]) in draw.calls


def test_nothing_changed_asks_no_app(draw, proj):
    draw.add(proj / "board.ai")
    assert sync.reload_documents(str(proj), []) == NOTHING_RELOADED
    assert draw.calls == []


def test_the_user_is_told_what_to_do_with_each_document_that_was_not_reloaded(draw, proj):
    for name in ("busy.dwg", "front.dwg", "stuck.dwg"):
        (proj / name).write_bytes(b"x")
    busy = draw.add(proj / "busy.dwg", unsaved=True)
    draw.add(proj / "front.dwg", by_hand=True)
    draw.add(proj / "gone.dwg", by_hand=True)
    draw.add(proj / "stuck.dwg", reload_error="the file is locked")
    out = sync.reload_documents(str(proj), ["busy.dwg", "front.dwg", "gone.dwg", "stuck.dwg"])
    assert out["reloaded"] == out["closed"] == []
    assert reasons(out) == {
        "busy.dwg": "busy.dwg has unsaved changes in Draw, so it was left as it is (nothing was lost). "
                    "It doesn't show the restored version: ask the user to close it in Draw without "
                    "saving and open it again, or to save it if they want to keep those changes.",
        "front.dwg": "Close and reopen front.dwg in Draw to see the restored version.",
        "gone.dwg": "gone.dwg isn't in this version any more: ask the user to close it in Draw without saving.",
        "stuck.dwg": "Draw couldn't reopen stuck.dwg (the file is locked). Close and reopen stuck.dwg in Draw "
                     "to see the restored version."}
    assert busy in draw.docs and busy.unsaved and busy.saves == 0


def test_unsaved_work_is_never_closed_or_saved_over_a_file_that_is_gone(draw, proj):
    doc = draw.add(proj / "gone.dwg", unsaved=True)
    out = sync.reload_documents(str(proj), ["gone.dwg"])
    assert "nothing was lost" in reasons(out)["gone.dwg"]
    assert doc in draw.docs and doc.saves == 0 and not (proj / "gone.dwg").exists()


def test_an_app_that_breaks_while_reloading(draw, model, proj):
    draw.add(proj / "board.ai")
    model.add(proj / "board.ai")
    draw.fail["reload"] = BridgeError("Draw didn't answer in time.")
    out = sync.reload_documents(str(proj), ["board.ai"])
    assert reasons(out) == {"board.ai": "Draw didn't answer in time. board.ai wasn't reopened: close and reopen "
                                        "it in Draw to see the restored version."}
    assert out["reloaded"] == [{"app": "model", "path": "board.ai"}]


def test_answers_about_other_documents_are_ignored(draw, proj):
    draw.add(proj / "board.ai")
    draw.answers["reload"] = [Reloaded("/somewhere/else.dwg", "reloaded")]
    out = sync.reload_documents(str(proj), ["board.ai"])
    assert out["reloaded"] == [] and out["failed"] == []


# ------------------------------------------------------------------ look-only mode
def test_look_only_mode_looks_but_never_saves_or_reloads(draw, proj, monkeypatch):
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    doc = draw.add(proj / "board.ai", unsaved=True)
    for change in (lambda: tools.project_save(str(proj), "x"),
                   lambda: tools.project_versions(str(proj), "restore", version="HEAD"),
                   lambda: tools.project_versions(str(proj), "undo_last")):
        with pytest.raises(BridgeError, match="read-only"):
            change()
    assert draw.calls == [] and doc.unsaved and len(project.log(str(proj))) == 1
    assert sync.open_documents(str(proj))["documents"] and sync.unsaved_documents(str(proj))
    assert {c[0] for c in draw.calls} == {"reachable", "documents"}


# ------------------------------------------------------------------ 2B: a version before the AI's change
def _auto_versions(proj):
    return [v for v in project.log(str(proj)) if v["message"] == sync.AUTO_MESSAGE]


@pytest.fixture
def ground(draw, proj):
    """The drawing in front in Draw, with changes of the user on disk."""
    file = proj / "plans" / "ground.dwg"
    draw.add(file)
    file.write_bytes(b"ground v2 (user)")
    return file


def test_the_file_is_kept_once_per_version(draw, model, proj, ground):
    (proj / "board.ai").write_bytes(b"board v2 (user)")
    auto = sync.version_before_change("draw")
    [v] = _auto_versions(proj)
    assert auto == {"auto_version": v["short"], "file": "plans/ground.dwg", "project": "Villa"}
    assert v["author"].startswith("Claude (automatic)")
    assert v["changed"] == ["plans/ground.dwg"]  # only that file: the other change stays unsaved
    assert project.status(str(proj))["changed"] == ["board.ai"]
    assert draw.asked("save") == 0  # what is on disk is what gets kept
    # the AI keeps working (and its changes reach the disk): no more automatic versions
    ground.write_bytes(b"ground v3 (claude)")
    assert sync.version_before_change("draw") is None
    assert json.loads((proj / ".archgit" / "auto_versions.json").read_text())  # remembered
    # another drawing still gets its own one, and the first one is still remembered after it
    model.add(proj / "board.ai")
    assert sync.version_before_change("model")["file"] == "board.ai"
    assert sync.version_before_change("draw") is None
    # after the user saves a version, the next AI change gets a new automatic version
    project.commit(str(proj), "user's version")
    ground.write_bytes(b"ground v4 (user)")
    assert sync.version_before_change("draw")["file"] == "plans/ground.dwg"
    assert len(_auto_versions(proj)) == 3


def test_the_name_of_the_app_can_be_written_loosely(ground):
    assert sync.version_before_change(" Draw ")["file"] == "plans/ground.dwg"


def test_a_file_that_did_not_change_or_is_gone_needs_no_version(draw, proj):
    draw.add(proj / "board.ai")
    assert sync.version_before_change("draw") is None and _auto_versions(proj) == []
    (proj / "board.ai").unlink()
    assert sync.version_before_change("draw") is None


def test_every_option_has_its_own_automatic_version(proj, ground):
    assert sync.version_before_change("draw")["file"] == "plans/ground.dwg"
    project.create_branch(str(proj), "Option B")                # from the automatic version
    ground.write_bytes(b"option B change")
    assert sync.version_before_change("draw")["file"] == "plans/ground.dwg"
    ground.write_bytes(b"option B more")
    assert sync.version_before_change("draw") is None
    project.commit(str(proj), "B saved by the user")
    project.switch(str(proj), "main")
    ground.write_bytes(b"main again")
    assert sync.version_before_change("draw") is None           # main's entry was kept
    assert sync._base_version(proj) != "none"


def test_a_project_without_versions(draw, tmp_path):
    root = tmp_path / "New"
    root.mkdir()
    (root / "site.dwg").write_bytes(b"s")
    (root / "notes.txt").write_bytes(b"n")
    (root / "x.tmp").write_bytes(b"x")
    project.init(str(root), "New")
    draw.add(root / "x.tmp")                                    # ignored by the project
    assert sync.version_before_change("draw") is None
    draw.add(root / "site.dwg", active=True)
    assert sync.version_before_change("draw")["file"] == "site.dwg"
    [v] = project.log(str(root))
    assert v["added"] == ["site.dwg"] and project.status(str(root))["added"] == ["notes.txt"]
    assert sync._base_version(root) == "none"                   # only automatic ones so far
    (root / "site.dwg").write_bytes(b"s2")
    assert sync.version_before_change("draw") is None


def test_nothing_to_keep(draw, proj, tmp_path):
    assert sync.version_before_change("sketchup") is None       # no such app
    assert sync.version_before_change("draw") is None           # no document
    (tmp_path / "loose.dwg").write_bytes(b"x")
    (proj / "temp.tmp").write_bytes(b"x")
    for path in ("", tmp_path / "loose.dwg", proj / "missing.dwg", proj / "temp.tmp",
                 proj / ".archgit" / "HEAD", "\x00bad"):
        draw.add(path, active=True)
        assert sync.version_before_change("draw") is None, path
    draw.running = False
    assert sync.version_before_change("draw") is None
    assert _auto_versions(proj) == [] and "FAILED" not in activity_log()


def test_an_app_that_cannot_say_which_document_is_active(draw, ground, short_limits):
    draw.fail["active_document"] = BridgeError("Draw isn't connected.")
    assert sync.version_before_change("draw") is None and "FAILED" not in activity_log()
    draw.fail["active_document"] = RuntimeError("bridge crashed")
    assert sync.version_before_change("draw") is None
    assert "draw | automatic version FAILED" in activity_log() and "bridge crashed" in activity_log()
    draw.fail.clear()
    draw.delay["active_document"] = 3
    started = time.monotonic()
    assert sync.version_before_change("draw") is None and time.monotonic() - started < 2.9


def test_a_problem_with_the_version_never_stops_the_work(proj, ground, monkeypatch):
    def full(*args, **kw):
        raise RuntimeError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(project, "commit", full)
        assert sync.version_before_change("draw") is None
    assert "disk full" in activity_log()
    memory = proj / ".archgit" / "auto_versions.json"
    memory.write_text("[1, 2]")                                 # damaged memory file
    assert sync._auto_read(proj) == {}
    memory.write_text("{not json")
    assert sync.version_before_change("draw")["file"] == "plans/ground.dwg"
