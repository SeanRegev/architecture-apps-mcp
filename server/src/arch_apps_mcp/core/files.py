"""Copies of the user's files, and pictures the apps write."""
from __future__ import annotations

import datetime as _dt
import shutil
from pathlib import Path

from .errors import BridgeError


def backup_file(path: str) -> dict:
    src = Path(path).expanduser()
    if not src.is_file():
        raise BridgeError(f"File not found: {src}. If the document was never saved, save it first.")
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    dst = src.with_name(f"{src.stem}_backup-{stamp}{src.suffix}")
    shutil.copy2(src, dst)
    return {"backup": str(dst), "size_bytes": dst.stat().st_size}


def take_image(path: str, prefix_fallback: bool = True) -> bytes:
    """Read a picture an app just wrote, then delete it. Apps sometimes add a suffix
    (e.g. Illustrator's artboard name), so look for files that start with the same name."""
    p = Path(path)
    if not p.exists() and prefix_fallback and p.parent.is_dir():
        cands = sorted(p.parent.glob(p.stem + "*" + p.suffix), key=lambda x: x.stat().st_mtime)
        if cands:
            p = cands[-1]
    if not p.exists():
        raise BridgeError("The app didn't write the picture. It may be showing a dialog; ask the user to check.")
    data = p.read_bytes()
    try:
        p.unlink()
    except OSError:
        pass
    return data
