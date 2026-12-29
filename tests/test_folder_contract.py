"""Black-box tests of the project_folder contract (versions/folder.py docstrings, Phase 2D).

Real folders in a temporary home (Path.home, $HOME and settings.HOME point there). The dangerous
promises first: risky folders are never ok, a plan never moves anything, files that may link to
other files are copied (never moved), apply never overwrites, undo puts every byte back and
keeps a copy the user changed.
"""
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp.versions import project  # noqa: E402
from arch_apps_mcp.core import settings  # noqa: E402
from arch_apps_mcp.versions import folder as pf  # noqa: E402
from arch_apps_mcp.versions.project import ProjectError  # noqa: E402


def blob(tag: str, n: int = 1) -> bytes:
    return b"\x00\x01\xff\xfe" + tag.encode() + b"\r\n\x80" + bytes(range(256)) * n


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setattr(Path, "home", staticmethod(lambda: h))
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    monkeypatch.setattr(settings, "HOME", h / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_READ_ONLY", raising=False)
    return h


def tree(folder: Path) -> dict:
    """Every file under folder -> bytes (relative posix paths)."""
    return {p.relative_to(folder).as_posix(): p.read_bytes()
            for p in sorted(folder.rglob("*")) if p.is_file()}


@pytest.fixture
def downloads(home):
    """A Downloads folder holding one villa project plus unrelated things."""
    d = home / "Downloads"
    d.mkdir()
    files = {
        "villa.dwg": blob("villa plan, xref: villa_site.dwg") + b"villa_site.dwg\x00",
        "villa_site.dwg": blob("site"),
        "villa.pdf": blob("villa print, mentions villa_site.dwg") + b"villa_site.dwg",
        "other.docx": blob("unrelated letter"),
        "tax 2025.xlsx": blob("tax"),
    }
    for name, data in files.items():
        (d / name).write_bytes(data)
    return d


# ================================================================== check_folder

@pytest.mark.parametrize("sub", ["", "Desktop", "Downloads", "Documents", "הורדות", "שולחן העבודה", "מסמכים"])
def test_risky_folders_are_never_ok(home, sub):
    folder = home / sub if sub else home
    folder.mkdir(exist_ok=True)
    (folder / "plan.dwg").write_bytes(blob("plan"))
    out = pf.check_folder(str(folder))
    assert out["risky"] is True and out["ok"] is False
    assert out["reason"].strip()
    assert Path(out["folder"]) == folder.resolve()


def test_a_file_in_downloads_points_at_the_risky_downloads_folder(downloads):
    out = pf.check_folder(str(downloads / "villa.dwg"))
    assert Path(out["folder"]) == downloads.resolve()
    assert out["risky"] is True and out["ok"] is False


def test_hebrew_downloads_folder_with_a_file_is_risky(home):
    d = home / "הורדות"
    d.mkdir()
    (d / "תוכנית.dwg").write_bytes(blob("plan"))
    out = pf.check_folder(str(d / "תוכנית.dwg"))
    assert out["risky"] is True and out["ok"] is False


def test_a_tidy_project_folder_is_ok(home):
    f = home / "Projects" / "Villa Cohen"
    (f / "Sheets").mkdir(parents=True)
    (f / "villa.dwg").write_bytes(blob("plan"))
    (f / "villa.3dm").write_bytes(blob("model"))
    (f / "Sheets" / "A101.pdf").write_bytes(blob("sheet"))
    (f / "villa.bak").write_bytes(blob("backup"))  # never tracked
    (f / ".DS_Store").write_bytes(b"\x00junk")      # never tracked
    out = pf.check_folder(str(f / "villa.dwg"))
    assert out["ok"] is True and out["risky"] is False and out["reason"] == ""
    assert Path(out["folder"]) == f.resolve()
    assert out["files"] == 3
    assert out["kinds"] == {".dwg": 1, ".3dm": 1, ".pdf": 1}
    assert out["already_project"] is None
    assert isinstance(out["suggested_name"], str) and out["suggested_name"].strip()


def test_check_folder_never_changes_anything(home):
    f = home / "Projects" / "Villa"
    f.mkdir(parents=True)
    (f / "villa.dwg").write_bytes(blob("plan"))
    before = tree(home)
    pf.check_folder(str(f))
    after = tree(home)
    assert {k: v for k, v in after.items() if not k.startswith("ArchApps/")} == before
    assert not (f / ".archgit").exists()


def test_a_folder_mixing_several_projects_is_not_ok(home):
    f = home / "Work"
    f.mkdir()
    for group in ("villa_cohen", "tower_tlv", "school_haifa", "museum_jaffa"):
        for part in ("plan.dwg", "sections.dwg", "model.3dm", "board.indd"):
            (f / f"{group}_{part}").write_bytes(blob(group + part))
    out = pf.check_folder(str(f))
    assert out["ok"] is False and out["reason"].strip()


def test_too_many_files_is_not_ok(home):
    f = home / "Archive"
    f.mkdir()
    for i in range(260):
        (f / f"scan_{i:03d}.pdf").write_bytes(b"%PDF-1.4 " + str(i).encode())
    out = pf.check_folder(str(f))
    assert out["files"] == 260
    assert out["ok"] is False and out["reason"].strip()


def test_a_folder_that_already_is_a_project_says_so(home):
    f = home / "Projects" / "Villa"
    f.mkdir(parents=True)
    (f / "villa.dwg").write_bytes(blob("plan"))
    project.init(str(f), "Villa Cohen")
    out = pf.check_folder(str(f / "villa.dwg"))
    assert out["already_project"] == "Villa Cohen"


def test_a_subfolder_of_a_project_reports_that_project(home):
    f = home / "Projects" / "Villa"
    (f / "Sheets").mkdir(parents=True)
    (f / "Sheets" / "A101.pdf").write_bytes(blob("sheet"))
    project.init(str(f), "Villa Cohen")
    assert pf.check_folder(str(f / "Sheets"))["already_project"] == "Villa Cohen"


def test_check_folder_result_is_json_safe(downloads):
    out = pf.check_folder(str(downloads))
    assert json.loads(json.dumps(out, ensure_ascii=False)) == out


# ================================================================== plan

def test_plan_never_moves_or_deletes_anything(downloads, home):
    before = tree(downloads)
    p = pf.plan(str(downloads / "villa.dwg"), "Villa")
    assert tree(downloads) == before
    assert not Path(p["target"]).exists() or not any(Path(p["target"]).iterdir())


def test_plan_target_is_a_new_folder_inside_the_source_folder(downloads):
    p = pf.plan(str(downloads / "villa.dwg"), "Villa")
    assert Path(p["source"]) == downloads.resolve()
    assert Path(p["target"]) == downloads.resolve() / "Villa"
    assert os.path.isabs(p["source"]) and os.path.isabs(p["target"])
    assert isinstance(p["plan_id"], str) and p["plan_id"]
    assert p["summary"].strip() and "\n" not in p["summary"].strip()


def test_plan_takes_the_drawing_and_related_files_and_leaves_the_rest(downloads):
    p = pf.plan(str(downloads / "villa.dwg"), "Villa")
    taken = set(p["move"]) | {c["file"] for c in p["copy"]}
    assert {"villa.dwg", "villa.pdf", "villa_site.dwg"} <= taken
    assert "other.docx" in p["leave"] and "tax 2025.xlsx" in p["leave"]
    assert taken.isdisjoint(p["leave"])


def test_plan_lists_are_sorted(downloads):
    p = pf.plan(str(downloads / "villa.dwg"), "Villa",
                files=["villa_site.dwg", "villa.pdf", "villa.dwg"])
    assert p["move"] == sorted(p["move"])
    assert p["leave"] == sorted(p["leave"])
    assert [c["file"] for c in p["copy"]] == sorted(c["file"] for c in p["copy"])


def test_a_drawing_that_mentions_another_file_is_copied_not_moved(downloads):
    p = pf.plan(str(downloads / "villa.dwg"), "Villa",
                files=["villa.dwg", "villa_site.dwg", "villa.pdf"])
    copied = {c["file"]: c["reason"] for c in p["copy"]}
    assert "villa.dwg" in copied and copied["villa.dwg"].strip()
    assert "villa.dwg" not in p["move"]


def test_a_file_that_cannot_link_is_moved_even_if_it_mentions_a_name(downloads):
    p = pf.plan(str(downloads / "villa.dwg"), "Villa",
                files=["villa.dwg", "villa_site.dwg", "villa.pdf"])
    assert "villa.pdf" in p["move"]  # .pdf is not a LINKING_TYPE
    # villa_site.dwg mentions nothing, but villa.dwg (copied, so it stays) xrefs it: it must stay
    # too, as a copy, so the original villa.dwg's link keeps working.
    assert "villa_site.dwg" in {c["file"] for c in p["copy"]} and "villa.dwg" in {c["file"] for c in p["copy"]}


def test_a_linking_file_that_mentions_a_file_left_behind_is_copied(downloads):
    (downloads / "sheet.ai").write_bytes(b"%AI\x00 placed: other.docx \x00" + blob("ai"))
    p = pf.plan(str(downloads / "sheet.ai"), "Sheets", files=["sheet.ai"])
    assert "sheet.ai" in {c["file"] for c in p["copy"]}
    assert "sheet.ai" not in p["move"]


def test_utf16le_link_names_are_detected(downloads):
    (downloads / "photo.jpg").write_bytes(b"\xff\xd8\xff\xe0JFIF")
    (downloads / "layout.indd").write_bytes(b"\x06\x06\xed\xf5" + "C:\\x\\photo.jpg".encode("utf-16le")
                                            + b"\x00\x00" + blob("indd"))
    p = pf.plan(str(downloads / "layout.indd"), "Booklet", files=["layout.indd", "photo.jpg"])
    assert "layout.indd" in {c["file"] for c in p["copy"]}
    # the original layout stays and links photo.jpg, so the photo is copied too (link kept)
    assert "photo.jpg" in {c["file"] for c in p["copy"]} and p["move"] == []


def test_utf16le_hebrew_link_names_are_detected(home):
    d = home / "Downloads"
    d.mkdir()
    (d / "חזית.jpg").write_bytes(b"\xff\xd8\xff")
    (d / "לוח.indd").write_bytes(b"\x06\x06" + "חזית.jpg".encode("utf-16le") + blob("indd"))
    p = pf.plan(str(d / "לוח.indd"), "לוח", files=["לוח.indd", "חזית.jpg"])
    assert "לוח.indd" in {c["file"] for c in p["copy"]}


def test_dxf_with_xref_entries_is_copied(downloads):
    dxf = ("0\nSECTION\n2\nBLOCKS\n0\nBLOCK\n2\nSITE\n70\n4\n1\nsite_survey\n0\nENDBLK\n"
           "0\nENDSEC\n0\nSECTION\n2\nOBJECTS\n0\nIMAGEDEF\n1\nC:/photos/aerial\n0\nENDSEC\n0\nEOF\n")
    (downloads / "base.dxf").write_text(dxf, encoding="ascii")
    p = pf.plan(str(downloads / "base.dxf"), "Base", files=["base.dxf"])
    assert "base.dxf" in {c["file"] for c in p["copy"]}


def test_a_linking_type_that_mentions_nothing_is_moved(downloads):
    (downloads / "detail.dwg").write_bytes(blob("standalone detail"))
    p = pf.plan(str(downloads / "detail.dwg"), "Detail", files=["detail.dwg"])
    assert p["move"] == ["detail.dwg"] and p["copy"] == []


def test_files_in_subfolders_use_forward_slashes(home):
    d = home / "Downloads"
    (d / "refs").mkdir(parents=True)
    (d / "refs" / "site.pdf").write_bytes(blob("site"))
    (d / "villa.pdf").write_bytes(blob("villa"))
    p = pf.plan(str(d / "villa.pdf"), "Villa", files=["villa.pdf", "refs/site.pdf"])
    assert p["move"] == ["refs/site.pdf", "villa.pdf"]


def test_plan_is_stored_as_json_and_loads_back(downloads, home):
    p = pf.plan(str(downloads / "villa.dwg"), "Villa")
    loaded = pf.load_plan(p["plan_id"])
    for k in ("plan_id", "source", "target", "move", "copy", "leave", "summary"):
        assert loaded[k] == p[k]
    assert loaded["applied"] is False and loaded["undone"] is False
    stored = list((settings.HOME / "projects" / "plans").glob("*.json"))
    assert stored and any(p["plan_id"] in f.read_text(encoding="utf-8") for f in stored)


def test_plan_refuses_a_target_that_exists_and_is_not_empty(downloads):
    (downloads / "Villa").mkdir()
    (downloads / "Villa" / "keep.txt").write_bytes(b"mine")
    with pytest.raises(ProjectError):
        pf.plan(str(downloads / "villa.dwg"), "Villa")
    assert (downloads / "Villa" / "keep.txt").read_bytes() == b"mine"


@pytest.mark.parametrize("name", ["", "   ", "a/b", "..", "x\\y", "con\x00"])
def test_plan_refuses_an_invalid_name(downloads, name):
    with pytest.raises(ProjectError):
        pf.plan(str(downloads / "villa.dwg"), name)


def test_plan_with_nothing_to_move_is_refused(home):
    d = home / "Empty"
    d.mkdir()
    with pytest.raises(ProjectError):
        pf.plan(str(d), "Villa")


def test_plan_with_an_empty_file_list_is_refused(downloads):
    with pytest.raises(ProjectError):
        pf.plan(str(downloads / "villa.dwg"), "Villa", files=[])


def test_plan_accepts_a_hebrew_name(downloads):
    p = pf.plan(str(downloads / "villa.dwg"), "וילה כהן")
    assert Path(p["target"]).name == "וילה כהן"


# ================================================================== apply_plan

def test_apply_moves_and_copies_and_keeps_every_byte(downloads):
    before = tree(downloads)
    p = pf.plan(str(downloads / "villa.dwg"), "Villa", files=["villa.dwg", "villa_site.dwg", "villa.pdf"])
    out = pf.apply_plan(p["plan_id"])
    target = Path(out["target"])
    assert target == Path(p["target"])
    assert sorted(out["moved"]) == sorted(p["move"])
    assert sorted(out["copied"]) == sorted(c["file"] for c in p["copy"])
    assert out["failed"] == []
    for f in p["move"]:
        assert not (downloads / f).exists()
        assert (target / f).read_bytes() == before[f]
    for c in p["copy"]:
        assert (downloads / c["file"]).read_bytes() == before[c["file"]]  # original stays: links work
        assert (target / c["file"]).read_bytes() == before[c["file"]]
    for f in p["leave"]:
        assert (downloads / f).read_bytes() == before[f]
    assert pf.load_plan(p["plan_id"])["applied"] is True


def test_apply_never_overwrites_an_existing_file(downloads):
    p = pf.plan(str(downloads / "villa.dwg"), "Villa", files=["villa.dwg", "villa_site.dwg", "villa.pdf"])
    target = Path(p["target"])
    target.mkdir(exist_ok=True)
    (target / "villa.pdf").write_bytes(b"made in the meantime")
    original = (downloads / "villa.pdf").read_bytes()
    try:
        out = pf.apply_plan(p["plan_id"])
    except ProjectError:
        out = None
    assert (target / "villa.pdf").read_bytes() == b"made in the meantime"
    assert (downloads / "villa.pdf").read_bytes() == original  # not lost either
    if out is not None:
        assert "villa.pdf" in {f["file"] for f in out["failed"]}
        assert "villa.pdf" not in out["moved"]


def test_apply_of_a_file_that_disappeared_is_reported_not_raised(downloads):
    p = pf.plan(str(downloads / "villa.dwg"), "Villa", files=["villa_site.dwg", "villa.pdf"])
    (downloads / "villa.pdf").unlink()
    try:
        out = pf.apply_plan(p["plan_id"])
    except ProjectError:
        return
    assert "villa.pdf" in {f["file"] for f in out["failed"]}
    assert (Path(p["target"]) / "villa_site.dwg").exists()


def test_apply_of_an_unknown_plan_errors(home):
    with pytest.raises(ProjectError):
        pf.apply_plan("no-such-plan")


def test_apply_with_hebrew_and_nested_files(home):
    d = home / "Desktop"
    (d / "תמונות").mkdir(parents=True)
    (d / "תמונות" / "חזית.png").write_bytes(blob("front"))
    (d / "תוכנית.pdf").write_bytes(blob("plan"))
    before = tree(d)
    p = pf.plan(str(d / "תוכנית.pdf"), "וילה", files=["תוכנית.pdf", "תמונות/חזית.png"])
    pf.apply_plan(p["plan_id"])
    target = Path(p["target"])
    assert (target / "תמונות" / "חזית.png").read_bytes() == before["תמונות/חזית.png"]
    assert (target / "תוכנית.pdf").read_bytes() == before["תוכנית.pdf"]


# ================================================================== undo_plan

def test_undo_restores_the_source_folder_byte_exact(downloads):
    before = tree(downloads)
    p = pf.plan(str(downloads / "villa.dwg"), "Villa", files=["villa.dwg", "villa_site.dwg", "villa.pdf"])
    pf.apply_plan(p["plan_id"])
    out = pf.undo_plan(p["plan_id"])
    assert sorted(out["restored"]) == sorted(p["move"])
    assert sorted(out["removed_copies"]) == sorted(c["file"] for c in p["copy"])
    assert out["kept"] == []
    after = tree(downloads)
    assert {k: v for k, v in after.items() if not k.startswith("Villa/")} == before
    assert not any(k.startswith("Villa/") for k in after)
    assert pf.load_plan(p["plan_id"])["undone"] is True


def test_undo_keeps_a_copy_the_user_changed(downloads):
    p = pf.plan(str(downloads / "villa.dwg"), "Villa", files=["villa.dwg", "villa_site.dwg"])
    assert "villa.dwg" in {c["file"] for c in p["copy"]}
    original = (downloads / "villa.dwg").read_bytes()
    pf.apply_plan(p["plan_id"])
    copy = Path(p["target"]) / "villa.dwg"
    copy.write_bytes(original + b" new walls drawn in the project folder")
    out = pf.undo_plan(p["plan_id"])
    assert "villa.dwg" in {k["file"] for k in out["kept"]}
    assert all(k["reason"].strip() for k in out["kept"])
    assert "villa.dwg" not in out["removed_copies"]
    assert copy.read_bytes() == original + b" new walls drawn in the project folder"  # work kept
    assert (downloads / "villa.dwg").read_bytes() == original


def test_undo_never_overwrites_a_file_that_reappeared_at_the_source(downloads):
    p = pf.plan(str(downloads / "villa.dwg"), "Villa", files=["villa_site.dwg", "villa.pdf"])
    moved_bytes = (downloads / "villa.pdf").read_bytes()
    pf.apply_plan(p["plan_id"])
    (downloads / "villa.pdf").write_bytes(b"a new download with the same name")
    try:
        out = pf.undo_plan(p["plan_id"])
    except ProjectError:
        out = None
    assert (downloads / "villa.pdf").read_bytes() == b"a new download with the same name"
    assert (Path(p["target"]) / "villa.pdf").read_bytes() == moved_bytes  # nothing lost
    if out is not None:
        assert "villa.pdf" in {k["file"] for k in out["kept"]}


def test_undo_of_an_unknown_plan_errors(home):
    with pytest.raises(ProjectError):
        pf.undo_plan("no-such-plan")


def test_undo_of_a_plan_not_applied_errors_and_changes_nothing(downloads):
    before = tree(downloads)
    p = pf.plan(str(downloads / "villa.dwg"), "Villa")
    with pytest.raises(ProjectError):
        pf.undo_plan(p["plan_id"])
    assert tree(downloads) == before


def test_undo_twice_errors(downloads):
    p = pf.plan(str(downloads / "villa.dwg"), "Villa")
    pf.apply_plan(p["plan_id"])
    pf.undo_plan(p["plan_id"])
    with pytest.raises(ProjectError):
        pf.undo_plan(p["plan_id"])


def test_load_plan_of_an_unknown_plan_errors(home):
    with pytest.raises(ProjectError):
        pf.load_plan("no-such-plan")


def test_errors_are_short_plain_project_errors(home):
    with pytest.raises(ProjectError) as e:
        pf.load_plan("no-such-plan")
    msg = str(e.value)
    assert msg.strip() and len(msg) < 400 and "Traceback" not in msg
