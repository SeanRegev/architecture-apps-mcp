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


def _png(walls: int, size=(400, 250)) -> bytes:
    import io
    from PIL import Image, ImageDraw
    im = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(im)
    for i in range(walls % 6):
        d.rectangle([20 + i * 40, 40, 40 + i * 40, 200], fill="black")
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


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
    from arch_apps_mcp import compare
    monkeypatch.setitem(compare.SUMMARIZERS, "rhino", lambda: {"total": len(state["content"])})
    monkeypatch.setitem(compare.PICTURERS, "rhino", lambda: _png(len(state["content"])))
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
    assert out["safety"]["version"] == {"n": 1, "status": "saved"}  # with summary and picture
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


# ------------------------------------------------------------ comparing versions
def test_each_version_keeps_a_summary_and_a_picture(model):
    doc, state = model
    journal.before_change("rhino")  # version 0, described before the change
    state["content"] = b"with walls"
    versions.snapshot("rhino", str(doc), "drew walls")
    items = versions.load_index(str(doc))
    folder = versions.folder_for(str(doc))
    assert [i["summary"]["total"] for i in items] == [len(b"saved by the user"), len(b"with walls")]
    assert [i["picture"] for i in items] == ["v0000.png", "v0001.png"]
    assert all((folder / i["picture"]).is_file() for i in items)
    assert versions.listing(str(doc))["versions"][0]["has_picture"] is True


def test_compare_in_words_and_picture(model):
    from arch_apps_mcp import compare
    doc, state = model
    journal.before_change("rhino")
    state["content"] = b"abc"
    versions.snapshot("rhino", str(doc), "first")
    state["content"] = b"abcd"
    versions.snapshot("rhino", str(doc), "second")
    out, img = compare.compare(str(doc), 0)  # against the latest
    assert out["older"]["n"] == 0 and out["newer"]["n"] == 2 and out["between"] == [{"n": 1, "label": "first"}]
    assert out["differences"] == [f"total: {len(b'saved by the user')} → 4 (-{len(b'saved by the user') - 4})"]
    assert img[:8] == b"\x89PNG\r\n\x1a\n" and Path(out["picture"]).is_file()
    assert out["changed_area"].endswith("% of the picture")
    out2, _ = compare.compare(str(doc), 2, 1)  # order doesn't matter
    assert (out2["older"]["n"], out2["newer"]["n"]) == (1, 2)
    with pytest.raises(BridgeError, match="no version 7"):
        compare.compare(str(doc), 7)
    with pytest.raises(BridgeError, match="two different"):
        compare.compare(str(doc), 2, 2)


def test_compare_without_pictures_or_summaries(model, monkeypatch):
    from arch_apps_mcp import compare
    doc, state = model
    monkeypatch.setenv("ARCH_APPS_VERSION_PICTURES", "0")
    monkeypatch.setitem(compare.SUMMARIZERS, "rhino", lambda: (_ for _ in ()).throw(BridgeError("busy")))
    state["content"] = b"1"
    out = versions.snapshot("rhino", str(doc), "one")
    assert out["status"] == "saved" and "no content summary" in out["note"]
    state["content"] = b"2"
    versions.snapshot("rhino", str(doc), "two")
    res, img = compare.compare(str(doc), 1, 2)
    assert img is None and "not available" in res["picture"] and "note" in res


def test_diff_in_plain_words():
    from arch_apps_mcp.compare import diff
    a = {"total": 10, "by_layer": {"A-WALL-EXT": 4, "A-DOOR": 2}, "layers": ["0", "A-WALL-EXT", "A-DOOR"],
         "by_category": {"Doors": 5}, "pages": 2}
    b = {"total": 13, "by_layer": {"A-WALL-EXT": 6, "A-TEXT": 1}, "layers": ["0", "A-WALL-EXT", "A-TEXT"],
         "by_category": {"Doors": 5}, "pages": 3}
    lines = diff(a, b)
    assert lines[0] == "total: 10 → 13 (+3)"
    assert "by layer · A-WALL-EXT: 4 → 6 (+2)" in lines and "by layer · A-DOOR: 2 → 0 (-2)" in lines
    assert "layers added: A-TEXT" in lines and "layers removed: A-DOOR" in lines and "pages: 2 → 3 (+1)" in lines
    assert not any("Doors" in l for l in lines)
    assert diff(a, None) == [] and diff(a, a) == []


def test_side_by_side_marks_changes_only_when_framed_alike():
    from arch_apps_mcp.compare import side_by_side
    _, share = side_by_side(_png(2), _png(4), "v1", "v2")
    assert 0 < share < 0.5
    _, share = side_by_side(_png(2), _png(4, size=(300, 300)), "v1", "v2")
    assert share is None


def test_compare_tool_returns_words_and_picture(model):
    import asyncio
    from arch_apps_mcp import server
    doc, state = model
    journal.before_change("rhino")
    state["content"] = b"new state"
    versions.snapshot("rhino", str(doc), "changed")
    res = asyncio.run(server.mcp.call_tool("compare_versions", {"older": 0, "app": "rhino"}))
    content = res.content if hasattr(res, "content") else res[0]
    assert [c.type for c in content] == ["text", "image"]
    assert '"newer"' in content[0].text
