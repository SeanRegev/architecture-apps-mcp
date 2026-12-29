"""What installing Claude's part into an app has in common: the shipped files, and replacing old ones."""
from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

ADDONS = Path(__file__).resolve().parents[1] / "addons"


def content_hash(*paths: Path) -> str:
    """Short hash of these files and folders, to see whether an installed copy is still the shipped one."""
    digest = hashlib.sha256()
    for path in paths:
        files = sorted(f for f in path.rglob("*") if f.is_file()) if path.is_dir() else [path]
        for file in files:
            digest.update(file.name.encode())
            digest.update(file.read_bytes())
    return digest.hexdigest()[:10]


def put_file(src: Path, dest: Path) -> None:
    """Replace in one step: the app may have the old file open."""
    tmp = dest.with_name(dest.name + ".new")
    shutil.copy2(src, tmp)
    os.replace(tmp, dest)


def remove_others(parent: Path, keep: str) -> None:
    """Remove older ArchApps versions (our own folders only). Locked files are left for next time."""
    if not parent.is_dir():
        return
    for folder in parent.iterdir():
        if folder.is_dir() and folder.name != keep:
            shutil.rmtree(folder, ignore_errors=True)
