"""Phase 2 wiring in server.py, with apps_sync, version_pictures, project_folder and the version
engine replaced by recorders: the tools call the Phase 2 steps in the right order, with the right
arguments, refuse when work in an app would be lost, and a failing extra step never breaks the
user's action."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import adobe, apps_sync, autocad, project, revit, rhino, server, version_pictures  # noqa: E402
from arch_apps_mcp.core import settings  # noqa: E402
from arch_apps_mcp import project_folder as folders  # noqa: E402
from arch_apps_mcp.core.errors import BridgeError  # noqa: E402

ROOT_DIR = "/work/Villa"
SAVED = {"id": "a" * 40, "short": "aaaaaaaa", "message": "m", "branch": "main", "date": "d",
         "author": "u", "added": ["new.dwg"], "changed": ["model.3dm", "a.dwg"], "deleted": ["old.dwg"]}


@pytest.fixture
def rec(tmp_path, monkeypatch):
    """Everything recorded in one ordered list: (step, args)."""
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_READ_ONLY", raising=False)
    calls: list[tuple] = []
    st = {"root": ROOT_DIR, "unsaved": [], "engine": {}, "pictures_raise": None, "auto": None,
          "auto_raise": None}

    monkeypatch.setattr(project, "find_project", lambda path: st["root"])

    def save_documents(root, files=None):
        calls.append(("save_documents", root, files))
        return {"saved": [{"app": "rhino", "path": "model.3dm"}], "failed": [], "skipped": []}

    def unsaved_documents(root, files=None):
        calls.append(("unsaved_documents", root, files))
        return [d for d in st["unsaved"] if files is None or d["path"] in files]

    def reload_documents(root, files):
        calls.append(("reload_documents", root, list(files)))
        return {"reloaded": [{"app": "autocad", "path": f} for f in files], "closed": [], "failed": [],
                "skipped": []}

    def capture_for_version(root, cid, files):
        calls.append(("capture_for_version", root, cid, list(files)))
        if st["pictures_raise"] is not None:
            raise st["pictures_raise"]
        return {"pictures": [{"file": f, "app": "rhino"} for f in files], "skipped": []}

    def version_before_change(app):
        calls.append(("version_before_change", app))
        if st["auto_raise"] is not None:
            raise st["auto_raise"]
        return st["auto"]

    monkeypatch.setattr(apps_sync, "save_documents", save_documents)
    monkeypatch.setattr(apps_sync, "unsaved_documents", unsaved_documents)
    monkeypatch.setattr(apps_sync, "reload_documents", reload_documents)
    monkeypatch.setattr(apps_sync, "version_before_change", version_before_change)
    monkeypatch.setattr(server.autocad.mac, "ensure_live", lambda: None)  # on a Mac: already connected
    monkeypatch.setattr(version_pictures, "capture_for_version", capture_for_version)

    def engine(name, default):
        def f(*a, **kw):
            calls.append((name, a, kw))
            return st["engine"].get(name, default)
        return f

    for name, default in {
        "commit": SAVED, "init": {"project": "Villa", "root": ROOT_DIR, "branch": "main", "files": []},
        "status": {"project": "Villa"},
        "restore": {"restored": ["a.dwg"], "deleted": ["b.dwg"], "from": "1234abcd", "put_aside": None},
        "revert": {"commit": {**SAVED, "added": ["back.dwg"], "changed": ["a.dwg"], "deleted": ["x.dwg"]},
                   "conflicts": ["later.dwg"], "reverted": "1234abcd"},
        "create_branch": {"branch": "B", "from": "1234abcd", "switched": True},
        "switch": {"branch": "B", "head": "1234abcd", "written": ["a.dwg", "plans/p.dwg"],
                   "deleted": ["gone.3dm"], "put_aside": None},
        "delete_branch": {"deleted": "B", "head": "1234abcd"},
        "tag": {"tag": "ok", "id": "a" * 40, "short": "aaaaaaaa", "message": ""},
        "stash_save": {"index": 0, "message": "m", "files": ["a.dwg", "c.indd"]},
        "stash_pop": {"restored": ["a.dwg"], "conflicts": []},
        "undo_last_operation": {"undone": {"n": 3, "op": "switch", "summary": "s"},
                                "files_changed": ["model.3dm", "z.dwg"]},
    }.items():
        monkeypatch.setattr(project, name, engine(name, default))

    for name in ("check_folder", "plan", "load_plan", "apply_plan", "undo_plan"):
        def f(*a, _n=name, **kw):
            calls.append((_n, a, kw))
            if _n == "load_plan":
                return {"plan_id": a[0], "source": "/work/Downloads", "target": "/work/Downloads/Villa",
                        "move": ["villa.pdf"], "copy": [{"file": "villa.dwg", "reason": "links"}],
                        "leave": ["other.docx"], "summary": "s", "applied": False, "undone": False}
            return {"fn": _n}
        monkeypatch.setattr(folders, name, f)

    return calls, st


def steps(calls):
    return [c[0] for c in calls]


def activity() -> str:
    f = settings.HOME / "logs" / "activity.log"
    return f.read_text(encoding="utf-8") if f.exists() else ""


# ================================================================== project_save

def test_save_saves_open_documents_before_committing_and_takes_pictures_after(rec):
    calls, _ = rec
    out = server.project_save("/work/Villa/model.3dm", "stairs moved")
    assert steps(calls) == ["save_documents", "commit", "capture_for_version"]
    assert calls[0][1:] == (ROOT_DIR, None)
    assert calls[2][1:] == (ROOT_DIR, SAVED["id"], ["a.dwg", "model.3dm", "new.dwg"])  # added+changed
    assert out["id"] == SAVED["id"]
    assert out["apps"]["saved"] == [{"app": "rhino", "path": "model.3dm"}]
    assert out["pictures"]["pictures"]


def test_save_passes_the_chosen_files_to_the_apps(rec):
    calls, _ = rec
    server.project_save("/work/Villa", "only the plan", files=["a.dwg"])
    assert calls[0] == ("save_documents", ROOT_DIR, ["a.dwg"])
    assert calls[1][0] == "commit" and calls[1][1][2] == ["a.dwg"]


def test_picture_failure_never_fails_the_save(rec):
    calls, st = rec
    st["pictures_raise"] = RuntimeError("Rhino crashed while capturing")
    out = server.project_save("/work/Villa", "m")
    assert out["id"] == SAVED["id"]
    assert out["pictures"]["pictures"] == []
    assert {s["file"] for s in out["pictures"]["skipped"]} == {"a.dwg", "model.3dm", "new.dwg"}
    assert "Rhino crashed" in out["pictures"]["skipped"][0]["reason"]


def test_picture_bridge_error_never_fails_the_save(rec):
    _, st = rec
    st["pictures_raise"] = BridgeError("no app")
    assert server.project_save("/work/Villa", "m")["id"] == SAVED["id"]


def test_starting_a_project_saves_documents_then_commits_then_pictures(rec):
    calls, st = rec
    st["root"] = None
    out = server.project_save("/work/Villa/model.3dm", "first", start_project="Villa")
    assert steps(calls) == ["init", "save_documents", "commit", "capture_for_version"]
    assert calls[1][1] == ROOT_DIR and calls[3][1] == ROOT_DIR
    assert out["saved"]["id"] == SAVED["id"] and "pictures" in out and "apps" in out


def test_starting_a_project_with_nothing_to_commit_takes_no_pictures(rec, monkeypatch):
    calls, st = rec
    st["root"] = None

    def nothing(*a, **kw):
        raise project.ProjectError("Nothing has changed since the last version")

    monkeypatch.setattr(project, "commit", nothing)
    out = server.project_save("/work/Villa", "first", start_project="Villa")
    assert out["saved"] is None and "capture_for_version" not in steps(calls)


def test_failed_commit_takes_no_pictures(rec, monkeypatch):
    calls, _ = rec

    def nothing(*a, **kw):
        raise project.ProjectError("Nothing has changed")

    monkeypatch.setattr(project, "commit", nothing)
    with pytest.raises(BridgeError):
        server.project_save("/work/Villa", "m")
    assert steps(calls) == ["save_documents"]


def test_save_in_read_only_mode_touches_no_app(rec, monkeypatch):
    calls, _ = rec
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError, match="read-only"):
        server.project_save("/work/Villa", "m")
    assert calls == []


# ================================================================== project_versions: refuse

FILE_CHANGING = [
    ("restore", {"version": "1234abcd"}),
    ("undo_version", {"version": "1234abcd"}),
    ("switch_option", {"name": "B"}),
    ("new_option", {"name": "B"}),
    ("put_aside", {}),
    ("bring_back", {"version": "0"}),
    ("undo_last", {}),
]
ENGINE_OF = {"restore": "restore", "undo_version": "revert", "switch_option": "switch",
             "new_option": "create_branch", "put_aside": "stash_save", "bring_back": "stash_pop",
             "undo_last": "undo_last_operation", "approve": "tag", "delete_option": "delete_branch"}


@pytest.mark.parametrize("action, kw", FILE_CHANGING)
def test_file_changing_action_refused_while_a_document_has_unsaved_changes(rec, action, kw):
    calls, st = rec
    st["unsaved"] = [{"app": "rhino", "path": "model.3dm"}]
    with pytest.raises(BridgeError) as e:
        server.project_versions("/work/Villa", action, **kw)
    msg = str(e.value)
    assert "model.3dm" in msg and "rhino" in msg
    assert ENGINE_OF[action] not in steps(calls)  # nothing changed on disk
    assert "reload_documents" not in steps(calls)


@pytest.mark.parametrize("action, kw", FILE_CHANGING)
def test_refusal_names_every_unsaved_document(rec, action, kw):
    _, st = rec
    st["unsaved"] = [{"app": "rhino", "path": "model.3dm"}, {"app": "autocad", "path": "plans/a.dwg"}]
    with pytest.raises(BridgeError) as e:
        server.project_versions("/work/Villa", action, **kw)
    for word in ("model.3dm", "rhino", "plans/a.dwg", "autocad"):
        assert word in str(e.value)


@pytest.mark.parametrize("action, kw", [("approve", {"name": "client ok"}), ("delete_option", {"name": "B"})])
def test_approve_and_delete_option_are_not_refused_for_unsaved_documents(rec, action, kw):
    calls, st = rec
    st["unsaved"] = [{"app": "rhino", "path": "model.3dm"}]
    server.project_versions("/work/Villa", action, **kw)
    assert ENGINE_OF[action] in steps(calls)
    assert "reload_documents" not in steps(calls)


@pytest.mark.parametrize("action, kw", FILE_CHANGING)
def test_unsaved_check_happens_before_the_engine_runs(rec, action, kw):
    calls, _ = rec
    server.project_versions("/work/Villa", action, **kw)
    s = steps(calls)
    assert s.index("unsaved_documents") < s.index(ENGINE_OF[action])
    assert calls[s.index("unsaved_documents")][1] == ROOT_DIR


def test_outside_a_project_no_app_check_and_no_reload(rec, monkeypatch):
    calls, st = rec
    st["root"] = None
    st["unsaved"] = [{"app": "rhino", "path": "model.3dm"}]
    monkeypatch.setattr(project, "restore", lambda *a, **kw: (_ for _ in ()).throw(
        project.ProjectError("This folder isn't a project.")))
    with pytest.raises(BridgeError, match="isn't a project"):
        server.project_versions("/elsewhere", "restore", version="HEAD")
    assert "unsaved_documents" not in steps(calls) and "reload_documents" not in steps(calls)


def test_read_only_mode_blocks_before_any_app_is_asked(rec, monkeypatch):
    calls, _ = rec
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError, match="read-only"):
        server.project_versions("/work/Villa", "restore", version="HEAD")
    assert calls == []


# ================================================================== project_versions: reload

@pytest.mark.parametrize("action, kw, expect", [
    ("restore", {"version": "1234abcd"}, ["a.dwg", "b.dwg"]),
    ("undo_version", {"version": "1234abcd"}, ["a.dwg", "back.dwg", "x.dwg"]),  # not the conflicts
    ("switch_option", {"name": "B"}, ["a.dwg", "gone.3dm", "plans/p.dwg"]),
    ("put_aside", {}, ["a.dwg", "c.indd"]),
    ("bring_back", {"version": "0"}, ["a.dwg"]),
    ("undo_last", {}, ["model.3dm", "z.dwg"]),
])
def test_reload_gets_exactly_the_files_written_or_deleted(rec, action, kw, expect):
    calls, _ = rec
    out = server.project_versions("/work/Villa", action, **kw)
    reloads = [c for c in calls if c[0] == "reload_documents"]
    assert reloads == [("reload_documents", ROOT_DIR, expect)]
    s = steps(calls)
    assert s.index(ENGINE_OF[action]) < s.index("reload_documents")
    assert out["apps"]["reloaded"] == [{"app": "autocad", "path": f} for f in expect]


def test_new_option_writes_no_files_so_nothing_is_reloaded(rec):
    calls, _ = rec
    out = server.project_versions("/work/Villa", "new_option", name="B")
    assert "reload_documents" not in steps(calls)
    assert "apps" not in out


def test_undo_version_with_only_conflicts_reloads_nothing(rec):
    calls, st = rec
    st["engine"]["revert"] = {"commit": None, "conflicts": ["a.dwg"], "reverted": "1234abcd"}
    server.project_versions("/work/Villa", "undo_version", version="1234abcd")
    assert "reload_documents" not in steps(calls)


def test_bring_back_with_conflicts_reloads_nothing(rec):
    calls, st = rec
    st["engine"]["stash_pop"] = {"restored": [], "conflicts": ["a.dwg"]}
    server.project_versions("/work/Villa", "bring_back", version="0")
    assert "reload_documents" not in steps(calls)


def test_restore_that_changed_nothing_reloads_nothing(rec):
    calls, st = rec
    st["engine"]["restore"] = {"restored": [], "deleted": [], "from": "1234abcd", "put_aside": None}
    server.project_versions("/work/Villa", "restore", version="1234abcd")
    assert "reload_documents" not in steps(calls)


@pytest.mark.parametrize("action, kw, engine_name, result, expect", [
    # restore: a.dwg had unsaved changes and already matched the old version after being put aside,
    # so the engine lists it under put_aside only - but it did change on disk (v3 -> v2).
    ("restore", {"version": "1234abcd", "put_aside": True}, "restore",
     {"restored": ["b.dwg"], "deleted": [], "from": "1234abcd",
      "put_aside": {"index": 0, "message": "m", "files": ["a.dwg"]}}, ["a.dwg", "b.dwg"]),
    # switch: every unsaved file is put aside (back to the last version) before the switch.
    ("switch_option", {"name": "B", "put_aside": True}, "switch",
     {"branch": "B", "head": "1234abcd", "written": ["plans/p.dwg"], "deleted": [],
      "put_aside": {"index": 0, "message": "m", "files": ["a.dwg"]}}, ["a.dwg", "plans/p.dwg"]),
])
def test_files_put_aside_on_the_way_are_reloaded_too(rec, action, kw, engine_name, result, expect):
    """Putting changes aside writes those files back on disk, so an app showing them must reload."""
    calls, st = rec
    st["engine"][engine_name] = result
    server.project_versions("/work/Villa", action, **kw)
    assert [c for c in calls if c[0] == "reload_documents"] == [("reload_documents", ROOT_DIR, expect)]


# ================================================================== change tools (2B)

AUTO = {"auto_version": "abcd1234", "file": "model.3dm", "project": "Villa"}


@pytest.fixture
def bridges(rec, monkeypatch):
    """Fake app bridges that write down when the change reaches the app."""
    calls, st = rec

    def rhino_call(op, timeout=120, **params):
        calls.append(("bridge", "rhino", op))
        return {"result": 1, "output": "", "changes": {}, "layers": []}

    def revit_call(op, payload=None, timeout=180):
        calls.append(("bridge", "revit", op))
        return {"result": 1, "output": "", "changes": {}}

    def lisp(code, timeout=60):
        calls.append(("bridge", "autocad", "lisp"))
        return {"result": "T", "changes": {}}

    def commands(cmds):
        calls.append(("bridge", "autocad", "commands"))
        return {"sent": len(cmds), "changes": {}}

    def jsx(app, code, timeout=120):
        calls.append(("bridge", app, "jsx"))
        return "ok"

    monkeypatch.setattr(rhino, "call", rhino_call)
    monkeypatch.setattr(revit, "call", revit_call)
    monkeypatch.setattr(autocad, "run_lisp", lisp)
    monkeypatch.setattr(autocad, "run_commands", commands)
    monkeypatch.setattr(autocad, "info", lambda: calls.append(("bridge", "autocad", "info")) or {})
    monkeypatch.setattr(adobe, "run_jsx", jsx)
    monkeypatch.setattr(adobe, "info", lambda app: calls.append(("bridge", app, "info")) or {})
    return calls, st


CHANGE_TOOLS = [
    ("autocad", lambda: server.autocad_run_lisp('(command "_.LINE" "0,0" "10,0" "")')),
    ("autocad", lambda: server.autocad_run_commands(["_.-LAYER _M A-WALL  "])),
    ("rhino", lambda: server.rhino_run_python("result = rs.AddLine((0,0,0),(1,0,0))")),
    ("rhino", lambda: server.rhino_run_command("_-Layer _New Walls _Enter")),
    ("revit", lambda: server.revit_set_parameters([{"id": 1, "parameter": "Mark", "value": "A"}],
                                                  dry_run=False)),
    ("revit", lambda: server.revit_run_python("result = 1", transaction_name="rename rooms")),
    ("illustrator", lambda: server.adobe_run_script("illustrator", "return 1;")),
    ("indesign", lambda: server.adobe_run_script("indesign", "return 1;")),
    ("photoshop", lambda: server.adobe_run_script("photoshop", "return 1;")),
]
IDS = ["autocad_run_lisp", "autocad_run_commands", "rhino_run_python", "rhino_run_command",
       "revit_set_parameters", "revit_run_python", "adobe_illustrator", "adobe_indesign", "adobe_photoshop"]


@pytest.mark.parametrize("app, run", CHANGE_TOOLS, ids=IDS)
def test_change_tool_makes_the_automatic_version_before_the_change(bridges, app, run):
    calls, st = bridges
    st["auto"] = AUTO
    out = run()
    s = [c for c in calls if c[0] in ("version_before_change", "bridge")]
    assert s[0] == ("version_before_change", app)
    assert s[1][0] == "bridge" and s[1][1] == app
    assert [c for c in calls if c[0] == "version_before_change"] == [("version_before_change", app)]
    assert out["auto_version"] == AUTO


@pytest.mark.parametrize("app, run", CHANGE_TOOLS, ids=IDS)
def test_no_auto_version_key_when_none_was_made(bridges, app, run):
    _, st = bridges
    st["auto"] = None
    out = run()
    assert "auto_version" not in out


@pytest.mark.parametrize("app, run", CHANGE_TOOLS, ids=IDS)
def test_crash_inside_version_before_change_never_blocks_the_change(bridges, app, run):
    calls, st = bridges
    st["auto_raise"] = RuntimeError("disk full")
    out = run()
    assert ("bridge" in steps(calls)) and "auto_version" not in out


@pytest.mark.parametrize("app, run", CHANGE_TOOLS, ids=IDS)
def test_bridge_error_inside_version_before_change_never_blocks_the_change(bridges, app, run):
    calls, st = bridges
    st["auto_raise"] = BridgeError("project locked")
    run()
    assert "bridge" in steps(calls)


def test_revit_dry_run_makes_no_automatic_version(bridges):
    calls, st = bridges
    st["auto"] = AUTO
    out = server.revit_set_parameters([{"id": 1, "parameter": "Mark", "value": "A"}])
    assert "version_before_change" not in steps(calls) and "auto_version" not in out


def test_revit_read_only_python_makes_no_automatic_version(bridges):
    calls, st = bridges
    st["auto"] = AUTO
    out = server.revit_run_python("result = doc.Title")
    assert "version_before_change" not in steps(calls) and "auto_version" not in out


@pytest.mark.parametrize("run", [
    lambda: server.rhino_info(), lambda: server.revit_info(), lambda: server.autocad_info(),
    lambda: server.adobe_info("illustrator"), lambda: server.revit_query("Doors"),
    lambda: server.rhino_layers(),
], ids=["rhino_info", "revit_info", "autocad_info", "adobe_info", "revit_query", "rhino_layers"])
def test_read_only_tools_make_no_automatic_version(bridges, run):
    calls, st = bridges
    st["auto"] = AUTO
    run()
    assert "version_before_change" not in steps(calls)


def test_blocked_deleting_code_makes_no_automatic_version(bridges):
    calls, st = bridges
    st["auto"] = AUTO
    with pytest.raises(BridgeError):
        server.rhino_run_python("rs.DeleteObjects(rs.AllObjects())")
    assert "version_before_change" not in steps(calls) and "bridge" not in steps(calls)


def test_read_only_mode_makes_no_automatic_version(bridges, monkeypatch):
    calls, st = bridges
    st["auto"] = AUTO
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError):
        server.autocad_run_lisp('(command "_.LINE" "0,0" "1,0" "")')
    assert "version_before_change" not in steps(calls)


# ================================================================== project_folder tool

def test_folder_check_calls_check_folder(rec):
    calls, _ = rec
    assert server.project_folder("/work/Downloads/villa.dwg") == {"fn": "check_folder"}
    assert calls == [("check_folder", ("/work/Downloads/villa.dwg",), {})]


def test_folder_plan_needs_a_name(rec):
    calls, _ = rec
    with pytest.raises(BridgeError, match="name"):
        server.project_folder("/work/Downloads/villa.dwg", "plan", name="  ")
    assert calls == []


def test_folder_plan_passes_trimmed_name_and_files(rec):
    calls, _ = rec
    server.project_folder("/work/Downloads/villa.dwg", "plan", name="  Villa ", files=["villa.dwg"])
    assert calls == [("plan", ("/work/Downloads/villa.dwg", "Villa", ["villa.dwg"]), {})]


@pytest.mark.parametrize("action", ["apply", "undo"])
def test_folder_apply_and_undo_need_a_plan_id(rec, action):
    calls, _ = rec
    with pytest.raises(BridgeError, match="plan_id"):
        server.project_folder("/work/Downloads", action)
    assert calls == []


def test_folder_unknown_action_is_refused(rec):
    with pytest.raises(BridgeError):
        server.project_folder("/work/Downloads", "explode")


def test_folder_apply_runs_after_checking_the_apps(rec):
    calls, _ = rec
    assert server.project_folder("/work/Downloads", "apply", plan_id="p1") == {"fn": "apply_plan"}
    assert steps(calls) == ["load_plan", "unsaved_documents", "apply_plan"]
    assert calls[1][1] == "/work/Downloads"  # apps are asked about the plan's source folder
    assert calls[2][1] == ("p1",)
    assert "folder_apply" in activity()


def test_folder_undo_calls_undo_plan(rec):
    calls, _ = rec
    assert server.project_folder("/work/Downloads", "undo", plan_id="p1") == {"fn": "undo_plan"}
    assert ("undo_plan", ("p1",), {}) in calls
    assert "folder_undo" in activity()


@pytest.mark.parametrize("unsaved", [
    [{"app": "autocad", "path": "villa.dwg"}],   # a file the plan copies
    [{"app": "illustrator", "path": "villa.pdf"}],  # a file the plan moves
])
def test_folder_apply_refused_when_a_planned_file_has_unsaved_changes(rec, unsaved):
    calls, st = rec
    st["unsaved"] = unsaved
    with pytest.raises(BridgeError) as e:
        server.project_folder("/work/Downloads", "apply", plan_id="p1")
    assert unsaved[0]["path"] in str(e.value) and unsaved[0]["app"] in str(e.value)
    assert "apply_plan" not in steps(calls)


def test_folder_apply_not_refused_for_unsaved_files_outside_the_plan(rec):
    calls, st = rec
    st["unsaved"] = [{"app": "autocad", "path": "other.docx"}, {"app": "rhino", "path": "x/y.3dm"}]
    server.project_folder("/work/Downloads", "apply", plan_id="p1")
    assert "apply_plan" in steps(calls)


@pytest.mark.parametrize("action", ["apply", "undo"])
def test_folder_apply_and_undo_blocked_in_read_only_mode(rec, monkeypatch, action):
    calls, _ = rec
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError, match="read-only"):
        server.project_folder("/work/Downloads", action, plan_id="p1")
    assert calls == []


@pytest.mark.parametrize("action, kw, fn", [("check", {}, "check_folder"),
                                            ("plan", {"name": "Villa"}, "plan")])
def test_folder_check_and_plan_still_work_in_read_only_mode(rec, monkeypatch, action, kw, fn):
    calls, _ = rec
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    assert server.project_folder("/work/Downloads/villa.dwg", action, **kw) == {"fn": fn}


def test_folder_errors_reach_claude_as_bridge_errors(rec, monkeypatch):
    def bad(plan_id):
        raise project.ProjectError("There is no plan p9.")

    monkeypatch.setattr(folders, "load_plan", bad)
    with pytest.raises(BridgeError, match="no plan"):
        server.project_folder("/work/Downloads", "apply", plan_id="p9")
