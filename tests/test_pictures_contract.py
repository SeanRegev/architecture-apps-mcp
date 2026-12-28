"""Black-box tests of the pictures contract (versions/pictures.py docstrings, Phase 2C).

A real temporary project; sync.open_documents and the apps' capture calls are faked and
answer with tiny valid PNGs of a known size, so every stored picture can be checked byte for byte.
"""
import json
import struct
import sys
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import adobe, autocad, revit, rhino  # noqa: E402
from arch_apps_mcp.versions import pictures as vp, project, sync  # noqa: E402
from arch_apps_mcp.core import settings  # noqa: E402
from arch_apps_mcp.versions.project import ProjectError  # noqa: E402
from arch_apps_mcp.core.errors import BridgeError  # noqa: E402


def png(w: int, h: int, shade: int = 0) -> bytes:
    """A valid grayscale PNG of w x h pixels (all one shade)."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + bytes([shade]) * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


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
def apps(proj, tmp_path, monkeypatch):
    """Open documents and the capture calls of each app. st["open"] = what is open right now."""
    st = {"open": [], "asked": [], "fail": {}, "pngs": {}}
    shots = tmp_path / "shots"
    shots.mkdir()

    def open_documents(root):
        assert Path(root).resolve() == proj
        if "open_documents" in st["fail"]:
            raise st["fail"]["open_documents"]
        return {"documents": [dict(d, unsaved=False) for d in st["open"]], "skipped": []}

    def failing(app):
        if app in st["fail"]:
            raise st["fail"][app]

    def active(app):
        """The app's active document = the last one of that app in st["open"] (absolute path)."""
        docs = [d for d in st["open"] if d["app"] == app]
        return str(proj / docs[-1]["path"]) if docs else "(not saved yet)"

    def write_png(name, data):
        p = shots / f"{name}-{len(st['asked'])}.png"
        p.write_bytes(data)
        return str(p)

    def rhino_call(op, timeout=120, **params):
        if op == "capture":
            st["asked"].append(("rhino", max(params.get("width", 0), params.get("height", 0))))
            failing("rhino")
            w, h = params.get("width") or 800, params.get("height") or 600
            data = st["pngs"].get("rhino") or png(w, h, 10)
            st["last_rhino"] = data
            return {"path": write_png("rhino", data), "view": "Perspective"}
        if op == "info":
            return {"path": active("rhino")}
        failing("rhino")
        return {"result": None, "output": "", "changes": {}}

    def acad_capture(zoom_extents=False):
        st["asked"].append(("autocad", None))
        failing("autocad")
        return st["pngs"].get("autocad") or png(1234, 567, 20)  # AutoCAD's own size: kept as is

    def revit_call(op, payload=None, timeout=180):
        if op == "capture":
            st["asked"].append(("revit", (payload or {}).get("size")))
            failing("revit")
            s = (payload or {}).get("size") or 800
            return {"path": write_png("revit", st["pngs"].get("revit") or png(s, s // 2, 30))}
        if op == "info":
            return {"path": active("revit")}
        failing("revit")
        return {"result": None, "output": "", "changes": {}}

    def adobe_capture(app, which="", max_size=1600):
        st["asked"].append((app, max_size))
        failing(app)
        return st["pngs"].get(app) or png(max_size, max_size // 4, 40), {"document": "board.ai"}

    monkeypatch.setattr(sync, "open_documents", open_documents)
    monkeypatch.setattr(rhino, "call", rhino_call)
    monkeypatch.setattr(autocad, "capture", acad_capture)
    monkeypatch.setattr(autocad, "IS_WIN", True)
    monkeypatch.setattr(revit, "call", revit_call)
    monkeypatch.setattr(adobe, "capture", adobe_capture)
    # A picture shows the app's ACTIVE document, so only that one is pictured (contract).
    monkeypatch.setattr(autocad, "info", lambda: {"path": active("autocad")})
    monkeypatch.setattr(adobe, "info", lambda app: {"path": active(app)})
    monkeypatch.setattr(adobe, "is_running", lambda app: True)
    return st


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
    apps["open"] = [{"app": "rhino", "path": "model.3dm"}, {"app": "autocad", "path": "plans/ground.dwg"}]
    out = vp.capture_for_version(str(proj), c["id"], ["model.3dm", "plans/ground.dwg", "notes.txt"])
    assert sorted((p["file"], p["app"]) for p in out["pictures"]) == [("model.3dm", "rhino"),
                                                                     ("plans/ground.dwg", "autocad")]
    assert "notes.txt" not in {p["file"] for p in out["pictures"]}


def test_capture_ignores_open_documents_that_did_not_change(proj, apps):
    c = save(proj, "first")
    apps["open"] = [{"app": "rhino", "path": "model.3dm"}, {"app": "revit", "path": "house.rvt"}]
    out = vp.capture_for_version(str(proj), c["id"], ["model.3dm"])
    assert [p["file"] for p in out["pictures"]] == ["model.3dm"]
    assert all(a != "revit" for a, _ in apps["asked"])  # not even asked


def test_capture_with_nothing_open_takes_no_pictures(proj, apps):
    c = save(proj, "first")
    out = vp.capture_for_version(str(proj), c["id"], ["model.3dm"])
    assert out["pictures"] == []
    assert vp.pictures(str(proj), c["id"]) == []


def test_apps_are_asked_for_about_picture_size(proj, apps):
    c = save(proj, "first")
    apps["open"] = [{"app": "rhino", "path": "model.3dm"}, {"app": "revit", "path": "house.rvt"},
                    {"app": "illustrator", "path": "board.ai"}]
    vp.capture_for_version(str(proj), c["id"], ["model.3dm", "house.rvt", "board.ai"])
    asked = dict(apps["asked"])
    assert asked["rhino"] == vp.PICTURE_SIZE == 800
    assert asked["revit"] == vp.PICTURE_SIZE
    assert asked["illustrator"] == vp.PICTURE_SIZE


def test_stored_picture_sizes_are_read_from_the_png(proj, apps):
    c = save(proj, "first")
    apps["open"] = [{"app": "autocad", "path": "plans/ground.dwg"}, {"app": "rhino", "path": "model.3dm"}]
    vp.capture_for_version(str(proj), c["id"], ["plans/ground.dwg", "model.3dm"])
    pics = by_file(vp.pictures(str(proj), c["id"]))
    assert (pics["plans/ground.dwg"]["width"], pics["plans/ground.dwg"]["height"]) == (1234, 567)
    w, h = pics["model.3dm"]["width"], pics["model.3dm"]["height"]
    assert max(w, h) == vp.PICTURE_SIZE
    for p in pics.values():
        assert png_size(Path(p["png"]).read_bytes()) == (p["width"], p["height"])


def test_a_failed_capture_is_skipped_with_a_reason_never_raised(proj, apps):
    c = save(proj, "first")
    apps["open"] = [{"app": "rhino", "path": "model.3dm"}, {"app": "autocad", "path": "plans/ground.dwg"}]
    apps["fail"]["rhino"] = BridgeError("Rhino didn't answer in time.")
    out = vp.capture_for_version(str(proj), c["id"], ["model.3dm", "plans/ground.dwg"])
    assert [p["file"] for p in out["pictures"]] == ["plans/ground.dwg"]
    skipped = by_file(out["skipped"])
    assert "model.3dm" in skipped and skipped["model.3dm"]["reason"].strip()
    assert [p["file"] for p in vp.pictures(str(proj), c["id"])] == ["plans/ground.dwg"]


def test_an_unexpected_exception_in_capture_is_skipped(proj, apps):
    c = save(proj, "first")
    apps["open"] = [{"app": "revit", "path": "house.rvt"}]
    apps["fail"]["revit"] = RuntimeError("view is a schedule")
    out = vp.capture_for_version(str(proj), c["id"], ["house.rvt"])
    assert out["pictures"] == [] and [s["file"] for s in out["skipped"]] == ["house.rvt"]


def test_open_documents_failing_never_raises(proj, apps):
    c = save(proj, "first")
    apps["fail"]["open_documents"] = RuntimeError("apps exploded")
    out = vp.capture_for_version(str(proj), c["id"], ["model.3dm"])
    assert out["pictures"] == []


def test_mac_autocad_without_live_mode_is_skipped_not_raised(proj, apps, monkeypatch):
    c = save(proj, "first")
    from arch_apps_mcp import autocad_mac
    monkeypatch.setattr(autocad, "IS_WIN", False)
    monkeypatch.setattr(autocad_mac, "is_live", lambda: False)

    def no_live(zoom_extents=False):
        raise BridgeError(autocad_mac.LIVE_HINT)

    monkeypatch.setattr(autocad, "capture", no_live)
    apps["open"] = [{"app": "autocad", "path": "plans/ground.dwg"}]
    out = vp.capture_for_version(str(proj), c["id"], ["plans/ground.dwg"])
    assert out["pictures"] == [] and [s["file"] for s in out["skipped"]] == ["plans/ground.dwg"]


def test_a_capture_that_is_not_a_png_never_raises(proj, apps):
    c = save(proj, "first")
    apps["open"] = [{"app": "autocad", "path": "plans/ground.dwg"}]
    apps["pngs"]["autocad"] = b"not a picture"
    vp.capture_for_version(str(proj), c["id"], ["plans/ground.dwg"])
    vp.pictures(str(proj), c["id"])  # must not raise either


def test_capture_result_is_json_safe(proj, apps):
    c = save(proj, "first")
    apps["open"] = [{"app": "rhino", "path": "model.3dm"}]
    apps["fail"]["autocad"] = BridgeError("x")
    out = vp.capture_for_version(str(proj), c["id"], ["model.3dm", "plans/ground.dwg"])
    assert json.loads(json.dumps(out)) == out
    assert json.loads(json.dumps(vp.pictures(str(proj), c["id"]))) == vp.pictures(str(proj), c["id"])


# ================================================================== storage

def test_pictures_are_stored_only_inside_archgit(proj, apps):
    c = save(proj, "first")
    before = loose_files(proj)
    apps["open"] = [{"app": "rhino", "path": "model.3dm"}, {"app": "autocad", "path": "plans/ground.dwg"},
                    {"app": "illustrator", "path": "board.ai"}]
    vp.capture_for_version(str(proj), c["id"], ["model.3dm", "plans/ground.dwg", "board.ai"])
    assert loose_files(proj) == before
    assert project.status(str(proj))["clean"] is True  # nothing new for the project to track
    for p in vp.pictures(str(proj), c["id"]):
        png_path = Path(p["png"])
        assert png_path.is_absolute() and png_path.is_file()
        assert (proj / ".archgit") in png_path.resolve().parents


def test_stored_bytes_are_exactly_what_the_app_returned(proj, apps):
    c = save(proj, "first")
    apps["pngs"]["autocad"] = png(300, 200, 77)
    apps["open"] = [{"app": "autocad", "path": "plans/ground.dwg"}]
    vp.capture_for_version(str(proj), c["id"], ["plans/ground.dwg"])
    assert vp.picture_bytes(str(proj), c["id"], "plans/ground.dwg") == png(300, 200, 77)


def test_pictures_survive_undo_of_the_version(proj, apps):
    save(proj, "first")
    c = save(proj, "second", **{"model.3dm": b"3dm v2"})
    apps["open"] = [{"app": "rhino", "path": "model.3dm"}]
    vp.capture_for_version(str(proj), c["id"], ["model.3dm"])
    stored = vp.pictures(str(proj), c["id"])[0]["png"]
    project.undo_last_operation(str(proj))
    assert Path(stored).is_file()


# ================================================================== pictures() / picture_bytes()

@pytest.fixture
def history(proj, apps):
    """Two versions on main (approval on the first), one on option B, each with its own picture."""
    c1 = save(proj, "first")
    apps["pngs"]["rhino"] = png(800, 100, 1)
    apps["open"] = [{"app": "rhino", "path": "model.3dm"}]
    vp.capture_for_version(str(proj), c1["id"], ["model.3dm"])
    project.tag(str(proj), "client approved", ref=c1["id"])

    c2 = save(proj, "second", **{"model.3dm": b"3dm v2", "plans__ground.dwg": b"dwg v2"})
    apps["pngs"]["rhino"] = png(800, 200, 2)
    apps["pngs"]["autocad"] = png(640, 480, 3)
    apps["open"] = [{"app": "rhino", "path": "model.3dm"}, {"app": "autocad", "path": "plans/ground.dwg"}]
    vp.capture_for_version(str(proj), c2["id"], ["model.3dm", "plans/ground.dwg"])

    project.create_branch(str(proj), "Option B")
    c3 = save(proj, "option b roof", **{"model.3dm": b"3dm b"})
    apps["pngs"]["rhino"] = png(800, 300, 4)
    apps["open"] = [{"app": "rhino", "path": "model.3dm"}]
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
