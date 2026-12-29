"""How much space a project's history takes (storage mission, the overview the AI shows)."""
from __future__ import annotations

from pathlib import Path

from . import project, storage_pack, storage_thin


def _size(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.is_dir() else 0


def usage(path: str) -> dict:
    """-> {"project", "history_bytes" (all of .archgit), "loose_bytes" (not yet compacted),
    "packed_bytes", "pictures_bytes", "files_bytes" (the project's own files now),
    "versions", "thinned_versions", "tip": plain advice or ""}"""
    root = project.find_project(path)
    if root is None:
        raise project.ProjectError("This isn't in a project yet, so there's no history to measure.")
    gd = Path(root) / project.REPO_DIR
    st = project.status(path)
    history = _size(gd)
    packed = _size(gd / "objects" / "pack")
    pictures = _size(gd / "pictures")
    files = sum(f.stat().st_size for f in Path(root).rglob("*")
                if f.is_file() and project.REPO_DIR not in f.relative_to(root).parts)
    try:
        loose = storage_pack.loose_bytes(path)
    except Exception:  # noqa: BLE001 - an overview must not fail
        loose = max(0, _size(gd / "objects") - packed)
    versions = len(project.log(path, limit=100000))
    try:
        gone = len(storage_thin.thinned(path))
    except Exception:  # noqa: BLE001
        gone = 0
    tip = ""
    if loose > storage_pack.AUTO_THRESHOLD_MB * 1024 * 1024:
        tip = "The history can be compacted (stored as differences) to take much less space."
    elif history > 3 * max(files, 1) and versions > 50:
        tip = "Old in-between versions could be thinned out to save space (named ones and approvals stay)."
    return {"project": st["project"], "history_bytes": history, "loose_bytes": loose,
            "packed_bytes": packed, "pictures_bytes": pictures, "files_bytes": files,
            "versions": versions, "thinned_versions": gone, "tip": tip}
