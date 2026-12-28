"""Installs the Rhino plugin and the Revit add-in into the apps' own add-on folders.

Runs by itself every time the connection starts, so users never run a setup step.
It only writes ArchApps files: it never touches the user's drawings or other add-ons.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import zipfile
from pathlib import Path

from . import __version__
from .core.settings import home

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
ADDONS = Path(__file__).resolve().parent / "addons"

RHINO_VERSIONS = ("7.0", "8.0")
REVIT_YEARS = {2023: "net48", 2024: "net48", 2025: "net8", 2026: "net8"}
REVIT_ADDIN_ID = "6c1f7f0e-3a55-4f7e-9b0e-7d4c2a1b9e21"

LAST: list[dict] = []
_lock = threading.Lock()


def _user_home() -> Path:
    return Path.home()


def _hash(*paths: Path) -> str:
    h = hashlib.sha256()
    for p in paths:
        files = sorted(x for x in p.rglob("*") if x.is_file()) if p.is_dir() else [p]
        for f in files:
            h.update(f.name.encode())
            h.update(f.read_bytes())
    return h.hexdigest()[:10]


def _remove_others(parent: Path, keep: str) -> None:
    """Remove older ArchApps versions (our own folders only). Locked files are left for next time."""
    if not parent.is_dir():
        return
    for d in parent.iterdir():
        if d.is_dir() and d.name != keep:
            shutil.rmtree(d, ignore_errors=True)


# ------------------------------------------------------------------ Rhino
def _rhino_base() -> Path | None:
    if IS_WIN:
        appdata = os.environ.get("APPDATA")
        return Path(appdata) / "McNeel" / "Rhinoceros" if appdata else None
    if IS_MAC:
        return _user_home() / "Library" / "Application Support" / "McNeel" / "Rhinoceros"
    return None


def _rhino_installed(base: Path, ver: str) -> bool:
    major = ver.split(".")[0]
    if (base / ver).exists():
        return True
    if IS_WIN:
        pf = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        return (pf / f"Rhino {major}").exists()
    if IS_MAC:
        return Path(f"/Applications/Rhino {major}.app").exists()
    return False


def rhino_build_for(ver: str) -> Path:
    """The plugin build for a Rhino version: Rhino 8 gets the net7.0 build (net48 if that is missing),
    Rhino 7 gets the net48 build."""
    rhino_dir = ADDONS / "rhino"
    if int(ver.split(".")[0]) >= 8:
        net7 = rhino_dir / "net7.0" / "ArchApps.rhp"
        if net7.exists():
            return net7
    return rhino_dir / "net48" / "ArchApps.rhp"


def _rhino_bridge() -> Path:
    # The bridge script is the same for both builds; it ships with the net48 build.
    return ADDONS / "rhino" / "net48" / "arch_apps_rhino_bridge.py"


def _rhino_files(rhp: Path) -> list[Path]:
    bridge = _rhino_bridge()
    return [f for f in (rhp, bridge, bridge.with_name("arch_apps_rhino_stop.py")) if f.exists()]


def _put(src: Path, dest: Path) -> None:
    """Replace in one step: Rhino may have the old file open."""
    tmp = dest.with_name(dest.name + ".new")
    shutil.copy2(src, tmp)
    os.replace(tmp, dest)


def install_rhino() -> list[dict]:
    bridge = _rhino_bridge()
    # Always keep a copy of the bridge where the user can find it, for a manual start.
    if bridge.exists():
        shutil.copy2(bridge, home("rhino") / bridge.name)
    base = _rhino_base()
    if base is None:
        return []
    out, plugins = [], {}
    versions = [v for v in RHINO_VERSIONS if _rhino_installed(base, v)]
    for ver in versions:
        major = ver[0]
        if IS_MAC:
            dest, rhp = _mac_plugin(base, ver, versions)
        else:
            dest, rhp = base / "packages" / ver / "ArchApps" / __version__, rhino_build_for(ver)
        if not rhp.exists():
            out.append({"app": f"rhino {major}", "status": "this version of Claude's tools has no Rhino connection"})
            continue
        files = _rhino_files(rhp)
        tag = _hash(*files)
        marker = dest / ".archapps"
        plugins[major] = str(dest / rhp.name)
        try:
            ready = marker.exists() and marker.read_text().strip() == tag
            if not ready:
                dest.mkdir(parents=True, exist_ok=True)
                for f in files:
                    _put(f, dest / f.name)
            if IS_MAC:
                # Earlier versions put it here, where Rhino for Mac never loaded it.
                shutil.rmtree(base / "packages" / ver / "ArchApps", ignore_errors=True)
            else:
                _write_package_info(dest)
            marker.write_text(tag)
            out.append({"app": f"rhino {major}", "path": str(dest), "status": "ready" if ready else _REOPEN})
        except OSError as e:
            out.append({"app": f"rhino {major}", "status": f"update waiting: ask the user to quit Rhino, then call install_addons ({e})"})
    # The bridge reads this when it is started by hand, to add the plugin to Rhino for good.
    (home("rhino") / "plugin.json").write_text(json.dumps(plugins), encoding="utf-8")
    return out


_REOPEN = "installed; if Rhino is open, quit it completely (Mac: Cmd+Q) and open it again"


def _mac_plugin(base: Path, ver: str, versions: list[str]) -> tuple[Path, Path]:
    """Where Rhino for Mac loads plugins from, and which build goes there. A Mac plugin is a folder
    called Name.rhp that holds Name.rhp.

    Rhino 8 looks in 8.0/MacPlugIns and in the shared MacPlugIns; Rhino 7 only in the shared one.
    With both installed there is one shared copy (the Rhino 7 build, which Rhino 8 can load too), so
    Rhino 8 never finds the same plugin twice."""
    shared, own = base / "MacPlugIns" / "ArchApps.rhp", base / "8.0" / "MacPlugIns" / "ArchApps.rhp"
    if "7.0" in versions:
        shutil.rmtree(own, ignore_errors=True)
        return shared, rhino_build_for("7.0")
    shutil.rmtree(shared, ignore_errors=True)
    return own, rhino_build_for(ver)


def _write_package_info(dest: Path) -> None:
    """Windows: what Rhino's package manager keeps for a package. manifest.txt names the version in use."""
    (dest / "manifest.yml").write_text(
        f"name: ArchApps\nversion: {__version__}\nauthors:\n- Sean Regev\n"
        "description: Connects Claude to Rhino (architecture-apps plugin).\n",
        encoding="utf-8",
    )
    (dest.parent / "manifest.txt").write_text(__version__, encoding="utf-8")
    _remove_others(dest.parent, __version__)


# ------------------------------------------------------------------ Revit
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


def _revit_installed(year: int, addins: Path) -> bool:
    if addins.exists():
        return True
    pf = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    return (pf / "Autodesk" / f"Revit {year}").exists()


def install_revit() -> list[dict]:
    if not IS_WIN:
        return []
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return []
    src = ADDONS / "revit"
    handler, pylib = src / "arch_apps_revit.py", src / "pylib.zip"
    out = []
    for year, fw in REVIT_YEARS.items():
        addins = Path(appdata) / "Autodesk" / "Revit" / "Addins" / str(year)
        if not _revit_installed(year, addins):
            continue
        bins = src / fw
        if not (bins / "ArchApps.Revit.dll").exists():
            out.append({"app": f"revit {year}", "status": "add-in not built yet"})
            continue
        tag = _hash(bins, handler, pylib) if pylib.exists() else _hash(bins, handler)
        # A new folder per build, so an update never collides with files Revit has open.
        folder = home("revit") / str(year)
        dest = folder / f"{__version__}-{tag}"
        try:
            if not (dest / ".archapps").exists():
                shutil.copytree(bins, dest, dirs_exist_ok=True)
                shutil.copy2(handler, dest / handler.name)
                if pylib.exists():
                    with zipfile.ZipFile(pylib) as z:
                        z.extractall(dest / "lib")
                (dest / ".archapps").write_text(tag)
            addins.mkdir(parents=True, exist_ok=True)
            manifest = addins / "ArchApps.addin"
            xml = ADDIN_XML.format(assembly=dest / "ArchApps.Revit.dll", addin_id=REVIT_ADDIN_ID)
            changed = not manifest.exists() or manifest.read_text(encoding="utf-8") != xml
            if changed:
                manifest.write_text(xml, encoding="utf-8")
            _remove_others(folder, dest.name)
            out.append({
                "app": f"revit {year}",
                "status": "installed; reopen Revit if it is open" if changed else "ready",
                "path": str(dest),
            })
        except OSError as e:
            out.append({"app": f"revit {year}", "status": f"could not install ({e})"})
    return out


# ------------------------------------------------------------------ AutoCAD for Mac
BEGIN, END = ";; >>> ArchApps for Claude", ";; <<< ArchApps for Claude"


AUTOCAD_LSP = "archapps_claude.lsp"  # our block as its own file (archapps_knock.scr loads it)
LOADED_LINE = '(aa-step "script loaded in drawing")'


def _lisp_folder(d: Path) -> str:
    """A folder as it goes inside an AutoLISP text: forward slashes, and one at the end."""
    return (str(d).rstrip("/") + "/").replace("\\", "/").replace('"', '\\"')


def _autocad_block(support: Path) -> tuple[str, str]:
    """(our block for this Support folder's acaddoc.lsp, its version). The version changes with any change
    to the text or to a folder in it: a drawing that holds another one loads the new block when Claude
    connects."""
    text = (ADDONS / "autocad" / "archapps_live.lsp").read_text(encoding="utf-8")
    text = text.replace("{DIR}", _lisp_folder(home("autocad"))).replace("{SUPPORT}", _lisp_folder(support))
    text = text.strip() + "\n"
    version = hashlib.sha256(text.encode("utf-8")).hexdigest()[:10]
    return text.replace("{VERSION}", version), version


def autocad_block(support: Path) -> str:
    return _autocad_block(support)[0]


def autocad_files(support: Path) -> dict[str, str]:
    """Claude's own files in this AutoCAD Support folder: name -> text."""
    block, version = _autocad_block(support)
    files = {AUTOCAD_LSP: block + LOADED_LINE + "\n"}
    for scr in sorted((ADDONS / "autocad").glob("archapps_*.scr")):
        text = scr.read_text(encoding="utf-8")
        files[scr.name] = text.replace("{VERSION}", version).replace("{SUPPORT}", _lisp_folder(support))
    return files


def write_autocad_files(d: Path) -> bool:
    """Put Claude's part into one Support folder. True if acaddoc.lsp changed."""
    for name, text in autocad_files(d).items():
        f = d / name
        if not f.exists() or f.read_text(encoding="utf-8", errors="replace") != text:
            tmp = d / (name + ".new")  # in one step: AutoCAD may be reading it
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, f)
    f = d / "acaddoc.lsp"
    old = f.read_text(encoding="utf-8") if f.exists() else ""
    new = merge_block(old, autocad_block(d))
    if new == old:
        return False
    if old and BEGIN not in old:
        backup = d / "acaddoc.lsp.before-archapps"
        if not backup.exists():
            backup.write_text(old, encoding="utf-8")
    f.write_text(new, encoding="utf-8")
    return True


def merge_block(existing: str, block: str) -> str:
    """Put our block into acaddoc.lsp, keeping everything the user wrote around it."""
    if BEGIN in existing and END in existing:
        start = existing.index(BEGIN)
        end = existing.index(END, start) + len(END)
        rest = existing[end:]
        if rest.startswith("\r\n"):
            rest = rest[2:]
        elif rest.startswith("\n"):
            rest = rest[1:]
        return existing[:start] + block + rest
    if existing and not existing.endswith("\n"):
        existing += "\n"
    return existing + ("\n" if existing else "") + block


SKIP_DIRS = {"cache", "caches", "logs", "log", "temp", "tmp", "crashreports", "plotters", "plot styles",
             "fonts", "textures", "materials", "templates", "template", "help"}


def _autodesk_roots() -> list[Path]:
    lib = _user_home() / "Library" / "Application Support"
    return sorted(p for p in lib.glob("Autodesk*") if p.is_dir())


def _autocad_support_dirs(max_depth: int = 7) -> list[Path]:
    """Every AutoCAD (not LT) 'Support' folder under ~/Library/Application Support/Autodesk*,
    whatever the version, language or layout is on this computer."""
    found = []
    for root in _autodesk_roots():
        base = len(root.parts)
        for dirpath, dirnames, _ in os.walk(root):
            here = Path(dirpath)
            depth = len(here.parts) - base
            dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_DIRS] if depth < max_depth else []
            if here.name.lower() != "support":
                continue
            names = [p.lower() for p in here.parts[base:]]
            if any(n.startswith("autocad") for n in names) and not any(n.startswith("autocad lt") for n in names):
                found.append(here)
                dirnames[:] = []
    # Most specific first (roaming user folder before others); stable order.
    return sorted(set(found), key=lambda p: ("roaming" not in [x.lower() for x in p.parts], str(p)))


def _autodesk_overview(limit: int = 30) -> list[str]:
    """What exists under Autodesk (3 levels), to diagnose a computer where nothing was found."""
    out = []
    for root in _autodesk_roots():
        for p in sorted(root.glob("*/*/*"))[:limit] or sorted(root.glob("*"))[:limit]:
            out.append(str(p.relative_to(root.parent)))
    return out[:limit]


def _autocad_version(d: Path) -> str:
    for part in d.parts:
        if part.lower().startswith("autocad"):
            return part.lower()
    return "autocad"


_AUTOCAD_INSTALLED = "installed; nothing to reopen, open drawings are updated when Claude connects"


def install_autocad_mac() -> list[dict]:
    if not IS_MAC or not (ADDONS / "autocad" / "archapps_live.lsp").exists():
        return []
    dirs = _autocad_support_dirs()
    if not dirs:
        if Path("/Applications/Autodesk").exists():
            return [{"app": "autocad",
                     "status": "AutoCAD's settings folder wasn't found. Open AutoCAD with a drawing once, then call install_addons.",
                     "autodesk_folders_seen": _autodesk_overview()}]
        return []
    from . import autocad_mac
    autocad_mac.write_settings()
    stop_app = install_stop_app()
    install_helper_drawing()
    out = []
    for d in dirs:
        version = _autocad_version(d)
        f = d / "acaddoc.lsp"
        try:
            if not write_autocad_files(d):
                out.append({"app": version.lower(), "status": "ready", "path": str(f)})
                continue
            out.append({"app": version.lower(), "status": _AUTOCAD_INSTALLED, "path": str(f),
                        "stop_app": stop_app})
        except OSError as e:
            out.append({"app": version.lower(), "status": f"could not install ({e})"})
    return out


def install_helper_drawing() -> Path | None:
    """The empty drawing Claude opens to connect by itself: a copy of one of AutoCAD's own templates
    (a template is an ordinary drawing with another ending)."""
    from .autocad_mac import HELPER
    from .core.settings import home
    target = home("autocad") / HELPER
    if target.exists():
        return target
    try:
        apps = [a for a in Path("/Applications/Autodesk").glob("AutoCAD*") if " LT" not in a.name]
        found = [f for root in [*_autodesk_roots(), *apps] for f in root.rglob("*.dwt")
                 if f.name.lower() in ("acadiso.dwt", "acad.dwt")]
        if not found:
            return None
        # The oldest version's template opens in every newer one; metric before imperial.
        src = min(found, key=lambda f: (_autocad_version(f), f.name.lower() != "acadiso.dwt", str(f)))
        shutil.copyfile(src, target)  # not its permissions: a read-only drawing would bring up a question
        return target
    except OSError:
        return None


STOP_APP_NAME = "Stop Claude in AutoCAD.app"


def install_stop_app() -> str | None:
    """A tiny Mac app (Spotlight: "Stop Claude") that ends AutoCAD live mode without Esc."""
    if not IS_MAC:
        return None
    from .core.settings import home
    apps = _user_home() / "Applications"
    target = apps / STOP_APP_NAME
    stop_file = str(home("autocad") / "stop.txt").replace('"', '\\"')
    script = (
        f'do shell script "printf app > " & quoted form of "{stop_file}"\n'
        'display notification "AutoCAD is yours again." with title "Claude live mode stopped"'
    )
    marker = target / "Contents" / "Resources" / ".archapps"
    if marker.exists() and marker.read_text(encoding="utf-8") == script:
        return str(target)
    try:
        apps.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(["osacompile", "-o", str(target), "-e", script],
                           capture_output=True, text=True, timeout=60)
        if r.returncode == 0:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(script, encoding="utf-8")
            return str(target)
    except (OSError, subprocess.SubprocessError):
        pass
    return None


# ------------------------------------------------------------------ entry points
def install_all() -> list[dict]:
    with _lock:
        results = []
        for fn in (install_rhino, install_revit, install_autocad_mac):
            try:
                results += fn()
            except Exception as e:  # never let setup break the connection itself
                results.append({"app": fn.__name__.replace("install_", ""), "status": f"setup failed: {e}"})
        LAST[:] = results
        return results


def install_in_background() -> None:
    if os.environ.get("ARCH_APPS_NO_AUTO_INSTALL", "").strip().lower() in ("1", "true", "yes"):
        return
    threading.Thread(target=install_all, daemon=True, name="archapps-install").start()
