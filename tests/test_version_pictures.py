"""Tests for the pictures saved with versions (versions/pictures.py), on a real temporary project
with made-up apps. How each real app makes its picture is tested in tests/connectors/."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fakes.connector import FakeConnector, install, png

from arch_apps_mcp.connectors.base import CantAsk
from arch_apps_mcp.core import settings
from arch_apps_mcp.core.errors import BridgeError
from arch_apps_mcp.versions import pictures as vp
from arch_apps_mcp.versions import project, sync
from arch_apps_mcp.versions.project import ProjectError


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
    """Three open apps, by name: draw, model and page."""

    def __init__(self, root: Path):
        self.root = root
        self.draw, self.model, self.page = self.all = (
            FakeConnector("draw", "Draw"), FakeConnector("model", "Model Pro"), FakeConnector("page", "Page"))

    def open(self, app: FakeConnector, rel: str, active: bool = True) -> None:
        """Open a file of the project. Not active: another document is in front of it."""
        if not active:
            app.add(self.root / "in front.x", active=True)
        app.add(self.root / rel, active=active)


@pytest.fixture
def apps(monkeypatch, proj, tmp_path):
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    apps = Apps(proj)
    install(monkeypatch, *apps.all)
    return apps


def activity_log() -> str:
    file = settings.HOME / "logs" / "activity.log"
    return file.read_text(encoding="utf-8") if file.exists() else ""


def save(proj: Path, name: str, data: bytes, msg: str) -> dict:
    (proj / name).write_bytes(data)
    return project.commit(str(proj), msg)


# ------------------------------------------------------------------ capture_for_version

def test_picture_stored_for_active_open_changed_file(proj, apps):
    apps.open(apps.draw, "plan.dwg")
    apps.draw.shot = png(800, 450)
    saved = save(proj, "plan.dwg", b"dwg-2", "walls")
    r = vp.capture_for_version(str(proj), saved["id"], saved["changed"])
    assert r == {"pictures": [{"file": "plan.dwg", "app": "draw"}], "skipped": []}
    assert ("picture", vp.PICTURE_SIZE) in apps.draw.calls and vp.PICTURE_SIZE == 800
    folder = proj / ".archgit" / "pictures" / saved["id"]
    assert (folder / "1.png").read_bytes() == png(800, 450)
    idx = json.loads((folder / "index.json").read_text())
    assert idx == [{"file": "plan.dwg", "app": "draw", "png": "1.png", "width": 800, "height": 450}]
    # nothing loose in the project, and the project sees no change
    assert project.status(str(proj))["clean"]
    assert not list(proj.glob("*.png"))
    pics = vp.pictures(str(proj))
    assert pics == [{"file": "plan.dwg", "app": "draw", "png": str(folder / "1.png"),
                     "width": 800, "height": 450}]


def test_file_not_open_and_not_active(proj, apps):
    apps.open(apps.model, "sub/model.3dm", active=False)
    r = vp.capture_for_version(str(proj), "0" * 40, ["plan.dwg", "sub/model.3dm"])
    assert r == {"pictures": [], "skipped": [
        {"file": "plan.dwg", "reason": "not open in an app"},
        {"file": "sub/model.3dm", "reason": "not the active document in Model Pro"}]}
    assert not apps.model.asked("picture") and vp.pictures(str(proj)) == []


def test_never_saved_active_document_is_not_active(proj, apps):
    apps.page.add("")
    apps.page.add(proj / "board.ai")
    r = vp.capture_for_version(str(proj), "0" * 40, ["board.ai"])
    assert r["skipped"] == [{"file": "board.ai", "reason": "not the active document in Page"}]


def test_app_errors_are_skipped(proj, apps):
    apps.open(apps.draw, "plan.dwg")
    apps.open(apps.model, "house.rvt")
    apps.open(apps.page, "board.ai")
    apps.draw.fail["active_document"] = CantAsk("Draw is in the middle of a command.")
    apps.model.fail["picture"] = BridgeError("Model Pro can't make a picture of 'Schedule'.")
    apps.page.shot = b"not a png"
    r = vp.capture_for_version(str(proj), "0" * 40, ["plan.dwg", "house.rvt", "board.ai"])
    assert r["pictures"] == []
    assert {s["file"]: s["reason"] for s in r["skipped"]} == {
        "plan.dwg": "Draw couldn't be asked which document is active: Draw is in the middle of a command.",
        "house.rvt": "Model Pro couldn't take the picture: Model Pro can't make a picture of 'Schedule'.",
        "board.ai": "Page didn't give a PNG picture",
    }
    assert not (proj / ".archgit" / "pictures" / ("0" * 40)).exists()
    assert "FAILED" not in activity_log()  # known problems, already in words


@pytest.mark.parametrize("method,action", [("active_document", "active document"), ("picture", "picture")])
def test_an_unexpected_error_is_skipped_and_written_down(proj, apps, method, action):
    apps.open(apps.draw, "plan.dwg")
    apps.draw.fail[method] = RuntimeError("view is gone")
    [skipped] = vp.capture_for_version(str(proj), "0" * 40, ["plan.dwg"])["skipped"]
    assert skipped["file"] == "plan.dwg" and skipped["reason"].endswith(": view is gone")
    assert f"draw | {action} FAILED" in activity_log()


def test_open_documents_failure_skips_everything(proj, apps, monkeypatch):
    def boom(root):
        raise RuntimeError("bridge down")
    monkeypatch.setattr(sync, "open_documents", boom)
    r = vp.capture_for_version(str(proj), "0" * 40, ["plan.dwg"])
    assert r == {"pictures": [], "skipped": [
        {"file": "plan.dwg", "reason": "couldn't find out which files are open in the apps (bridge down)"}]}


def test_no_files_asks_no_app(proj, apps):
    apps.open(apps.draw, "plan.dwg")
    for files in ([], None, [""]):
        assert vp.capture_for_version(str(proj), "0" * 40, files) == {"pictures": [], "skipped": []}
    assert apps.draw.calls == []
    assert vp.capture_for_version(str(proj), "0" * 40, ["./plan.dwg"])["pictures"]


def test_several_files_and_apps(proj, apps):
    apps.open(apps.draw, "plan.dwg")
    apps.open(apps.model, "house.rvt")
    apps.open(apps.page, "board.ai", active=False)
    apps.draw.shot, apps.model.shot = png(1200, 700), png(800, 500)
    for f in ("plan.dwg", "house.rvt", "board.ai"):
        (proj / f).write_bytes(b"new " + f.encode())
    saved = project.commit(str(proj), "all")
    r = vp.capture_for_version(str(proj), saved["id"], saved["changed"])
    assert sorted((p["file"], p["app"]) for p in r["pictures"]) == [("house.rvt", "model"), ("plan.dwg", "draw")]
    assert r["skipped"] == [{"file": "board.ai", "reason": "not the active document in Page"}]
    pics = {p["file"]: p for p in vp.pictures(str(proj), saved["short"])}
    assert (pics["plan.dwg"]["width"], pics["plan.dwg"]["height"]) == (1200, 700)  # the app's own size is kept
    assert (pics["house.rvt"]["width"], pics["house.rvt"]["height"]) == (800, 500)
    assert len({p["png"] for p in pics.values()}) == 2
    assert vp.picture_bytes(str(proj), saved["id"], "house.rvt") == png(800, 500)


def test_same_file_in_two_apps_and_recapture(proj, apps):
    apps.open(apps.draw, "board.ai", active=False)
    apps.open(apps.page, "board.ai")
    apps.page.shot = png(600, 800)
    saved = save(proj, "board.ai", b"ai-2", "board")
    r = vp.capture_for_version(str(proj), saved["id"], ["board.ai"])
    assert r == {"pictures": [{"file": "board.ai", "app": "page"}], "skipped": []}
    apps.page.shot = png(300, 400)
    vp.capture_for_version(str(proj), saved["id"], ["board.ai"])  # replaces, never duplicates
    pics = vp.pictures(str(proj))
    assert len(pics) == 1 and (pics[0]["width"], pics[0]["height"]) == (300, 400)
    assert Path(pics[0]["png"]).name == "2.png"


def test_the_reasons_of_every_app_that_has_the_file(proj, apps):
    apps.open(apps.draw, "board.ai", active=False)
    apps.open(apps.page, "board.ai")
    apps.page.shot = b""
    assert vp.capture_for_version(str(proj), "0" * 40, ["board.ai"])["skipped"] == [
        {"file": "board.ai", "reason": "not the active document in Draw; Page didn't give a PNG picture"}]


@pytest.mark.parametrize("fails", [False, True])
def test_each_app_is_asked_once_for_its_active_document(proj, apps, fails):
    apps.open(apps.draw, "plan.dwg", active=False)
    apps.open(apps.draw, "board.ai", active=False)
    if fails:
        apps.draw.fail["active_document"] = BridgeError("no")
    assert len(vp.capture_for_version(str(proj), "0" * 40, ["plan.dwg", "board.ai"])["skipped"]) == 2
    assert apps.draw.asked("active_document") == 1


def test_storage_error_is_skipped(proj, apps, monkeypatch):
    apps.open(apps.draw, "plan.dwg")

    def no_disk(path, data):
        raise OSError("disk full")
    monkeypatch.setattr(vp, "_write", no_disk)
    r = vp.capture_for_version(str(proj), "0" * 40, ["plan.dwg"])
    assert r == {"pictures": [], "skipped": [
        {"file": "plan.dwg", "reason": "the picture couldn't be stored: disk full"}]}


def test_png_size():
    assert vp._png_size(png(3, 2)) == (3, 2)
    assert vp._png_size(b"\x89PNG\r\n\x1a\n" + b"\x00" * 30) is None
    assert vp._png_size(b"short") is None
    assert vp._png_size(None) is None


# ------------------------------------------------------------------ pictures / picture_bytes

@pytest.fixture
def history(proj, apps):
    """Three versions: v1 (no picture), v2 picture of plan.dwg, v3 pictures of plan + model."""
    apps.open(apps.draw, "plan.dwg")
    apps.open(apps.model, "sub/model.3dm")
    apps.draw.shot, apps.model.shot = png(20, 10), png(40, 30)
    v2 = save(proj, "plan.dwg", b"dwg-2", "v2")
    vp.capture_for_version(str(proj), v2["id"], v2["changed"])
    apps.draw.shot = png(21, 11)
    (proj / "sub" / "model.3dm").write_bytes(b"3dm-3")
    v3 = save(proj, "plan.dwg", b"dwg-3", "v3")
    vp.capture_for_version(str(proj), v3["id"], v3["changed"])
    return {"v2": v2, "v3": v3}


def test_pictures_by_every_kind_of_name(proj, history):
    v2 = history["v2"]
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


def test_an_app_gets_time_to_answer_right_after_saving(monkeypatch):
    app = FakeConnector("draw")
    asked = []
    monkeypatch.setattr(app, "active_document", lambda seconds: asked.append(seconds) or "/villa/plan.dwg")
    assert vp._ActiveDocuments().of(app) == "/villa/plan.dwg" and asked[0] >= 60
