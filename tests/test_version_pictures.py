"""Tests for the pictures saved with versions (version_pictures.py), on a real temporary project
with fake apps."""
from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path

import pytest

from arch_apps_mcp import adobe, apps_sync, autocad, project, revit, rhino
from arch_apps_mcp import version_pictures as vp
from arch_apps_mcp.project import ProjectError
from arch_apps_mcp.util import BridgeError


def png(w: int, h: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    raw = b"".join(b"\x00" + b"\x00\x00\x00" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


@pytest.fixture
def proj(tmp_path):
    d = tmp_path / "villa"
    (d / "sub").mkdir(parents=True)
    (d / "plan.dwg").write_bytes(b"dwg-1")
    (d / "sub" / "model.3dm").write_bytes(b"3dm-1")
    (d / "board.ai").write_bytes(b"ai-1")
    (d / "house.rvt").write_bytes(b"rvt-1")
    project.init(str(d), "Villa")
    project.commit(str(d), "first")
    return d


class Apps:
    """Fake apps: which documents are open, which is active, and what a capture returns."""

    def __init__(self, monkeypatch, root: Path, tmp_path: Path):
        self.root, self.tmp = root, tmp_path
        self.docs: list[dict] = []
        self.active: dict[str, str] = {}
        self.fail_info: dict[str, Exception] = {}
        self.fail_capture: dict[str, Exception] = {}
        self.shots: dict[str, bytes] = {}
        self.calls: list[tuple] = []
        monkeypatch.setattr(apps_sync, "open_documents", self.open_documents)
        monkeypatch.setattr(rhino, "call", self.rhino_call)
        monkeypatch.setattr(revit, "call", self.revit_call)
        monkeypatch.setattr(autocad, "IS_WIN", True)
        monkeypatch.setattr(autocad, "info", lambda: self.info("autocad"))
        monkeypatch.setattr(autocad, "capture", self.autocad_capture)
        monkeypatch.setattr(adobe, "info", self.info)
        monkeypatch.setattr(adobe, "capture", self.adobe_capture)

    def open(self, app: str, rel: str, active: bool = True, unsaved: bool = False):
        self.docs.append({"app": app, "path": rel, "unsaved": unsaved})
        if active:
            self.active[app] = str(self.root / rel)

    def open_documents(self, root):
        assert Path(root) == self.root
        return {"documents": list(self.docs), "skipped": []}

    def info(self, app):
        self.calls.append(("info", app))
        if app in self.fail_info:
            raise self.fail_info[app]
        return {"path": self.active.get(app, "(not saved yet)")}

    def shot(self, app) -> bytes:
        self.calls.append(("capture", app))
        if app in self.fail_capture:
            raise self.fail_capture[app]
        return self.shots.get(app, png(8, 6))

    def to_file(self, app) -> str:
        data = self.shot(app)
        p = self.tmp / f"shot-{app}-{len(self.calls)}.png"
        p.write_bytes(data)
        return str(p)

    def rhino_call(self, op, timeout=120, **params):
        if op == "info":
            return self.info("rhino")
        assert op == "capture" and params["zoom_extents"] is False
        assert max(params["width"], params["height"]) == vp.PICTURE_SIZE
        return {"path": self.to_file("rhino"), "view": "Perspective"}

    def revit_call(self, op, payload=None, timeout=180):
        if op == "info":
            return self.info("revit")
        assert op == "capture" and payload == {"view": "", "size": vp.PICTURE_SIZE}
        return {"path": self.to_file("revit"), "view": "Level 1"}

    def autocad_capture(self, zoom_extents=False):
        assert zoom_extents is False
        return self.shot("autocad")

    def adobe_capture(self, app, which="", max_size=1600):
        assert which == "" and max_size == vp.PICTURE_SIZE
        return self.shot(app), {"document": "x"}


@pytest.fixture
def apps(monkeypatch, proj, tmp_path):
    return Apps(monkeypatch, proj, tmp_path)


def save(proj: Path, name: str, data: bytes, msg: str) -> dict:
    (proj / name).write_bytes(data)
    return project.commit(str(proj), msg)


# ------------------------------------------------------------------ capture_for_version

def test_picture_stored_for_active_open_changed_file(proj, apps):
    apps.open("autocad", "plan.dwg")
    apps.shots["autocad"] = png(800, 450)
    saved = save(proj, "plan.dwg", b"dwg-2", "walls")
    r = vp.capture_for_version(str(proj), saved["id"], saved["changed"])
    assert r == {"pictures": [{"file": "plan.dwg", "app": "autocad"}], "skipped": []}
    folder = proj / ".archgit" / "pictures" / saved["id"]
    assert (folder / "1.png").read_bytes() == png(800, 450)
    idx = json.loads((folder / "index.json").read_text())
    assert idx == [{"file": "plan.dwg", "app": "autocad", "png": "1.png", "width": 800, "height": 450,
                    "source": "app"}]
    # nothing loose in the project, and the project sees no change
    assert project.status(str(proj))["clean"]
    assert not list(proj.glob("*.png"))
    pics = vp.pictures(str(proj))
    assert pics == [{"file": "plan.dwg", "app": "autocad", "png": str(folder / "1.png"),
                     "width": 800, "height": 450, "source": "app"}]


def test_file_not_open_and_not_active(proj, apps):
    apps.open("rhino", "sub/model.3dm", active=False)
    apps.active["rhino"] = str(proj / "other.3dm")
    (proj / "sub" / "model.3dm").write_bytes(b"3dm-2")
    saved = save(proj, "plan.dwg", b"dwg-2", "both")
    r = vp.capture_for_version(str(proj), saved["id"], ["plan.dwg", "sub/model.3dm"])
    assert r["pictures"] == []
    assert r["skipped"] == [{"file": "plan.dwg", "reason": "not open in an app"},
                            {"file": "sub/model.3dm", "reason": "not the active document in Rhino"}]
    assert ("capture", "rhino") not in apps.calls
    assert vp.pictures(str(proj)) == []


def test_never_saved_active_document_is_not_active(proj, apps):
    apps.open("illustrator", "board.ai", active=False)  # active document "(not saved yet)"
    saved = save(proj, "board.ai", b"ai-2", "board")
    r = vp.capture_for_version(str(proj), saved["id"], ["board.ai"])
    assert r["skipped"][0]["reason"] == "not the active document in Illustrator"


def test_app_errors_are_skipped(proj, apps):
    apps.open("rhino", "sub/model.3dm")
    apps.open("revit", "house.rvt")
    apps.open("illustrator", "board.ai")
    apps.fail_info["rhino"] = BridgeError("Rhino isn't connected.")
    apps.fail_capture["revit"] = BridgeError("Revit can't make a picture of 'Schedule'.")
    apps.shots["illustrator"] = b"not a png"
    for f, d in (("sub/model.3dm", b"3"), ("house.rvt", b"r"), ("board.ai", b"a")):
        (proj / f).write_bytes(d)
    saved = project.commit(str(proj), "all")
    r = vp.capture_for_version(str(proj), saved["id"], saved["changed"])
    assert r["pictures"] == []
    reasons = {s["file"]: s["reason"] for s in r["skipped"]}
    assert reasons == {
        "sub/model.3dm": "Rhino couldn't be asked which document is active: Rhino isn't connected.",
        "house.rvt": "Revit couldn't take the picture: Revit can't make a picture of 'Schedule'.",
        "board.ai": "Illustrator didn't give a PNG picture",
    }
    assert not (proj / ".archgit" / "pictures" / saved["id"]).exists()


def test_open_documents_failure_skips_everything(proj, apps, monkeypatch):
    def boom(root):
        raise RuntimeError("bridge down")
    monkeypatch.setattr(apps_sync, "open_documents", boom)
    saved = save(proj, "plan.dwg", b"dwg-2", "x")
    r = vp.capture_for_version(str(proj), saved["id"], ["plan.dwg"])
    assert r == {"pictures": [], "skipped": [
        {"file": "plan.dwg", "reason": "couldn't find out which files are open in the apps (bridge down)"}]}


def test_no_files_and_odd_documents(proj, apps):
    assert vp.capture_for_version(str(proj), "0" * 40, []) == {"pictures": [], "skipped": []}
    assert vp.capture_for_version(str(proj), "0" * 40, None) == {"pictures": [], "skipped": []}
    apps.docs += ["junk", {"app": "blender", "path": "plan.dwg"}, {"app": "rhino", "path": ""}]
    r = vp.capture_for_version(str(proj), "0" * 40, ["./plan.dwg"])
    assert r["skipped"] == [{"file": "plan.dwg", "reason": "not open in an app"}]


def test_several_files_and_apps(proj, apps):
    apps.open("rhino", "sub/model.3dm")
    apps.open("autocad", "plan.dwg")
    apps.open("revit", "house.rvt")
    apps.open("photoshop", "board.ai", active=False)
    apps.shots.update(rhino=png(800, 600), revit=png(800, 500), autocad=png(1200, 700))
    for f in ("sub/model.3dm", "plan.dwg", "house.rvt", "board.ai"):
        (proj / f).write_bytes(b"new " + f.encode())
    saved = project.commit(str(proj), "all")
    r = vp.capture_for_version(str(proj), saved["id"], saved["changed"])
    assert sorted((p["file"], p["app"]) for p in r["pictures"]) == [
        ("house.rvt", "revit"), ("plan.dwg", "autocad"), ("sub/model.3dm", "rhino")]
    assert r["skipped"] == [{"file": "board.ai", "reason": "not the active document in Photoshop"}]
    pics = {p["file"]: p for p in vp.pictures(str(proj), saved["short"])}
    assert (pics["sub/model.3dm"]["width"], pics["sub/model.3dm"]["height"]) == (800, 600)
    assert (pics["plan.dwg"]["width"], pics["plan.dwg"]["height"]) == (1200, 700)
    assert len({p["png"] for p in pics.values()}) == 3
    assert vp.picture_bytes(str(proj), saved["id"], "house.rvt") == png(800, 500)
    # temp files from Rhino/Revit were taken (deleted) after reading
    assert not list(apps.tmp.glob("shot-*.png"))


def test_same_file_in_two_apps_and_recapture(proj, apps):
    apps.open("illustrator", "board.ai", active=False)
    apps.open("indesign", "board.ai")
    apps.shots["indesign"] = png(600, 800)
    saved = save(proj, "board.ai", b"ai-2", "board")
    r = vp.capture_for_version(str(proj), saved["id"], ["board.ai"])
    assert r == {"pictures": [{"file": "board.ai", "app": "indesign"}], "skipped": []}
    apps.shots["indesign"] = png(300, 400)
    vp.capture_for_version(str(proj), saved["id"], ["board.ai"])  # replaces, never duplicates
    pics = vp.pictures(str(proj))
    assert len(pics) == 1 and (pics[0]["width"], pics[0]["height"]) == (300, 400)
    assert Path(pics[0]["png"]).name == "2.png"


def test_rhino_and_autocad_on_mac_without_live_mode(proj, apps, monkeypatch):
    apps.open("autocad", "plan.dwg")
    monkeypatch.setattr(autocad, "IS_WIN", False)
    monkeypatch.setattr(autocad.mac, "is_live", lambda: False)
    saved = save(proj, "plan.dwg", b"dwg-2", "x")
    r = vp.capture_for_version(str(proj), saved["id"], ["plan.dwg"])
    assert r["skipped"] == [{"file": "plan.dwg", "reason": "AutoCAD couldn't be asked which document "
                             "is active: AutoCAD on a Mac needs live mode for a picture (live mode is off)"}]
    assert ("info", "autocad") not in apps.calls


def test_info_asked_once_per_app(proj, apps):
    apps.open("rhino", "sub/model.3dm", active=False)
    apps.open("rhino", "plan.dwg", active=False)
    apps.active["rhino"] = str(proj / "elsewhere.3dm")
    vp.capture_for_version(str(proj), "0" * 40, ["sub/model.3dm", "plan.dwg"])
    assert apps.calls.count(("info", "rhino")) == 1


def test_storage_error_is_skipped(proj, apps, monkeypatch):
    apps.open("autocad", "plan.dwg")
    saved = save(proj, "plan.dwg", b"dwg-2", "x")

    def no_disk(path, data):
        raise OSError("disk full")
    monkeypatch.setattr(vp, "_write", no_disk)
    r = vp.capture_for_version(str(proj), saved["id"], ["plan.dwg"])
    assert r == {"pictures": [], "skipped": [
        {"file": "plan.dwg", "reason": "the picture couldn't be stored: disk full"}]}


def test_unknown_app_name():
    with pytest.raises(BridgeError):
        vp._active_path("blender")


def test_png_size():
    assert vp._png_size(png(3, 2)) == (3, 2)
    assert vp._png_size(b"\x89PNG\r\n\x1a\n" + b"\x00" * 30) is None
    assert vp._png_size(b"short") is None
    assert vp._png_size(None) is None


# ------------------------------------------------------------------ pictures / picture_bytes

@pytest.fixture
def history(proj, apps):
    """Three versions: v1 (no picture), v2 picture of plan.dwg, v3 pictures of plan + model."""
    apps.open("autocad", "plan.dwg")
    apps.open("rhino", "sub/model.3dm")
    apps.shots.update(autocad=png(20, 10), rhino=png(40, 30))
    v2 = save(proj, "plan.dwg", b"dwg-2", "v2")
    vp.capture_for_version(str(proj), v2["id"], v2["changed"])
    apps.shots["autocad"] = png(21, 11)
    (proj / "sub" / "model.3dm").write_bytes(b"3dm-3")
    v3 = save(proj, "plan.dwg", b"dwg-3", "v3")
    vp.capture_for_version(str(proj), v3["id"], v3["changed"])
    return {"v2": v2, "v3": v3}


def test_pictures_by_every_kind_of_name(proj, history):
    v2, v3 = history["v2"], history["v3"]
    assert {p["file"] for p in vp.pictures(str(proj))} == {"plan.dwg", "sub/model.3dm"}
    assert {p["file"] for p in vp.pictures(str(proj / "sub" / "model.3dm"), "HEAD")} == \
        {"plan.dwg", "sub/model.3dm"}
    assert vp.picture_bytes(str(proj), v2["id"]) == png(20, 10)
    assert vp.picture_bytes(str(proj), v2["short"][:6]) == png(20, 10)
    assert vp.picture_bytes(str(proj), "HEAD~1") == png(20, 10)
    assert vp.picture_bytes(str(proj), "HEAD", "sub/model.3dm") == png(40, 30)
    assert vp.picture_bytes(str(proj), "", str(proj / "plan.dwg")) == png(21, 11)
    assert vp.picture_bytes(str(proj), "head", "./sub\\model.3dm") == png(40, 30)
    project.tag(str(proj), "client approved", ref=v2["id"])
    assert vp.picture_bytes(str(proj), "Client Approved") == png(20, 10)
    project.create_branch(str(proj), "option B", from_ref=v2["id"], switch=False)
    assert vp.picture_bytes(str(proj), "option B", "plan.dwg") == png(20, 10)
    assert vp.picture_bytes(str(proj), "main", "plan.dwg") == png(21, 11)


def test_no_picture_and_unknown_ref(proj, history):
    assert vp.pictures(str(proj), "HEAD~2") == []
    with pytest.raises(ProjectError, match="no picture"):
        vp.picture_bytes(str(proj), "HEAD~2")
    with pytest.raises(ProjectError, match="no picture of 'sub/model.3dm'"):
        vp.picture_bytes(str(proj), "HEAD~1", "sub/model.3dm")
    with pytest.raises(ProjectError, match="not inside this project"):
        vp.picture_bytes(str(proj), "HEAD", str(proj.parent / "x.dwg"))
    for bad in ("nope", "HEAD~9", "abcdef12"):
        with pytest.raises(ProjectError):
            vp.pictures(str(proj), bad)
        with pytest.raises(ProjectError):
            vp.picture_bytes(str(proj), bad)


def test_not_a_project_or_no_versions(tmp_path):
    with pytest.raises(ProjectError):
        vp.pictures(str(tmp_path))
    d = tmp_path / "empty"
    d.mkdir()
    project.init(str(d), "Empty")
    with pytest.raises(ProjectError):
        vp.pictures(str(d))


def test_broken_index_entries_are_ignored(proj, history):
    folder = proj / ".archgit" / "pictures" / history["v3"]["id"]
    idx = json.loads((folder / "index.json").read_text())
    idx += ["junk", {"file": "x", "png": "../../HEAD"}, {"file": "y", "png": "99.png"}]
    (folder / "index.json").write_text(json.dumps(idx))
    assert {p["file"] for p in vp.pictures(str(proj))} == {"plan.dwg", "sub/model.3dm"}
    (folder / "index.json").write_text("{not json")
    assert vp.pictures(str(proj)) == []
    (folder / "index.json").write_text('{"a": 1}')
    assert vp.pictures(str(proj)) == []


def test_pictures_survive_undo(proj, history):
    v3 = history["v3"]
    project.undo_last_operation(str(proj))  # undoes saving v3
    assert project.log(str(proj), limit=1)[0]["id"] == history["v2"]["id"]
    assert vp.picture_bytes(str(proj)) == png(20, 10)  # HEAD is v2 now
    # v3's pictures are still stored and reachable by its id
    assert vp.picture_bytes(str(proj), v3["id"], "plan.dwg") == png(21, 11)
    assert (proj / ".archgit" / "pictures" / v3["id"] / "index.json").is_file()
