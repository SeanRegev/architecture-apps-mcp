"""Tests for the harness layer: office memory, automatic backups, the change history and undo.
They run without the real apps: the apps' answers are faked."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import journal, office, util  # noqa: E402
from arch_apps_mcp.util import BridgeError  # noqa: E402


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(util, "HOME", tmp_path / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_READ_ONLY", raising=False)
    monkeypatch.delenv("ARCH_APPS_AUTO_BACKUP", raising=False)
    journal._BACKED_UP.clear()
    journal._SESSION_IDS.clear()
    yield


# ------------------------------------------------------------ office memory
def test_defaults_are_complete():
    s = office.load()["standards"]
    assert s["units"]["drawing_unit"] == "cm"
    assert s["print"]["default_scale"] == "1:100" and s["print"]["sheet"] == "A3"
    names = [l["name"] for l in s["layers"]]
    assert names[:2] == ["A-WALL-EXT", "A-WALL-INT"] and "A-DIM" in names
    assert office.load()["sources"] == ["built-in defaults"]


def test_update_stores_only_differences_and_keeps_history():
    out = office.update({"print": {"default_scale": "1:50"}})
    assert out["now_in_force"]["print"] == {**office.load()["standards"]["print"], "default_scale": "1:50"}
    stored = json.loads(office.office_file().read_text(encoding="utf-8"))
    assert stored == {"print": {"default_scale": "1:50"}}
    office.update({"print": {"sheet": "A2"}})
    assert len(list((util.HOME / "office" / "history").iterdir())) == 1
    s = office.load()["standards"]
    assert s["print"]["default_scale"] == "1:50" and s["print"]["sheet"] == "A2"
    office.update({"print": {"default_scale": None}})  # back to the default
    assert office.load()["standards"]["print"]["default_scale"] == "1:100"


def test_layers_merge_by_name():
    office.update({"layers": [{"name": "a-text", "color": 7}, {"name": "T-NOTES", "color": 3, "use": "notes"},
                              {"name": "A-STAIR", "remove": True}]})
    layers = {l["name"].upper(): l for l in office.load()["standards"]["layers"]}
    assert layers["A-TEXT"]["color"] == 7 and layers["A-TEXT"]["use"] == "text and labels"
    assert "T-NOTES" in layers and "A-STAIR" not in layers and "A-WALL-EXT" in layers
    stored = json.loads(office.office_file().read_text(encoding="utf-8"))["layers"]
    assert len(stored) == 3  # only the differences are kept
    office.update({"layers": [{"name": "A-STAIR", "color": 9}]})  # added back
    layers = {l["name"]: l for l in office.load()["standards"]["layers"]}
    assert layers["A-STAIR"] == {"name": "A-STAIR", "color": 9, "use": "stairs"}
    with pytest.raises(BridgeError):
        office.update({"layers": [{"color": 1}]})


def test_project_standards_override_office(tmp_path):
    proj = tmp_path / "Projects" / "Villa"
    (proj / "plans").mkdir(parents=True)
    dwg = proj / "plans" / "ground.dwg"
    dwg.write_bytes(b"x")
    office.update({"print": {"default_scale": "1:50"}})
    office.remember("title block bottom right")
    assert office.load(str(dwg))["project_file"] is None
    out = office.update({"print": {"default_scale": "1:20"}}, scope="project", file_path=str(proj / "x.dwg"))
    assert out["saved_to"] == str(proj / office.PROJECT_FILE)
    office.remember("client names in Hebrew only", scope="project", file_path=str(dwg.parent.parent / "a.dwg"))
    loaded = office.load(str(dwg))  # found from a sub-folder
    assert loaded["project_file"] == str(proj / office.PROJECT_FILE)
    assert loaded["standards"]["print"]["default_scale"] == "1:20"
    assert [n["text"] for n in loaded["standards"]["notes"]] == ["title block bottom right", "client names in Hebrew only"]
    assert office.load()["standards"]["print"]["default_scale"] == "1:50"
    with pytest.raises(BridgeError):
        office.update({"print": {"sheet": "A1"}}, scope="project")


def test_remember_rules():
    assert office.remember("  always A3  ")["notes_count"] == 1
    assert office.remember("always A3")["status"] == "already remembered"
    for bad in ("", "x" * 501):
        with pytest.raises(BridgeError):
            office.remember(bad)
    with pytest.raises(BridgeError):
        office.update({"notes": ["x"]})
    with pytest.raises(BridgeError):
        office.update({})


def test_broken_standards_file_is_reported():
    office.office_file().write_text("{not json", encoding="utf-8")
    with pytest.raises(BridgeError, match="can't be read"):
        office.load()


# ------------------------------------------------------------ automatic backups
@pytest.fixture
def open_doc(tmp_path, monkeypatch):
    doc = tmp_path / "house.3dm"
    doc.write_bytes(b"model")
    paths = {"rhino": str(doc)}
    for app in journal.PATH_GETTERS:
        monkeypatch.setitem(journal.PATH_GETTERS, app, lambda app=app: paths.get(app, ""))
    return doc, paths


def test_backup_once_per_file(open_doc):
    doc, _ = open_doc
    first = journal.before_change("rhino")
    assert first["document"] == str(doc) and Path(first["backup"]).read_bytes() == b"model"
    assert first["backup_note"] == "new backup made before this change"
    second = journal.before_change("rhino")
    assert second["backup"] == first["backup"] and "first change" in second["backup_note"]
    assert first["backup"].endswith(".3dm") and ".archapps-versions" in first["backup"]  # version 0
    assert len(list(doc.parent.glob("house_backup-*.3dm"))) == 0


def test_backup_without_versions_is_a_copy_next_to_the_file(open_doc, monkeypatch):
    doc, _ = open_doc
    monkeypatch.setenv("ARCH_APPS_VERSIONS", "0")
    journal.before_change("rhino")
    assert len(list(doc.parent.glob("house_backup-*.3dm"))) == 1


def test_no_backup_when_unsaved_off_or_unreadable(open_doc, monkeypatch):
    _, paths = open_doc
    paths["illustrator"] = "(not saved yet)"
    pre = journal.before_change("illustrator")
    assert pre["backup"] is None and "hasn't been saved" in pre["backup_note"]
    monkeypatch.setenv("ARCH_APPS_AUTO_BACKUP", "false")
    pre = journal.before_change("rhino")
    assert pre["backup"] is None and "switched off" in pre["backup_note"]

    def boom():
        raise BridgeError("Revit isn't connected.")
    monkeypatch.setitem(journal.PATH_GETTERS, "revit", boom)
    pre = journal.before_change("revit")
    assert pre["backup"] is None and "couldn't read" in pre["backup_note"]


# ------------------------------------------------------------ change history and undo
def test_history_records_and_lists(open_doc):
    pre = journal.before_change("rhino")
    a = journal.record(pre, "rhino_run_python", "rs.AddLayer('Walls')\nshow()", "rhino-undo")
    b = journal.record(journal.before_change("photoshop"), "adobe_run_script", "d.flatten();", "manual")
    items = journal.recent()
    assert [i["id"] for i in items] == [b["id"], a["id"]]
    assert items[1]["what"] == "rs.AddLayer('Walls') (+1 more lines)" and items[1]["backup"] == pre["backup"]
    assert [i["id"] for i in journal.recent(app="rhino")] == [a["id"]]
    journal.journal_file().open("a", encoding="utf-8").write("garbage line\n")
    assert len(journal.recent()) == 2


def test_undo_rhino_directly(open_doc, monkeypatch):
    from arch_apps_mcp import rhino
    sent = []
    monkeypatch.setattr(rhino, "call", lambda op, timeout=120, **kw: sent.append((op, kw)) or {"ok": 1})
    first = journal.record(journal.before_change("rhino"), "rhino_run_python", "one", "rhino-undo")
    second = journal.record(journal.before_change("rhino"), "rhino_run_python", "two", "rhino-undo")
    out = journal.undo("rhino")
    assert out["status"] == "undone in Rhino" and out["change"]["id"] == second["id"]
    assert [x for x in sent if x[0] == "command"] == [("command", {"command": "_Undo"})]
    assert journal.undo()["change"]["id"] == first["id"]
    assert [i["undone"] for i in journal.recent()] == [True, True]
    with pytest.raises(BridgeError, match="no change"):
        journal.undo("rhino")


def test_undo_autocad_back_to_mark(open_doc, monkeypatch):
    from arch_apps_mcp import autocad
    calls = []
    monkeypatch.setattr(autocad, "undo_to_mark", lambda: calls.append("back") or {"changes": {}})
    journal.record(journal.before_change("autocad"), "autocad_run_lisp", "(command ...)", "autocad-mark")
    assert journal.undo("autocad")["status"].startswith("undone in AutoCAD") and calls == ["back"]


def test_undo_manual_apps_and_old_sessions(open_doc, monkeypatch):
    rev = journal.record(journal.before_change("revit"), "revit_run_python", "[Rename] x", "manual",
                         "In Revit press Ctrl+Z once to undo 'Rename'.")
    out = journal.undo("revit")
    assert out["status"] == "can't be undone automatically" and "Ctrl+Z" in out["how"] and "then" in out
    assert journal.last_undoable("revit")["id"] == rev["id"]  # still there until the user confirms
    assert journal.undo("revit", user_already_undid=True)["status"].startswith("marked")
    assert journal.last_undoable("revit") is None
    # A Rhino change from an earlier session isn't undone blindly.
    old = journal.record(journal.before_change("rhino"), "rhino_run_python", "old", "rhino-undo")
    journal._SESSION_IDS.discard(old["id"])
    out = journal.undo("rhino")
    assert out["status"] == "can't be undone automatically" and out["backup"] and out["backup"] in out["how"]
    assert "restore_version" in out["how"]


def test_undo_blocked_in_read_only_mode(open_doc, monkeypatch):
    journal.record(journal.before_change("rhino"), "rhino_run_python", "x", "rhino-undo")
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError, match="read-only"):
        journal.undo("rhino")


# ------------------------------------------------------------ the tools, end to end
def test_change_tools_use_the_safety_net(open_doc, monkeypatch):
    from arch_apps_mcp import rhino, server
    monkeypatch.setattr(rhino, "call", lambda op, timeout=120, **kw: {"result": 3, "printed": ""})
    out = server.rhino_run_python("result = len(rs.AllObjects())", only_reads=True)
    assert "safety" not in out and journal.recent() == []
    out = server.rhino_run_python("rs.AddLayer('Walls')")
    assert out["result"] == 3 and out["safety"]["backup"] and journal.recent()[0]["undo"] == "rhino-undo"
    out = server.rhino_run_command("_-Layer _New Walls _Enter")
    assert out["safety"]["backup"] == journal.recent()[1]["backup"]  # one backup per file


def test_autocad_tool_falls_back_to_manual_undo_off_windows(open_doc, monkeypatch):
    from arch_apps_mcp import autocad, server
    monkeypatch.setattr(autocad, "IS_WIN", False)
    monkeypatch.setattr(autocad, "run_lisp", lambda code, timeout=60: {"result": "T", "changes": {}})
    out = server.autocad_run_lisp('(command "_.-LAYER" "_M" "A-TEXT" "")')
    assert out["result"] == "T" and journal.recent()[0]["undo"] == "manual"


def test_office_tools(tmp_path):
    from arch_apps_mcp import server
    assert server.office_standards()["standards"]["units"]["drawing_unit"] == "cm"
    server.office_update({"print": {"default_scale": "1:50"}})
    server.office_remember("dimensions in cm, no decimals")
    s = server.office_standards()["standards"]
    assert s["print"]["default_scale"] == "1:50" and s["notes"][0]["text"] == "dimensions in cm, no decimals"
    assert "office_update" in (util.HOME / "logs" / "activity.log").read_text(encoding="utf-8")


def test_revit_dry_run_is_not_a_change(open_doc, monkeypatch):
    from arch_apps_mcp import revit, server
    monkeypatch.setattr(revit, "call", lambda op, payload=None, timeout=180: {"preview": [], "count": 1})
    server.revit_set_parameters([{"id": 1, "parameter": "Mark", "value": "A"}])
    assert journal.recent() == []
    out = server.revit_set_parameters([{"id": 1, "parameter": "Mark", "value": "A"}], dry_run=False)
    assert "safety" in out and journal.recent()[0]["what"] == "set 1 parameter value(s)"
