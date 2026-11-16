"""Tests for versions: a snapshot of the file after every change, listing and restoring.
The apps are faked: each fake writes the version file the way the real app would."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import journal, util, versions  # noqa: E402
from arch_apps_mcp.util import BridgeError  # noqa: E402


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(util, "HOME", tmp_path / "ArchApps")
    for var in ("ARCH_APPS_READ_ONLY", "ARCH_APPS_AUTO_BACKUP", "ARCH_APPS_VERSIONS", "ARCH_APPS_MAX_VERSIONS"):
        monkeypatch.delenv(var, raising=False)
    journal._BACKED_UP.clear()
    journal._SESSION_IDS.clear()


@pytest.fixture
def model(tmp_path, monkeypatch):
    """A saved Rhino model whose 'open state' the fake Rhino writes into each snapshot."""
    folder = tmp_path / "וילה"  # Hebrew folder names are common
    folder.mkdir()
    doc = folder / "house.3dm"
    doc.write_bytes(b"saved by the user")
    state = {"content": b"saved by the user"}

    def fake_snapshot(path):
        Path(path).write_bytes(state["content"])
    monkeypatch.setitem(versions.SNAPSHOTTERS, "rhino", fake_snapshot)
    for app in journal.PATH_GETTERS:
        monkeypatch.setitem(journal.PATH_GETTERS, app, lambda app=app: str(doc) if app == "rhino" else "")
    return doc, state


def test_original_then_one_version_per_change(model):
    doc, state = model
    state["content"] = b"with layers"
    out = versions.snapshot("rhino", str(doc), "added the standard layers")
    assert out["status"] == "saved" and out["n"] == 1
    state["content"] = b"with walls"
    versions.snapshot("rhino", str(doc), "drew the walls")
    listed = versions.listing(str(doc))["versions"]
    assert [v["n"] for v in listed] == [2, 1, 0]
    assert [v["label"] for v in listed] == ["drew the walls", "added the standard layers", versions.ORIGINAL_LABEL]
    folder = versions.folder_for(str(doc))
    assert folder == doc.parent / ".archapps-versions" / "house.3dm"
    v0 = next(f for f in folder.iterdir() if f.name.startswith("v0000_"))
    assert v0.read_bytes() == b"saved by the user"


def test_unchanged_state_makes_no_new_version(model):
    doc, state = model
    state["content"] = b"x"
    versions.snapshot("rhino", str(doc), "one")
    again = versions.snapshot("rhino", str(doc), "nothing really changed")
    assert again["status"] == "unchanged since this version" and again["n"] == 1
    assert len(versions.load_index(str(doc))) == 2
    assert len([f for f in versions.folder_for(str(doc)).iterdir() if f.suffix == ".3dm"]) == 2


def test_saved_file_apps_copy_from_disk(tmp_path):
    rvt = tmp_path / "Tower.rvt"
    rvt.write_bytes(b"v1")
    first = versions.snapshot("revit", str(rvt), "renamed the sheets")
    assert first["status"] == "unchanged since this version" and "save the file" in first["note"]
    rvt.write_bytes(b"v2")  # the user saved in Revit
    second = versions.snapshot("revit", str(rvt), "after saving")
    assert second["status"] == "saved" and second["n"] == 1 and second["kind"] == "saved file"


def test_pruning_keeps_the_original_and_the_newest(model, monkeypatch):
    doc, state = model
    monkeypatch.setenv("ARCH_APPS_MAX_VERSIONS", "5")
    for i in range(1, 9):
        state["content"] = f"step {i}".encode()
        versions.snapshot("rhino", str(doc), f"step {i}")
    ns = [v["n"] for v in versions.listing(str(doc))["versions"]]
    assert ns == [8, 7, 6, 5, 0]
    files = sorted(f.name[:5] for f in versions.folder_for(str(doc)).iterdir() if f.suffix == ".3dm")
    assert files == ["v0000", "v0005", "v0006", "v0007", "v0008"]


def test_restore_writes_a_new_file_and_never_overwrites(model):
    doc, state = model
    state["content"] = b"with layers"
    versions.snapshot("rhino", str(doc), "added layers")
    out = versions.restore(str(doc), 0)
    assert Path(out["restored_to"]).name == "house_v0000.3dm"
    assert Path(out["restored_to"]).read_bytes() == b"saved by the user"
    assert doc.read_bytes() == b"saved by the user"  # original untouched
    again = versions.restore(str(doc), 0)
    assert Path(again["restored_to"]).name == "house_v0000-2.3dm"
    with pytest.raises(BridgeError, match="no version 9"):
        versions.restore(str(doc), 9)


def test_failures_and_settings_never_block_the_change(model, monkeypatch):
    doc, _ = model

    def broken(path):
        raise BridgeError("Rhino didn't answer in time.")
    monkeypatch.setitem(versions.SNAPSHOTTERS, "rhino", broken)
    assert versions.safe_snapshot("rhino", str(doc), "x")["status"] == "failed"
    assert versions.safe_snapshot("rhino", None, "x")["status"] == "skipped"
    monkeypatch.setenv("ARCH_APPS_VERSIONS", "false")
    assert versions.safe_snapshot("rhino", str(doc), "x")["status"] == "off"


def test_change_tool_keeps_a_version_with_the_label(model, monkeypatch):
    from arch_apps_mcp import rhino, server
    doc, state = model
    monkeypatch.setattr(rhino, "call", lambda op, timeout=120, **kw: state.update(content=b"layers") or {"result": None})
    out = server.rhino_run_python("rs.AddLayer('A-WALL-EXT')", label="הוספתי שכבות")
    assert out["safety"]["version"] == {"n": 1, "status": "saved"}
    assert ".archapps-versions" in out["safety"]["backup"]  # version 0 is the backup
    assert journal.recent()[0]["label"] == "הוספתי שכבות"
    assert server.versions_list(app="rhino")["versions"][0]["label"] == "הוספתי שכבות"
    restored = server.restore_version(0, app="rhino")
    assert Path(restored["restored_to"]).read_bytes() == b"saved by the user"


def test_save_version_tool(model):
    from arch_apps_mcp import server
    doc, state = model
    state["content"] = b"before meeting"
    out = server.save_version("rhino", "before the client meeting")
    assert out["status"] == "saved" and out["label"] == "before the client meeting"
    with pytest.raises(BridgeError, match="No saved file"):
        server.save_version("photoshop", "x")
    with pytest.raises(BridgeError, match="Say which file"):
        server.versions_list()


def test_snapshot_scripts_reach_the_apps(tmp_path, monkeypatch):
    """The real snapshot functions send the right script to each app."""
    from arch_apps_mcp import adobe, autocad, rhino
    sent = {}
    monkeypatch.setattr(rhino, "call", lambda op, timeout=120, **kw: sent.update(rhino=kw["code"]) or {"result": True})
    monkeypatch.setattr(autocad, "run_lisp", lambda code, timeout=60: sent.update(autocad=code) or {"result": "T"})
    monkeypatch.setattr(adobe, "run_jsx", lambda app, code, timeout=120: sent.update({app: code}) or True)
    target = tmp_path / "פרויקט" / "v0001_x"
    versions._snap_rhino(target.with_suffix(".3dm"))
    versions._snap_autocad(target.with_suffix(".dwg"))
    versions._snap_indesign(target.with_suffix(".indd"))
    versions._snap_photoshop(target.with_suffix(".psd"))
    assert "Write3dmFile" in sent["rhino"] and "פרויקט" in sent["rhino"]
    compile(sent["rhino"], "<rhino>", "exec")  # valid Python
    assert sent["autocad"].startswith('(command "_.-WBLOCK" "') and sent["autocad"].count('"*"') == 1
    assert "\\" not in sent["autocad"]
    assert "saveACopy" in sent["indesign"] and "saveAs" in sent["photoshop"] and ", true," in sent["photoshop"]
