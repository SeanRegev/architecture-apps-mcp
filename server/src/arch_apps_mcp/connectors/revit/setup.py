"""Puts the ArchApps add-in into each installed Revit. It only writes ArchApps files."""
from __future__ import annotations

import os
import shutil
import zipfile
from pathlib import Path

from ... import __version__
from ...core import system
from ...core.settings import home
from ..addons import ADDONS, content_hash, remove_others

REVIT = ADDONS / "revit"
YEARS = {2023: "net48", 2024: "net48", 2025: "net8", 2026: "net8"}
ADDIN_ID = "6c1f7f0e-3a55-4f7e-9b0e-7d4c2a1b9e21"
ADDIN_XML = """<?xml version="1.0" encoding="utf-8"?>
<RevitAddIns>
  <AddIn Type="Application">
    <Name>ArchApps</Name>
    <Assembly>{assembly}</Assembly>
    <AddInId>{addin_id}</AddInId>
    <FullClassName>ArchApps.Revit.App</FullClassName>
    <VendorId>ArchApps</VendorId>
    <VendorDescription>Architecture Apps for Claude</VendorDescription>
  </AddIn>
</RevitAddIns>
"""


def install() -> list[dict]:
    """Install or update the add-in for every Revit year on this computer."""
    appdata = os.environ.get("APPDATA")
    if not system.is_windows() or not appdata:
        return []
    out = []
    for year, framework in YEARS.items():
        addins = Path(appdata) / "Autodesk" / "Revit" / "Addins" / str(year)
        if _has_revit(year, addins):
            out.append(_install_year(year, REVIT / framework, addins))
    return out


def _has_revit(year: int, addins: Path) -> bool:
    if addins.exists():
        return True
    program_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    return (program_files / "Autodesk" / f"Revit {year}").exists()


def _install_year(year: int, bins: Path, addins: Path) -> dict:
    """One Revit year: copy the build and point Revit's manifest at it."""
    app = f"revit {year}"
    if not (bins / "ArchApps.Revit.dll").exists():
        return {"app": app, "status": "add-in not built yet"}
    handler, pylib = REVIT / "arch_apps_revit.py", REVIT / "pylib.zip"
    tag = content_hash(bins, handler, pylib) if pylib.exists() else content_hash(bins, handler)
    # A new folder per build, so an update never collides with files Revit has open.
    folder = home("revit") / str(year)
    dest = folder / f"{__version__}-{tag}"
    try:
        if not (dest / ".archapps").exists():
            _copy_build(bins, handler, pylib, dest)
            (dest / ".archapps").write_text(tag)
        changed = _write_manifest(addins, dest)
        remove_others(folder, dest.name)
    except OSError as e:
        return {"app": app, "status": f"could not install ({e})"}
    status = "installed; reopen Revit if it is open" if changed else "ready"
    return {"app": app, "status": status, "path": str(dest)}


def _copy_build(bins: Path, handler: Path, pylib: Path, dest: Path) -> None:
    shutil.copytree(bins, dest, dirs_exist_ok=True)
    shutil.copy2(handler, dest / handler.name)
    if pylib.exists():
        with zipfile.ZipFile(pylib) as z:
            z.extractall(dest / "lib")


def _write_manifest(addins: Path, dest: Path) -> bool:
    """Write the .addin file Revit reads. True when it changed, so Revit has to be reopened."""
    addins.mkdir(parents=True, exist_ok=True)
    manifest = addins / "ArchApps.addin"
    xml = ADDIN_XML.format(assembly=dest / "ArchApps.Revit.dll", addin_id=ADDIN_ID)
    if manifest.exists() and manifest.read_text(encoding="utf-8") == xml:
        return False
    manifest.write_text(xml, encoding="utf-8")
    return True
