"""Installs the ArchApps plugin into Rhino's own plugin folders.

It only writes ArchApps files: it never touches the user's models or other plugins.
"""
from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from ... import __version__
from ...core import system
from ...core.settings import home
from .. import addons

VERSIONS = ("7.0", "8.0")

NO_BUILD = "this version of Claude's tools has no Rhino connection"
REOPEN = "installed; if Rhino is open, quit it completely (Mac: Cmd+Q) and open it again"
WAITING = "update waiting: ask the user to quit Rhino, then call install_addons ({error})"


@dataclass(frozen=True)
class _Target:
    """One Rhino version: the plugin build it gets, and the folder that build goes in."""

    version: str
    folder: Path
    build: Path

    @property
    def major(self) -> str:
        return self.version.split(".")[0]

    @property
    def plugin(self) -> Path:
        return self.folder / self.build.name


def install() -> list[dict]:
    """Install or repair the plugin for every Rhino on this computer. -> [{"app", "status", "path"}]"""
    _keep_bridge_for_the_user()
    base = _rhino_folder()
    if base is None:
        return []
    versions = [v for v in VERSIONS if _is_installed(base, v)]
    results, plugins = [], {}
    for version in versions:
        target = _target(base, version, versions)
        app = f"rhino {target.major}"
        if not target.build.exists():
            results.append({"app": app, "status": NO_BUILD})
            continue
        plugins[target.major] = str(target.plugin)
        try:
            status = _install_plugin(base, target)
            results.append({"app": app, "path": str(target.folder), "status": status})
        except OSError as e:
            results.append({"app": app, "status": WAITING.format(error=e)})
    # The bridge reads this when it is started by hand, to add the plugin to Rhino for good.
    (home("rhino") / "plugin.json").write_text(json.dumps(plugins), encoding="utf-8")
    return results


def build_for(version: str) -> Path:
    """The plugin build for a Rhino version: Rhino 8 gets the net7.0 build (net48 if that is missing),
    Rhino 7 gets the net48 build."""
    builds = addons.ADDONS / "rhino"
    if int(version.split(".")[0]) >= 8:
        net7 = builds / "net7.0" / "ArchApps.rhp"
        if net7.exists():
            return net7
    return builds / "net48" / "ArchApps.rhp"


def _bridge() -> Path:
    """The bridge script is the same for both builds; it ships with the net48 build."""
    return addons.ADDONS / "rhino" / "net48" / "arch_apps_rhino_bridge.py"


def _keep_bridge_for_the_user() -> None:
    """Always keep a copy of the bridge where the user can find it, for a manual start."""
    bridge = _bridge()
    if bridge.exists():
        shutil.copy2(bridge, home("rhino") / bridge.name)


def _rhino_folder() -> Path | None:
    """Where Rhino keeps its settings and plugins for this user."""
    if system.is_windows():
        appdata = os.environ.get("APPDATA")
        return Path(appdata) / "McNeel" / "Rhinoceros" if appdata else None
    if system.is_mac():
        return Path.home() / "Library" / "Application Support" / "McNeel" / "Rhinoceros"
    return None


def _is_installed(base: Path, version: str) -> bool:
    """Used before (it has a settings folder), or the program is there."""
    if (base / version).exists():
        return True
    major = version.split(".")[0]
    if system.is_windows():
        return (Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / f"Rhino {major}").exists()
    return Path(f"/Applications/Rhino {major}.app").exists()


def _target(base: Path, version: str, versions: list[str]) -> _Target:
    if system.is_mac():
        return _mac_target(base, version, versions)
    return _Target(version, _package(base, version) / __version__, build_for(version))


def _package(base: Path, version: str) -> Path:
    """Our folder in Rhino's package manager."""
    return base / "packages" / version / "ArchApps"


def _mac_target(base: Path, version: str, versions: list[str]) -> _Target:
    """Where Rhino for Mac loads plugins from, and which build goes there. A Mac plugin is a folder
    called Name.rhp that holds Name.rhp.

    Rhino 8 looks in 8.0/MacPlugIns and in the shared MacPlugIns; Rhino 7 only in the shared one.
    With both installed there is one shared copy (the Rhino 7 build, which Rhino 8 can load too), so
    Rhino 8 never finds the same plugin twice."""
    shared, own = base / "MacPlugIns" / "ArchApps.rhp", base / "8.0" / "MacPlugIns" / "ArchApps.rhp"
    if "7.0" in versions:
        shutil.rmtree(own, ignore_errors=True)
        return _Target(version, shared, build_for("7.0"))
    shutil.rmtree(shared, ignore_errors=True)
    return _Target(version, own, build_for(version))


def _install_plugin(base: Path, target: _Target) -> str:
    """Copy the plugin unless this build is already there. -> the status for the user."""
    files = _plugin_files(target.build)
    tag = addons.content_hash(*files)
    marker = target.folder / ".archapps"
    ready = marker.exists() and marker.read_text().strip() == tag
    if not ready:
        target.folder.mkdir(parents=True, exist_ok=True)
        for file in files:
            addons.put_file(file, target.folder / file.name)
    if system.is_mac():
        # Earlier versions put it here, where Rhino for Mac never loaded it.
        shutil.rmtree(_package(base, target.version), ignore_errors=True)
    else:
        _write_package_info(target.folder)
    marker.write_text(tag)
    return "ready" if ready else REOPEN


def _plugin_files(build: Path) -> list[Path]:
    bridge = _bridge()
    return [f for f in (build, bridge, bridge.with_name("arch_apps_rhino_stop.py")) if f.exists()]


def _write_package_info(folder: Path) -> None:
    """Windows: what Rhino's package manager keeps for a package. manifest.txt names the version in use."""
    (folder / "manifest.yml").write_text(
        f"name: ArchApps\nversion: {__version__}\nauthors:\n- Sean Regev\n"
        "description: Connects Claude to Rhino (architecture-apps plugin).\n",
        encoding="utf-8",
    )
    (folder.parent / "manifest.txt").write_text(__version__, encoding="utf-8")
    addons.remove_others(folder.parent, __version__)
