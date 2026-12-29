"""Mission 2D: check a folder, plan a project folder, apply and undo the plan (real temp folders)."""
import errno
import json
import os
import random
from pathlib import Path

import pytest

from arch_apps_mcp.versions import project
from arch_apps_mcp.core import settings
from arch_apps_mcp.versions import folder as pf
from arch_apps_mcp.versions.project import ProjectError


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: h))
    monkeypatch.setattr(settings, "HOME", tmp_path / "archapps")
    return h


def w(p: Path, data: bytes | str = b"x") -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
    return p


def dwg(*mentions: str, utf16: bool = False) -> bytes:
    """A DWG-like binary blob that mentions the given file names."""
    body = b"AC1032\x00\x01\x02\xff\xfe" + bytes(range(200, 256))
    for m in mentions:  # a little-endian length before each name, like the apps write it
        body += (len(m).to_bytes(2, "little") + m.encode("utf-16-le") if utf16
                 else bytes([len(m)]) + m.encode("utf-8")) + b"\x00\x07"
    return body + b"\x00" * 16


def blob(n: int, seed: int = 1) -> bytes:
    """Fixed binary content without dots, so it never looks like it names a file."""
    return random.Random(seed).randbytes(n).replace(b".", b"#")


def snapshot(folder: Path) -> dict:
    return {p.relative_to(folder).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in folder.rglob("*") if p.is_file()}


def stored(plan_id: str) -> dict:
    return json.loads((settings.home("projects/plans") / f"{plan_id}.json").read_text("utf-8"))


DXF_XREF = "0\nSECTION\n2\nBLOCKS\n0\nBLOCK\n2\nBASE\n70\n4\n1\nbase.dwg\n0\nENDBLK\n0\nENDSEC\n0\nEOF\n"
DXF_XREF_NO_NAME = "0\nSECTION\n2\nBLOCKS\n0\nBLOCK\n2\nBASE\n70\n12\n1\nBASE\n0\nENDSEC\n0\nEOF\n"
DXF_IMAGE = "0\nSECTION\n2\nOBJECTS\n0\nIMAGEDEF\n1\nsomewhere\n0\nENDSEC\n0\nEOF\n"
DXF_PLAIN = ("0\nSECTION\n2\nBLOCKS\n0\nBLOCK\n2\nDOOR\n70\n0\n0\nBLOCK\n70\nxx\n0\nENDBLK\n"
             "0\nENDSEC\n0\nEOF\n")


# ------------------------------------------------------------------ check_folder

def test_check_good_folder_hebrew(home):
    f = home / "פרויקטים" / "וילה הרצליה"
    w(f / "וילה הרצליה_v3.dwg")
    w(f / "וילה הרצליה.pdf")
    w(f / "תכנית קומה.dwg")
    w(f / "x.bak")
    w(f / "sub" / "photo.JPG")
    w(f / "noext")
    r = pf.check_folder(str(f / "וילה הרצליה_v3.dwg"))
    assert r["ok"] and not r["risky"] and r["reason"] == ""
    assert r["folder"] == str(f.resolve())
    assert r["files"] == 5
    assert r["kinds"] == {"(no type)": 1, ".dwg": 2, ".jpg": 1, ".pdf": 1}
    assert r["already_project"] is None
    assert r["suggested_name"] == "וילה הרצליה"
    r = pf.check_folder(str(f))
    assert r["suggested_name"] == "וילה הרצליה"


def test_check_folder_name_cleaned(home):
    f = home / "Work" / "Tower_final"
    w(f / "a.dwg")
    assert pf.check_folder(str(f))["suggested_name"] == "Tower"


def test_check_missing(home):
    with pytest.raises(ProjectError, match="can't find"):
        pf.check_folder(str(home / "nope"))


@pytest.mark.parametrize("sub", ["Desktop", "downloads", "DOCUMENTS", "שולחן העבודה", "הורדות",
                                 "מסמכים", "OneDrive - Office/Desktop", "OneDrive/מסמכים"])
def test_check_risky_named(home, sub):
    f = home / sub
    w(f / "Cohen house_v2.dwg")
    r = pf.check_folder(str(f))
    assert r["risky"] and not r["ok"] and r["reason"]
    assert r["suggested_name"] == "Cohen house"


def test_check_risky_home_and_root(home, monkeypatch):
    r = pf.check_folder(str(home))
    assert r["risky"] and "home folder" in r["reason"] and r["suggested_name"] == ""
    monkeypatch.setattr(pf, "SCAN_CAP", 20)
    r = pf.check_folder("/")
    assert r["risky"] and "whole drive" in r["reason"]


def test_check_not_risky_deeper(home):
    f = home / "Desktop" / "Villa"
    w(f / "Villa.dwg")
    w(home / "Other" / "Desktop" / "a.dwg")
    assert pf.check_folder(str(f))["ok"]
    assert pf.check_folder(str(home / "Other" / "Desktop"))["ok"]


def test_check_too_many_files(home, monkeypatch):
    f = home / "big"
    for i in range(201):
        w(f / f"sheet {i}.pdf")
    r = pf.check_folder(str(f))
    assert not r["ok"] and not r["risky"] and r["files"] == 201 and "201" in r["reason"]
    monkeypatch.setattr(pf, "SCAN_CAP", 50)
    r = pf.check_folder(str(f))
    assert r["files"] == 50 and "more than 50" in r["reason"]


def test_check_too_big(home, monkeypatch):
    f = home / "heavy"
    w(f / "scan.tif", b"0" * 3000)
    monkeypatch.setattr(pf, "MAX_BYTES", 1000)
    r = pf.check_folder(str(f))
    assert not r["ok"] and "GB" in r["reason"]


def test_check_mixed_projects(home):
    f = home / "work"
    for n in ("Cohen house.dwg", "Cohen house section.dwg", "Levi apartment.3dm",
              "מגדל תל אביב.rvt", "plan.dwg", "A-101.dwg", "A101.dwg", "ar12 site.dwg"):
        w(f / n)
    r = pf.check_folder(str(f))
    assert not r["ok"] and not r["risky"] and "several different projects" in r["reason"]
    # one project with generic sheet names is fine
    g = home / "one"
    for n in ("Cohen house.dwg", "plan.dwg", "section.dwg", "חתך.dwg", "A-101.dwg", "Cohen.pdf",
              "Levi.pdf", "Tower.pdf"):
        w(g / n)
    assert pf.check_folder(str(g))["ok"]


def test_check_already_project_and_subprojects(home):
    f = home / "Villa"
    w(f / "Villa.dwg")
    w(f / "inner" / "x.dwg")
    project.init(str(f / "inner"), "Inner")
    assert pf.check_folder(str(f))["files"] == 1
    project.init(str(f), "Herzliya Villa")
    w(f / "sub" / "a.dwg")
    w(f / ".archignore", "old/\n")
    w(f / "sub" / "old" / "b.dwg")
    r = pf.check_folder(str(f / "sub"))
    assert r["already_project"] == "Herzliya Villa" and r["ok"] and "already" in r["reason"]
    assert r["files"] == 1


def test_check_unreadable_subfolder(home, monkeypatch):
    f = home / "p"
    w(f / "a.dwg")
    w(f / "sub" / "b.dwg")
    real = os.scandir

    def scandir(d):
        if str(d).endswith("sub"):
            raise PermissionError(13, "denied")
        return real(d)
    monkeypatch.setattr(pf.os, "scandir", scandir)
    assert pf.check_folder(str(f))["files"] == 1


def test_walk_skips_links_and_stat_errors(home, monkeypatch):
    f = home / "p"
    w(f / "a.dwg")
    try:
        os.symlink(f / "a.dwg", f / "link.dwg")
    except OSError:  # Windows without the right to make links
        pass
    files, capped = pf._walk(f)
    assert list(files) == ["a.dwg"] and not capped

    class E:
        name = "z.dwg"
        path = str(f / "z.dwg")

        def is_symlink(self):
            return False

        def is_dir(self, follow_symlinks=True):
            return False

        def is_file(self, follow_symlinks=True):
            return True

        def stat(self, follow_symlinks=True):
            raise OSError("gone")
    monkeypatch.setattr(pf.os, "scandir", lambda d: [E()])
    assert pf._walk(f)[0]["z.dwg"][1] == 0


# ------------------------------------------------------------------ plan

def test_plan_default_with_xref_and_sheets(home):
    d = home / "Desktop"
    w(d / "Villa_v3.dwg", dwg("xref-site.dwg"))
    w(d / "Villa.pdf", b"%PDF-1.4 sheets")
    w(d / "Villa final.png")
    w(d / "xref-site.dwg", dwg())
    w(d / "Villa.bak")
    w(d / "Other.dwg", dwg())
    w(d / "notes.txt")
    r = pf.plan(str(d / "Villa_v3.dwg"), "Herzliya Villa")
    assert r["source"] == str(d.resolve()) and r["target"] == str(d.resolve() / "Herzliya Villa")
    assert r["move"] == ["Villa final.png", "Villa.pdf"]
    copy = {c["file"]: c["reason"] for c in r["copy"]}
    assert set(copy) == {"Villa_v3.dwg", "xref-site.dwg"}
    assert "links to other files (xref-site.dwg)" in copy["Villa_v3.dwg"]
    assert "'Villa_v3.dwg' links to it" in copy["xref-site.dwg"]
    assert r["leave"] == ["Other.dwg", "notes.txt"]
    assert r["summary"] == ("Make folder 'Herzliya Villa' and move 4 files in (2 copied instead "
                            "of moved, so links between files keep working).")
    loaded = pf.load_plan(r["plan_id"])
    assert loaded == {**r, "applied": False, "undone": False}
    assert not (d / "Herzliya Villa").exists()  # plan never changes anything


def test_plan_summary_links_only(home):
    d = home / "p"
    w(d / "Villa.dwg", dwg("C:\\Clients\\logo.jpg"))
    w(d / "Villa.pdf")
    r = pf.plan(str(d / "Villa.dwg"), "Villa")
    assert r["copy"] == [{"file": "Villa.dwg",
                          "reason": "It links to other files, so the original stays in place."}]
    assert r["summary"] == ("Make folder 'Villa' and move 2 files in "
                            "(1 copied because it links to other files).")
    w(d / "Villa2.dwg", dwg("C:\\a.png", "d:\\b.png"))
    r = pf.plan(str(d), "Two", files=["Villa.dwg", "Villa2.dwg"])
    assert "(2 copied because they link to other files)" in r["summary"]


def test_plan_plain_move_and_transitive_mentions(home):
    d = home / "p"
    w(d / "Villa.dwg", dwg())
    r = pf.plan(str(d / "Villa.dwg"), "Villa")
    assert r["move"] == ["Villa.dwg"] and r["copy"] == []
    assert r["summary"] == "Make folder 'Villa' and move 1 file in."
    # a PDF mentioning a drawing which mentions an image: all come along
    w(d / "Sheet.pdf", b"made from base.dwg")
    w(d / "base.dwg", dwg("tree.png", "self.dwg", "base.dwg"))
    w(d / "tree.png")
    r = pf.plan(str(d / "Sheet.pdf"), "S")
    assert set(r["move"]) | {c["file"] for c in r["copy"]} == {"Sheet.pdf", "base.dwg", "tree.png"}
    assert {c["file"] for c in r["copy"]} == {"base.dwg", "tree.png"}


def test_plan_chain_of_xrefs(home):
    d = home / "p"
    w(d / "a.dwg", dwg("b.dwg"))
    w(d / "b.dwg", dwg("c.dwg", "a.dwg"))
    w(d / "c.dwg", dwg("d.png"))
    w(d / "d.png")
    w(d / "e.png")
    r = pf.plan(str(d / "a.dwg"), "A")
    assert [c["file"] for c in r["copy"]] == ["a.dwg", "b.dwg", "c.dwg", "d.png"]
    assert r["move"] == [] and r["leave"] == ["e.png"]


def test_plan_utf16_mention_hebrew(home):
    d = home / "עבודות"
    w(d / "לוח הצגה.indd", dwg("תמונה ראשית.PNG", utf16=True))
    w(d / "תמונה ראשית.png")
    w(d / "אחר.png")
    r = pf.plan(str(d / "לוח הצגה.indd"), "לוח")
    assert r["move"] == []
    assert [c["file"] for c in r["copy"]] == ["לוח הצגה.indd", "תמונה ראשית.png"]
    assert r["leave"] == ["אחר.png"]


def test_plan_nfd_name_mention(home):
    import unicodedata
    d = home / "p"
    w(d / "Board.ai", dwg(unicodedata.normalize("NFD", "café.jpg")))
    w(d / "café.jpg")
    r = pf.plan(str(d / "Board.ai"), "B")
    assert {c["file"] for c in r["copy"]} == {"Board.ai", "café.jpg"}


def test_outside_link_utf16_and_own_name(home):
    d = home / "p"
    w(d / "A.psd", dwg("A.psd", "D:\\images\\texture.TIF", utf16=True))
    w(d / "B.psd", dwg("B.psd", utf16=True) + dwg("B.psd"))
    w(d / "C.rvt", dwg(".pdf"))
    r = pf.plan(str(d), "X", files=["A.psd", "B.psd", "C.rvt"])
    assert [c["file"] for c in r["copy"]] == ["A.psd"]
    assert r["move"] == ["B.psd", "C.rvt"]


def test_mention_across_chunks(home, monkeypatch):
    monkeypatch.setattr(pf, "_CHUNK", 64)
    d = home / "p"
    w(d / "A.dwg", b"\x01" * 60 + b"xr.dwg" + b"\x01" * 100)
    w(d / "xr.dwg", b"\x01")
    r = pf.plan(str(d / "A.dwg"), "A")
    assert {c["file"] for c in r["copy"]} == {"A.dwg", "xr.dwg"}


def test_plan_dxf_links(home):
    d = home / "p"
    w(d / "xref.dxf", DXF_XREF)
    w(d / "image.dxf", DXF_IMAGE)
    w(d / "noname.dxf", DXF_XREF_NO_NAME)
    w(d / "plain.dxf", DXF_PLAIN)
    w(d / "binary.dxf", b"AutoCAD Binary DXF\r\n\x1a\x00" + b"\x01" * 30)
    r = pf.plan(str(d), "D", files=["xref.dxf", "image.dxf", "noname.dxf", "plain.dxf",
                                        "binary.dxf"])
    assert [c["file"] for c in r["copy"]] == ["image.dxf", "noname.dxf", "xref.dxf"]
    assert r["move"] == ["binary.dxf", "plain.dxf"]


def test_dxf_unreadable(tmp_path):
    assert pf._dxf_links(tmp_path / "missing.dxf") is False


def test_left_behind_linking_file_keeps_its_links(home):
    d = home / "p"
    w(d / "Villa.dwg", dwg())
    w(d / "Villa.pdf")
    w(d / "Other.dwg", dwg("Villa.pdf"))
    r = pf.plan(str(d / "Villa.dwg"), "Villa")
    assert r["move"] == ["Villa.dwg"]
    assert r["copy"] == [{"file": "Villa.pdf", "reason": "'Other.dwg' links to it and stays where "
                          "it is, so the original stays too."}]


def test_plan_unreadable_linking_file(home, monkeypatch):
    d = home / "p"
    w(d / "Villa.dwg", dwg())

    def boom(*a):
        raise PermissionError(13, "locked")
    monkeypatch.setattr(pf, "_scan_bytes", boom)
    r = pf.plan(str(d / "Villa.dwg"), "Villa")
    assert "couldn't read it" in r["copy"][0]["reason"]


def test_plan_files_argument(home):
    d = home / "Downloads"
    w(d / "a.dwg", dwg())
    w(d / "sheets" / "s1.pdf")
    w(d / "sheets" / "s2.pdf")
    w(d / "b.png")
    w(d / "z.tmp")
    w(d / "proj" / "c.dwg")
    project.init(str(d / "proj"), "Proj")
    r = pf.plan(str(d), "New", files=["sheets", str(d / "a.dwg"), "./b.png"])
    assert r["move"] == ["a.dwg", "b.png", "sheets/s1.pdf", "sheets/s2.pdf"]
    assert r["leave"] == []
    r = pf.plan(str(d / "a.dwg"), "New", files=["sheets\\s1.pdf"])
    assert r["move"] == ["sheets/s1.pdf"]
    for bad, msg in (("nope.dwg", "can't find"), ("z.tmp", "backup, temporary"),
                     ("proj/c.dwg", "another project"), ("../x.dwg", "not in the folder"),
                     (str(home.parent / "elsewhere" / "x.dwg"), "not in the folder"), ("C:/x/y.dwg", "not in the folder"),
                     (".", "not in the folder")):
        with pytest.raises(ProjectError, match=msg):
            pf.plan(str(d), "New", files=[bad])


@pytest.mark.parametrize("name", ["", "  ", "a/b", "a\\b", "x:y", "what?", "con", "LPT1.txt",
                                  "trailing.", "..", "tab\there", "x" * 101])
def test_plan_bad_names(home, name):
    w(home / "p" / "a.dwg")
    with pytest.raises(ProjectError, match="can't be used as a folder name"):
        pf.plan(str(home / "p" / "a.dwg"), name)


def test_plan_refusals(home):
    d = home / "p"
    w(d / "a.dwg")
    w(d / "a.bak")
    with pytest.raises(ProjectError, match="can't find"):
        pf.plan(str(d / "zz.dwg"), "X")
    w(d / "Taken" / "f.txt")
    with pytest.raises(ProjectError, match="already a folder or file called 'Taken'"):
        pf.plan(str(d / "a.dwg"), "Taken")
    w(d / "file-target")
    with pytest.raises(ProjectError, match="already a folder"):
        pf.plan(str(d / "a.dwg"), "file-target")
    (d / "Empty").mkdir()
    w(d / "Empty.dwg")
    r = pf.plan(str(d / "a.dwg"), "Empty")  # an empty folder is fine, and isn't in "leave"
    assert "Empty.dwg" in r["leave"] and not any(x.startswith("Empty/") for x in r["leave"])
    with pytest.raises(ProjectError, match="nothing to move"):
        pf.plan(str(d), "X")
    with pytest.raises(ProjectError, match="backup, temporary"):
        pf.plan(str(d / "a.bak"), "X")
    project.init(str(d), "P")
    with pytest.raises(ProjectError, match="already part of the project 'P'"):
        pf.plan(str(d / "a.dwg"), "X")


def test_load_plan_unknown(home):
    for pid in ("nope", "../../etc/passwd", "", 5):
        with pytest.raises(ProjectError, match="can't find that folder plan"):
            pf.load_plan(pid)
    w(settings.home("projects/plans") / "broken.json", "{not json")
    with pytest.raises(ProjectError, match="can't find"):
        pf.load_plan("broken")


# ------------------------------------------------------------------ apply + undo

def test_round_trip_byte_exact(home):
    d = home / "Desktop"
    w(d / "וילה הרצליה_v3.dwg", dwg("רקע מדידה.dwg"))
    w(d / "רקע מדידה.dwg", dwg())
    w(d / "וילה הרצליה.pdf", blob(5000))
    w(d / "sub" / "photo.jpg", blob(300))
    w(d / "unrelated.txt", "keep")
    before = snapshot(d)
    r = pf.plan(str(d / "וילה הרצליה_v3.dwg"), "וילה הרצליה", files=None)
    r2 = pf.plan(str(d), "וילה הרצליה", files=["וילה הרצליה_v3.dwg", "רקע מדידה.dwg",
                                                 "וילה הרצליה.pdf", "sub"])
    assert r2["move"] == ["sub/photo.jpg", "וילה הרצליה.pdf"]
    a = pf.apply_plan(r2["plan_id"])
    t = d / "וילה הרצליה"
    assert a == {"target": str(t.resolve()), "moved": ["sub/photo.jpg", "וילה הרצליה.pdf"],
                 "copied": ["וילה הרצליה_v3.dwg", "רקע מדידה.dwg"], "failed": []}
    assert not (d / "וילה הרצליה.pdf").exists() and (d / "וילה הרצליה_v3.dwg").exists()
    for rel in ("sub/photo.jpg", "וילה הרצליה.pdf", "וילה הרצליה_v3.dwg", "רקע מדידה.dwg"):
        assert (t / rel).read_bytes() == before[rel][0]
        assert (t / rel).stat().st_mtime_ns == before[rel][1]
    s = stored(r2["plan_id"])
    assert s["applied"] and len(s["record"]) == 4
    rec = {x["file"]: x for x in s["record"]}
    assert rec["וילה הרצליה.pdf"]["size"] == 5000 and len(rec["וילה הרצליה.pdf"]["sha1"]) == 40
    assert pf.load_plan(r2["plan_id"])["applied"] is True
    with pytest.raises(ProjectError, match="already carried out"):
        pf.apply_plan(r2["plan_id"])
    u = pf.undo_plan(r2["plan_id"])
    assert u == {"restored": ["sub/photo.jpg", "וילה הרצליה.pdf"],
                 "removed_copies": ["וילה הרצליה_v3.dwg", "רקע מדידה.dwg"], "kept": []}
    assert not t.exists()
    assert snapshot(d) == before
    assert pf.load_plan(r2["plan_id"])["undone"] is True
    with pytest.raises(ProjectError, match="already undone"):
        pf.undo_plan(r2["plan_id"])
    with pytest.raises(ProjectError, match="was undone"):
        pf.apply_plan(r2["plan_id"])
    # the first plan (same target name) still works after the undo
    assert pf.apply_plan(r["plan_id"])["failed"] == []


def test_undo_not_applied(home):
    w(home / "p" / "a.dwg")
    r = pf.plan(str(home / "p" / "a.dwg"), "A")
    with pytest.raises(ProjectError, match="wasn't carried out"):
        pf.undo_plan(r["plan_id"])


def test_apply_refusals(home):
    d = home / "p"
    w(d / "a.dwg")
    r = pf.plan(str(d / "a.dwg"), "A")
    w(d / "A" / "intruder.txt")
    with pytest.raises(ProjectError, match="with things in it now"):
        pf.apply_plan(r["plan_id"])
    assert (d / "a.dwg").exists()
    r = pf.plan(str(home / "p" / "a.dwg"), "B")
    (d / "B").mkdir()  # an empty folder made meanwhile is fine
    assert pf.apply_plan(r["plan_id"])["moved"] == ["a.dwg"]
    assert pf.undo_plan(r["plan_id"])["restored"] == ["a.dwg"]
    assert not (d / "B").exists()


def test_apply_source_gone(home, tmp_path):
    d = tmp_path / "gone"
    w(d / "a.dwg")
    r = pf.plan(str(d / "a.dwg"), "A")
    (d / "a.dwg").unlink()
    d.rmdir()
    with pytest.raises(ProjectError, match="no longer there"):
        pf.apply_plan(r["plan_id"])


def test_apply_cannot_make_target(home, monkeypatch):
    w(home / "p" / "a.dwg")
    r = pf.plan(str(home / "p" / "a.dwg"), "A")

    real = Path.mkdir

    def no(self, *a, **k):
        if self.name == "A":
            raise PermissionError(13, "Permission denied")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "mkdir", no)
    with pytest.raises(ProjectError, match="couldn't make the folder 'A' \\(Permission denied\\)"):
        pf.apply_plan(r["plan_id"])


def test_apply_missing_files_stop_midway(home):
    d = home / "p"
    w(d / "a.dwg", dwg("x.png"))
    w(d / "x.png")
    w(d / "b.pdf")
    w(d / "c.pdf")
    r = pf.plan(str(d), "T", files=["a.dwg", "x.png", "b.pdf", "c.pdf"])
    assert [c["file"] for c in r["copy"]] == ["a.dwg", "x.png"]
    (d / "x.png").unlink()
    a = pf.apply_plan(r["plan_id"])
    assert a["copied"] == ["a.dwg"] and a["moved"] == []
    assert a["failed"][0] == {"file": "x.png", "reason": "It is no longer there."}
    assert [f["file"] for f in a["failed"][1:]] == ["b.pdf", "c.pdf"]
    assert "stopped" in a["failed"][1]["reason"]
    u = pf.undo_plan(r["plan_id"])
    assert u["removed_copies"] == ["a.dwg"] and not (d / "T").exists()


def test_failure_midway_locked_file(home, monkeypatch):
    d = home / "p"
    for n in ("a.pdf", "b.pdf", "c.pdf"):
        w(d / n, n)
    before = snapshot(d)
    r = pf.plan(str(d), "T", files=["a.pdf", "b.pdf", "c.pdf"])
    real = os.replace

    def replace(src, dst):
        if str(src).endswith("b.pdf"):
            raise PermissionError(13, "in use")
        return real(src, dst)
    monkeypatch.setattr(pf.os, "replace", replace)
    a = pf.apply_plan(r["plan_id"])
    assert a["moved"] == ["a.pdf"]
    assert a["failed"][0] == {"file": "b.pdf", "reason": "It is in use by another program, or "
                              "I'm not allowed to move it."}
    assert a["failed"][1]["file"] == "c.pdf"
    s = stored(r["plan_id"])
    assert [x["file"] for x in s["record"]] == ["a.pdf"] and s["failed"] == a["failed"]
    monkeypatch.setattr(pf.os, "replace", real)
    assert pf.undo_plan(r["plan_id"])["restored"] == ["a.pdf"]
    assert snapshot(d) == before


def _exdev(monkeypatch):
    real = os.replace

    def replace(src, dst):
        if str(src).endswith(".tmp"):  # the plan file itself is written normally
            return real(src, dst)
        raise OSError(errno.EXDEV, "Invalid cross-device link")
    monkeypatch.setattr(pf.os, "replace", replace)


def test_cross_volume_round_trip(home, monkeypatch):
    d = home / "p"
    w(d / "Villa.dwg", blob(3000))
    w(d / "Villa.pdf", blob(10))
    before = snapshot(d)
    monkeypatch.setattr(pf, "_CHUNK", 1000)
    r = pf.plan(str(d / "Villa.dwg"), "Villa")
    _exdev(monkeypatch)
    a = pf.apply_plan(r["plan_id"])
    assert a["moved"] == ["Villa.dwg", "Villa.pdf"] and not (d / "Villa.dwg").exists()
    assert (d / "Villa" / "Villa.dwg").read_bytes() == before["Villa.dwg"][0]
    u = pf.undo_plan(r["plan_id"])
    assert u["restored"] == ["Villa.dwg", "Villa.pdf"]
    assert snapshot(d) == before


def test_cross_volume_check_fails(home, monkeypatch):
    d = home / "p"
    w(d / "a.pdf", "data")
    r = pf.plan(str(d / "a.pdf"), "A")
    _exdev(monkeypatch)
    real = pf._sha1
    calls = []

    def sha1(p):
        calls.append(p)
        got = real(p)
        return ("0" * 40, got[1]) if len(calls) == 2 else got
    monkeypatch.setattr(pf, "_sha1", sha1)
    a = pf.apply_plan(r["plan_id"])
    assert a["moved"] == [] and "didn't match the original" in a["failed"][0]["reason"]
    assert (d / "a.pdf").read_text() == "data" and not (d / "A" / "a.pdf").exists()


def test_cross_volume_cannot_delete_original(home, monkeypatch):
    d = home / "p"
    w(d / "a.pdf", "data")
    r = pf.plan(str(d / "a.pdf"), "A")
    _exdev(monkeypatch)
    real = os.unlink

    def unlink(p, *a, **k):
        if str(p).endswith(os.path.join("p", "a.pdf")):
            raise PermissionError(13, "locked")
        return real(p, *a, **k)
    monkeypatch.setattr(pf.os, "unlink", unlink)
    a = pf.apply_plan(r["plan_id"])
    assert "in use" in a["failed"][0]["reason"]
    assert (d / "a.pdf").exists() and not (d / "A" / "a.pdf").exists()


def test_move_and_copy_never_overwrite(tmp_path):
    a = w(tmp_path / "a", "new")
    b = w(tmp_path / "b", "old")
    with pytest.raises(FileExistsError):
        pf._move(a, b)
    with pytest.raises(FileExistsError):
        pf._copy_new(a, b)
    assert b.read_text() == "old" and a.read_text() == "new"
    assert pf._why(FileExistsError(), "copy").startswith("A file with this name")


def test_copy_failure_removes_half_copy(tmp_path, monkeypatch):
    a = w(tmp_path / "a", "data")

    def bad(*x, **k):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(pf.shutil, "copystat", bad)
    with pytest.raises(OSError) as e:
        pf._copy_new(a, tmp_path / "b")
    assert not (tmp_path / "b").exists()
    assert pf._why(e.value, "copy") == "The drive is full."
    assert pf._why(OSError(errno.EIO, "odd"), "copy") == "I couldn't copy it (odd)."
    assert pf._why(OSError("plain"), "copy") == "I couldn't copy it (plain)."


def test_apply_existing_file_in_target_subfolder(home, monkeypatch):
    d = home / "p"
    w(d / "sub" / "a.pdf", "mine")
    r = pf.plan(str(d), "T", files=["sub"])
    real = Path.mkdir

    def mkdir(self, *a, **k):
        real(self, *a, **k)
        if self.name == "sub" and self.parent.name == "T":
            (self / "a.pdf").write_text("someone else's")
    monkeypatch.setattr(Path, "mkdir", mkdir)
    a = pf.apply_plan(r["plan_id"])
    assert "already in the new folder" in a["failed"][0]["reason"]
    assert (d / "T" / "sub" / "a.pdf").read_text() == "someone else's"
    assert (d / "sub" / "a.pdf").read_text() == "mine"


def test_undo_keeps_what_changed(home):
    d = home / "p"
    w(d / "main.dwg", dwg("x1.png", "x2.png", "x3.png"))
    for n in ("x1.png", "x2.png", "x3.png", "m1.pdf", "m2.pdf", "m3.pdf"):
        w(d / n, n)
    r = pf.plan(str(d), "T", files=["main.dwg", "x1.png", "x2.png", "x3.png",
                                     "m1.pdf", "m2.pdf", "m3.pdf"])
    assert r["move"] == ["m1.pdf", "m2.pdf", "m3.pdf"]
    pf.apply_plan(r["plan_id"])
    t = d / "T"
    (t / "x1.png").write_text("edited")          # changed copy -> kept
    (t / "x2.png").unlink()                       # copy already gone -> nothing to do
    (t / "m1.pdf").unlink()                       # moved file gone -> kept
    w(d / "m2.pdf", "new file in the old place")  # old place taken -> kept
    w(t / "extra.txt", "user's")
    u = pf.undo_plan(r["plan_id"])
    assert u["restored"] == ["m3.pdf"]
    assert u["removed_copies"] == ["main.dwg", "x3.png"]
    kept = {k["file"]: k["reason"] for k in u["kept"]}
    assert set(kept) == {"m1.pdf", "m2.pdf", "x1.png"}
    assert "changed after it was copied" in kept["x1.png"]
    assert "no longer in the new folder" in kept["m1.pdf"]
    assert "Another file is now in its old place" in kept["m2.pdf"]
    assert t.is_dir() and (t / "extra.txt").exists() and (t / "m2.pdf").read_text() == "m2.pdf"


def test_undo_errors_are_kept(home, monkeypatch):
    d = home / "p"
    w(d / "main.dwg", dwg("x.png"))
    w(d / "x.png")
    w(d / "m.pdf")
    w(d / "n.pdf")
    r = pf.plan(str(d), "T", files=["main.dwg", "x.png", "m.pdf", "n.pdf"])
    pf.apply_plan(r["plan_id"])
    real_sha, real_replace = pf._sha1, os.replace

    def sha1(p):
        if p.name == "x.png":
            raise PermissionError(13, "no")
        return real_sha(p)
    monkeypatch.setattr(pf, "_sha1", sha1)
    monkeypatch.setattr(Path, "unlink", lambda self, *a: (_ for _ in ()).throw(
        PermissionError(13, "locked")))

    def replace(src, dst):
        if str(src).endswith("n.pdf"):
            raise PermissionError(13, "locked")
        return real_replace(src, dst)
    monkeypatch.setattr(pf.os, "replace", replace)
    u = pf.undo_plan(r["plan_id"])
    kept = {k["file"]: k["reason"] for k in u["kept"]}
    assert u["restored"] == ["m.pdf"]
    assert "changed" in kept["x.png"]
    assert "not allowed to remove" in kept["main.dwg"]
    assert "not allowed to move" in kept["n.pdf"]


def test_undo_when_target_removed(home):
    import shutil
    d = home / "p"
    w(d / "a.pdf")
    r = pf.plan(str(d / "a.pdf"), "A")
    pf.apply_plan(r["plan_id"])
    shutil.rmtree(d / "A")
    u = pf.undo_plan(r["plan_id"])
    assert u["restored"] == [] and u["kept"][0]["file"] == "a.pdf"
