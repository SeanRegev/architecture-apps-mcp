"""Black-box tests of the pictures contract (versions/pictures.py docstrings, Phase 2C).

A real temporary project; the apps are made-up connectors (tests/fakes/connector.py) under real names,
and answer with tiny valid PNGs of a known size, so every stored picture can be checked byte for byte.
"""
import json
import struct
import types
from pathlib import Path

import pytest
from fakes.connector import FakeConnector, install, png

from arch_apps_mcp.core import settings
from arch_apps_mcp.core.errors import BridgeError
from arch_apps_mcp.versions import pictures as vp
from arch_apps_mcp.versions import project, sync
from arch_apps_mcp.versions.project import ProjectError


def png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


@pytest.fixture
def proj(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_READ_ONLY", raising=False)
    root = tmp_path / "Villa"
    (root / "plans").mkdir(parents=True)
    (root / "model.3dm").write_bytes(b"3dm v1")
    (root / "plans" / "ground.dwg").write_bytes(b"dwg v1")
    (root / "house.rvt").write_bytes(b"rvt v1")
    (root / "board.ai").write_bytes(b"ai v1")
    (root / "notes.txt").write_text("v1", encoding="utf-8")
    project.init(str(root), "Villa")
    return root.resolve()


@pytest.fixture
def apps(proj, monkeypatch):
    """Four open apps. show(rhino="model.3dm", ...) = what is open right now, and in front."""
    connectors = {name: FakeConnector(name, label) for name, label in (
        ("rhino", "Rhino"), ("autocad", "AutoCAD"), ("revit", "Revit"), ("illustrator", "Illustrator"))}
    connectors["autocad"].shot = png(1234, 567, 20)  # AutoCAD's own size: kept as is
    install(monkeypatch, *connectors.values())

    def show(**files):
        for name, connector in connectors.items():
            connector.docs, connector.front = [], None
            if name in files:
                connector.add(proj / files[name])

    return types.SimpleNamespace(show=show, **connectors)


def save(root: Path, message: str, **changes) -> dict:
    for rel, data in changes.items():
        (root / rel.replace("__", "/")).write_bytes(data)
    return project.commit(str(root), message)


def loose_files(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*")
                  if p.is_file() and ".archgit" not in p.relative_to(root).parts)


def by_file(items):
    return {d["file"]: d for d in items}


# ================================================================== capture_for_version

def test_capture_takes_pictures_of_changed_files_open_in_an_app(proj, apps):
    c = save(proj, "first")
    apps.show(rhino="model.3dm", autocad="plans/ground.dwg")
    out = vp.capture_for_version(str(proj), c["id"], ["model.3dm", "plans/ground.dwg", "notes.txt"])
    assert sorted((p["file"], p["app"]) for p in out["pictures"]) == [("model.3dm", "rhino"),
                                                                     ("plans/ground.dwg", "autocad")]
    assert "notes.txt" not in {p["file"] for p in out["pictures"]}


def test_capture_ignores_open_documents_that_did_not_change(proj, apps):
    c = save(proj, "first")
    apps.show(rhino="model.3dm", revit="house.rvt")
    out = vp.capture_for_version(str(proj), c["id"], ["model.3dm"])
    assert [p["file"] for p in out["pictures"]] == ["model.3dm"]
    assert not apps.revit.asked("picture")  # not even asked


def test_capture_with_nothing_open_takes_no_pictures(proj, apps):
    c = save(proj, "first")
    out = vp.capture_for_version(str(proj), c["id"], ["model.3dm"])
    assert out["pictures"] == []
    assert vp.pictures(str(proj), c["id"]) == []


def test_apps_are_asked_for_about_picture_size(proj, apps):
    c = save(proj, "first")
    apps.show(rhino="model.3dm", revit="house.rvt", illustrator="board.ai")
    vp.capture_for_version(str(proj), c["id"], ["model.3dm", "house.rvt", "board.ai"])
    assert vp.PICTURE_SIZE == 800
    for app in (apps.rhino, apps.revit, apps.illustrator):
        assert ("picture", vp.PICTURE_SIZE) in app.calls


def test_stored_picture_sizes_are_read_from_the_png(proj, apps):
    apps.rhino.shot = png(800, 600)
    c = save(proj, "first")
    apps.show(autocad="plans/ground.dwg", rhino="model.3dm")
    vp.capture_for_version(str(proj), c["id"], ["plans/ground.dwg", "model.3dm"])
    pics = by_file(vp.pictures(str(proj), c["id"]))
    assert (pics["plans/ground.dwg"]["width"], pics["plans/ground.dwg"]["height"]) == (1234, 567)
    w, h = pics["model.3dm"]["width"], pics["model.3dm"]["height"]
    assert max(w, h) == vp.PICTURE_SIZE
    for p in pics.values():
        assert png_size(Path(p["png"]).read_bytes()) == (p["width"], p["height"])


def test_a_failed_capture_is_skipped_with_a_reason_never_raised(proj, apps):
    c = save(proj, "first")
    apps.show(rhino="model.3dm", autocad="plans/ground.dwg")
    apps.rhino.fail["picture"] = BridgeError("Rhino didn't answer in time.")
    out = vp.capture_for_version(str(proj), c["id"], ["model.3dm", "plans/ground.dwg"])
    assert [p["file"] for p in out["pictures"]] == ["plans/ground.dwg"]
    skipped = by_file(out["skipped"])
    assert "model.3dm" in skipped and skipped["model.3dm"]["reason"].strip()
    assert [p["file"] for p in vp.pictures(str(proj), c["id"])] == ["plans/ground.dwg"]


def test_an_unexpected_exception_in_capture_is_skipped(proj, apps):
    c = save(proj, "first")
    apps.show(revit="house.rvt")
    apps.revit.fail["picture"] = RuntimeError("view is a schedule")
    out = vp.capture_for_version(str(proj), c["id"], ["house.rvt"])
    assert out["pictures"] == [] and [s["file"] for s in out["skipped"]] == ["house.rvt"]


def test_open_documents_failing_never_raises(proj, apps, monkeypatch):
    def explode(root):
        raise RuntimeError("apps exploded")

    c = save(proj, "first")
    monkeypatch.setattr(sync, "open_documents", explode)
    out = vp.capture_for_version(str(proj), c["id"], ["model.3dm"])
    assert out["pictures"] == []


def test_app_that_cant_say_what_is_active_is_skipped_not_raised(proj, apps):
    c = save(proj, "first")
    apps.show(autocad="plans/ground.dwg")
    apps.autocad.fail["active_document"] = BridgeError("Claude isn't in AutoCAD right now")
    out = vp.capture_for_version(str(proj), c["id"], ["plans/ground.dwg"])
    assert out["pictures"] == [] and [s["file"] for s in out["skipped"]] == ["plans/ground.dwg"]
    assert not apps.autocad.asked("picture")


def test_a_capture_that_is_not_a_png_never_raises(proj, apps):
    c = save(proj, "first")
    apps.show(autocad="plans/ground.dwg")
    apps.autocad.shot = b"not a picture"
    vp.capture_for_version(str(proj), c["id"], ["plans/ground.dwg"])
    vp.pictures(str(proj), c["id"])  # must not raise either


def test_capture_result_is_json_safe(proj, apps):
    c = save(proj, "first")
    apps.show(rhino="model.3dm")
    apps.autocad.fail["picture"] = BridgeError("x")
    out = vp.capture_for_version(str(proj), c["id"], ["model.3dm", "plans/ground.dwg"])
    assert json.loads(json.dumps(out)) == out
    assert json.loads(json.dumps(vp.pictures(str(proj), c["id"]))) == vp.pictures(str(proj), c["id"])


# ================================================================== storage

def test_pictures_are_stored_only_inside_archgit(proj, apps):
    c = save(proj, "first")
    before = loose_files(proj)
    apps.show(rhino="model.3dm", autocad="plans/ground.dwg", illustrator="board.ai")
    vp.capture_for_version(str(proj), c["id"], ["model.3dm", "plans/ground.dwg", "board.ai"])
    assert loose_files(proj) == before
    assert project.status(str(proj))["clean"] is True  # nothing new for the project to track
    for p in vp.pictures(str(proj), c["id"]):
        png_path = Path(p["png"])
        assert png_path.is_absolute() and png_path.is_file()
        assert (proj / ".archgit") in png_path.resolve().parents


def test_stored_bytes_are_exactly_what_the_app_returned(proj, apps):
    c = save(proj, "first")
    apps.autocad.shot = png(300, 200, 77)
    apps.show(autocad="plans/ground.dwg")
    vp.capture_for_version(str(proj), c["id"], ["plans/ground.dwg"])
    assert vp.picture_bytes(str(proj), c["id"], "plans/ground.dwg") == png(300, 200, 77)


def test_pictures_survive_undo_of_the_version(proj, apps):
    save(proj, "first")
    c = save(proj, "second", **{"model.3dm": b"3dm v2"})
    apps.show(rhino="model.3dm")
    vp.capture_for_version(str(proj), c["id"], ["model.3dm"])
    stored = vp.pictures(str(proj), c["id"])[0]["png"]
    project.undo_last_operation(str(proj))
    assert Path(stored).is_file()


# ================================================================== pictures() / picture_bytes()

@pytest.fixture
def history(proj, apps):
    """Two versions on main (approval on the first), one on option B, each with its own picture."""
    c1 = save(proj, "first")
    apps.rhino.shot = png(800, 100, 1)
    apps.show(rhino="model.3dm")
    vp.capture_for_version(str(proj), c1["id"], ["model.3dm"])
    project.tag(str(proj), "client approved", ref=c1["id"])

    c2 = save(proj, "second", **{"model.3dm": b"3dm v2", "plans__ground.dwg": b"dwg v2"})
    apps.rhino.shot = png(800, 200, 2)
    apps.autocad.shot = png(640, 480, 3)
    apps.show(rhino="model.3dm", autocad="plans/ground.dwg")
    vp.capture_for_version(str(proj), c2["id"], ["model.3dm", "plans/ground.dwg"])

    project.create_branch(str(proj), "Option B")
    c3 = save(proj, "option b roof", **{"model.3dm": b"3dm b"})
    apps.rhino.shot = png(800, 300, 4)
    apps.show(rhino="model.3dm")
    vp.capture_for_version(str(proj), c3["id"], ["model.3dm"])
    project.switch(str(proj), "main")
    return c1, c2, c3


def heights(items):
    return sorted((p["file"], p["height"]) for p in items)


def test_pictures_default_is_the_last_version(proj, history):
    assert heights(vp.pictures(str(proj))) == [("model.3dm", 200), ("plans/ground.dwg", 480)]


def test_pictures_by_full_id_and_by_prefix(proj, history):
    c1, c2, _ = history
    assert heights(vp.pictures(str(proj), c1["id"])) == [("model.3dm", 100)]
    assert heights(vp.pictures(str(proj), c1["id"][:7])) == [("model.3dm", 100)]
    assert heights(vp.pictures(str(proj), c2["short"])) == [("model.3dm", 200), ("plans/ground.dwg", 480)]


def test_pictures_by_option_name(proj, history):
    assert heights(vp.pictures(str(proj), "Option B")) == [("model.3dm", 300)]


def test_pictures_by_approval_name(proj, history):
    assert heights(vp.pictures(str(proj), "client approved")) == [("model.3dm", 100)]


def test_pictures_by_head_tilde(proj, history):
    assert heights(vp.pictures(str(proj), "HEAD~1")) == [("model.3dm", 100)]
    assert heights(vp.pictures(str(proj), "HEAD")) == [("model.3dm", 200), ("plans/ground.dwg", 480)]


def test_pictures_from_a_nested_path_inside_the_project(proj, history):
    assert heights(vp.pictures(str(proj / "plans" / "ground.dwg"), "HEAD")) == \
        [("model.3dm", 200), ("plans/ground.dwg", 480)]


def test_pictures_entries_have_the_contract_fields(proj, history):
    for p in vp.pictures(str(proj)):
        assert set(p) >= {"file", "app", "png", "width", "height"}
    assert by_file(vp.pictures(str(proj)))["plans/ground.dwg"]["app"] == "autocad"


def test_pictures_of_a_version_without_pictures_is_empty(proj, apps):
    save(proj, "first")
    assert vp.pictures(str(proj)) == []


def test_pictures_of_an_unknown_version_raises_project_error(proj, history):
    with pytest.raises(ProjectError):
        vp.pictures(str(proj), "no-such-option")
    with pytest.raises(ProjectError):
        vp.pictures(str(proj), "HEAD~50")


def test_pictures_outside_a_project_raises_project_error(tmp_path, apps):
    other = tmp_path / "elsewhere"
    other.mkdir()
    with pytest.raises(ProjectError):
        vp.pictures(str(other))


def test_picture_bytes_for_a_file(proj, history):
    _, c2, _ = history
    assert vp.picture_bytes(str(proj), c2["id"], "plans/ground.dwg") == png(640, 480, 3)
    assert vp.picture_bytes(str(proj), "HEAD", "model.3dm") == png(800, 200, 2)
    assert vp.picture_bytes(str(proj), "Option B", "model.3dm") == png(800, 300, 4)


def test_picture_bytes_without_file_gives_the_first_picture(proj, history):
    first = vp.pictures(str(proj), "HEAD")[0]
    assert vp.picture_bytes(str(proj), "HEAD") == Path(first["png"]).read_bytes()
    assert vp.picture_bytes(str(proj), "client approved") == png(800, 100, 1)


def test_picture_bytes_errors_when_the_version_has_no_picture(proj, apps):
    save(proj, "first")
    with pytest.raises(ProjectError):
        vp.picture_bytes(str(proj), "HEAD")


def test_picture_bytes_errors_when_that_file_has_no_picture(proj, history):
    with pytest.raises(ProjectError):
        vp.picture_bytes(str(proj), "HEAD", "notes.txt")
    with pytest.raises(ProjectError):
        vp.picture_bytes(str(proj), "HEAD~1", "plans/ground.dwg")


def test_picture_bytes_of_an_unknown_version_raises_project_error(proj, history):
    with pytest.raises(ProjectError):
        vp.picture_bytes(str(proj), "zzzz-not-a-version")
