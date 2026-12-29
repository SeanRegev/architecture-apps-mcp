"""storage.usage: the space overview the AI shows (project_history show="storage")."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp.versions import project, storage, storage_pack, storage_thin  # noqa: E402


def _project(tmp_path, versions=3):
    d = tmp_path / "Villa"
    d.mkdir()
    project.init(str(d), "Villa")
    for i in range(versions):
        (d / "plan.dwg").write_bytes(bytes([i]) * 50_000 + b"plan")
        project.commit(str(d), f"v{i}")
    return d


def test_overview_of_a_small_project(tmp_path):
    d = _project(tmp_path)
    u = storage.usage(str(d / "plan.dwg"))
    assert u["project"] == "Villa" and u["versions"] == 3 and u["thinned_versions"] == 0
    assert u["history_bytes"] >= u["loose_bytes"] > 0 and u["packed_bytes"] == 0
    assert u["files_bytes"] == (d / "plan.dwg").stat().st_size and u["tip"] == ""


def test_overview_after_compacting(tmp_path):
    d = _project(tmp_path)
    storage_pack.compact(str(d))
    u = storage.usage(str(d))
    assert u["packed_bytes"] > 0 and u["loose_bytes"] < u["packed_bytes"]


def test_tip_to_compact_when_much_is_loose(tmp_path, monkeypatch):
    d = _project(tmp_path)
    monkeypatch.setattr(storage_pack, "AUTO_THRESHOLD_MB", 0)
    assert "compacted" in storage.usage(str(d))["tip"]
    (d / "plan.dwg").unlink()  # files_bytes 0 -> still no division problem
    assert storage.usage(str(d))["files_bytes"] == 0


def test_tip_to_thin_a_long_history(tmp_path, monkeypatch):
    import os
    d = tmp_path / "Tower"
    d.mkdir()
    project.init(str(d), "Tower")
    for i in range(5):  # 5 different 50 KB drawings: the history is ~5x the files
        (d / "plan.dwg").write_bytes(os.urandom(50_000))
        project.commit(str(d), f"v{i}")
    monkeypatch.setattr(project, "log", lambda path, limit=20, file="", ref="": [{}] * 60)
    assert "thinned" in storage.usage(str(d))["tip"]


def test_overview_survives_broken_storage_parts(tmp_path, monkeypatch):
    d = _project(tmp_path)

    def boom(*a, **k):
        raise RuntimeError("broken")

    monkeypatch.setattr(storage_pack, "loose_bytes", boom)
    monkeypatch.setattr(storage_thin, "thinned", boom)
    u = storage.usage(str(d))
    assert u["loose_bytes"] > 0 and u["thinned_versions"] == 0


def test_not_a_project(tmp_path):
    with pytest.raises(project.ProjectError, match="isn't in a project"):
        storage.usage(str(tmp_path))
