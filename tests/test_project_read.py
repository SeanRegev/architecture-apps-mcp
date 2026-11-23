"""project.files_at / project.read_file: reading a version's files (used by drawing compare)."""
from __future__ import annotations

from pathlib import Path

import pytest

from arch_apps_mcp import project as pj
from arch_apps_mcp import storage_pack
from arch_apps_mcp.project import ProjectError


@pytest.fixture
def proj(tmp_path):
    d = tmp_path / "וילה"
    (d / "תוכניות").mkdir(parents=True)
    (d / "תוכניות" / "קומה.dxf").write_bytes(b"v1" * 1000)
    (d / "model.3dm").write_bytes(b"rhino-1")
    pj.init(str(d), "Villa")
    pj.commit(str(d), "first")
    (d / "תוכניות" / "קומה.dxf").write_bytes(b"v2" * 1000)
    pj.commit(str(d), "second")
    return d


def test_files_at_version_and_disk(proj: Path):
    v = pj.files_at(str(proj), "HEAD~1")
    assert v["version"] != "disk" and len(v["id"]) == 40 and Path(v["root"]) == proj.resolve()
    assert set(v["files"]) == {"תוכניות/קומה.dxf", "model.3dm"}
    (proj / "new.txt").write_text("x")
    d = pj.files_at(str(proj))
    assert d["version"] == "disk" and d["id"] is None and "new.txt" in d["files"]
    assert d["files"]["model.3dm"] == v["files"]["model.3dm"]
    assert d["files"]["תוכניות/קומה.dxf"] != v["files"]["תוכניות/קומה.dxf"]


def test_read_file_versions_disk_and_packed(proj: Path):
    assert pj.read_file(str(proj), "HEAD~1", "תוכניות/קומה.dxf") == b"v1" * 1000
    assert pj.read_file(str(proj), "HEAD", "תוכניות\\קומה.dxf") == b"v2" * 1000
    (proj / "model.3dm").write_bytes(b"rhino-now")
    assert pj.read_file(str(proj), "", "/model.3dm") == b"rhino-now"
    storage_pack.compact(str(proj))
    assert pj.read_file(str(proj), "HEAD~1", "תוכניות/קומה.dxf") == b"v1" * 1000


def test_read_file_errors(proj: Path):
    with pytest.raises(ProjectError, match="isn't in version"):
        pj.read_file(str(proj), "HEAD", "nope.dxf")
    with pytest.raises(ProjectError, match="isn't in the project folder now"):
        pj.read_file(str(proj), "", "nope.dxf")
    with pytest.raises(ProjectError, match="^too big:"):
        pj.read_file(str(proj), "HEAD", "תוכניות/קומה.dxf", max_bytes=100)
    with pytest.raises(ProjectError, match="^too big:"):
        pj.read_file(str(proj), "", "תוכניות/קומה.dxf", max_bytes=100)
    (proj / "x.bak").write_bytes(b"ignored")
    with pytest.raises(ProjectError, match="isn't in the project folder now"):
        pj.read_file(str(proj), "", "x.bak")
    with pytest.raises(ProjectError):
        pj.read_file(str(proj), "nosuchversion", "model.3dm")
