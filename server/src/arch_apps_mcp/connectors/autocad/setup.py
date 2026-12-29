"""Puts Claude's part into AutoCAD for Mac. AutoCAD on Windows needs none.

AutoCAD loads acaddoc.lsp from its Support folder with every drawing, so our block goes in there, between
two marker lines. Everything the user wrote around it stays. It never touches drawings.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

from ...core import system
from .. import addons
from .mac import folder, limits

BEGIN, END = ";; >>> ArchApps for Claude", ";; <<< ArchApps for Claude"
STARTUP = "acaddoc.lsp"              # AutoCAD's own name for it
CLAUDE_LSP = "archapps_claude.lsp"   # our block as its own file (archapps_knock.scr loads it)
LOADED_LINE = '(aa-step "script loaded in drawing")'
STOP_APP = "Stop Claude in AutoCAD.app"
APPLICATIONS = Path("/Applications/Autodesk")

INSTALLED = "installed; nothing to reopen, open drawings are updated when Claude connects"
NO_SETTINGS = ("AutoCAD's settings folder wasn't found. Open AutoCAD with a drawing once, "
               "then call install_addons.")

SEARCH_DEPTH = 7
SKIP_DIRS = {"cache", "caches", "logs", "log", "temp", "tmp", "crashreports", "plotters", "plot styles",
             "fonts", "textures", "materials", "templates", "template", "help"}


def install() -> list[dict]:
    """Install or repair Claude's part in every AutoCAD on this Mac. -> [{"app", "status", ...}]"""
    if not system.is_mac() or not _shipped("archapps_live.lsp").exists():
        return []
    supports = support_folders()
    if not supports:
        if not APPLICATIONS.exists():
            return []
        return [{"app": "autocad", "status": NO_SETTINGS, "autodesk_folders_seen": _autodesk_overview()}]
    limits.write_for_autocad()
    stop_app = install_stop_app()
    install_helper_drawing()
    return [_install_in(support, stop_app) for support in supports]


def was_found(results: list[dict]) -> bool:
    """Did install() find AutoCAD's settings folder? AutoCAD makes it when it starts for the first time."""
    return bool(results) and all("wasn't found" not in r["status"] for r in results)


def state() -> list[dict]:
    """Each AutoCAD settings folder: is Claude's part installed, and does it use Claude's folder?"""
    return [_state_of(support) for support in support_folders()]


def _install_in(support: Path, stop_app: str | None) -> dict:
    app, startup = _version(support), str(support / STARTUP)
    try:
        changed = write_files(support)
    except OSError as e:
        return {"app": app, "status": f"could not install ({e})"}
    if not changed:
        return {"app": app, "status": "ready", "path": startup}
    return {"app": app, "status": INSTALLED, "path": startup, "stop_app": stop_app}


def _state_of(support: Path) -> dict:
    block, files = startup_block(support), own_files(support)
    startup = _read(support / STARTUP)
    used = re.search(r'\(setq \*aa-dir\* "([^"]*)"\)', startup)
    return {
        "autocad": _version(support),
        "installed": BEGIN in startup and all((support / name).exists() for name in files),
        "same_folder": bool(used) and used.group(1) == _with_slashes(folder.create()),
        "current": block in startup and all(_read(support / name) == text for name, text in files.items()),
    }


def _read(file: Path) -> str:
    try:
        return file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


# ------------------------------------------------------------------ the texts that go into a Support folder
def startup_block(support: Path) -> str:
    """Our part of this Support folder's acaddoc.lsp."""
    return _block_and_version(support)[0]


def own_files(support: Path) -> dict[str, str]:
    """Claude's own files in this Support folder: name -> text."""
    block, version = _block_and_version(support)
    files = {CLAUDE_LSP: block + LOADED_LINE + "\n"}
    for script in sorted((addons.ADDONS / "autocad").glob("archapps_*.scr")):
        text = script.read_text(encoding="utf-8")
        files[script.name] = text.replace("{VERSION}", version).replace("{SUPPORT}", lisp_folder(support))
    return files


def _block_and_version(support: Path) -> tuple[str, str]:
    """The version changes with any change to the text or to a folder in it: a drawing that holds
    another one loads the new block when Claude connects."""
    text = _shipped("archapps_live.lsp").read_text(encoding="utf-8")
    text = text.replace("{DIR}", lisp_folder(folder.create())).replace("{SUPPORT}", lisp_folder(support))
    text = text.strip() + "\n"
    version = hashlib.sha256(text.encode("utf-8")).hexdigest()[:10]
    return text.replace("{VERSION}", version), version


def lisp_folder(path: Path) -> str:
    """A folder as it goes inside an AutoLISP text."""
    return _with_slashes(path).replace('"', '\\"')


def _with_slashes(path: Path) -> str:
    """Forward slashes, and one at the end."""
    return (str(path).rstrip("/") + "/").replace("\\", "/")


def _shipped(name: str) -> Path:
    return addons.ADDONS / "autocad" / name


# ------------------------------------------------------------------ writing them
def write_files(support: Path) -> bool:
    """Put Claude's part into one Support folder. True if acaddoc.lsp changed."""
    for name, text in own_files(support).items():
        _write_if_other(support / name, text)
    startup = support / STARTUP
    old = startup.read_text(encoding="utf-8") if startup.exists() else ""
    new = merge_block(old, startup_block(support))
    if new == old:
        return False
    if old and BEGIN not in old:
        _keep_original(support, old)
    startup.write_text(new, encoding="utf-8")
    return True


def merge_block(existing: str, block: str) -> str:
    """Put our block into acaddoc.lsp, keeping everything the user wrote around it."""
    if BEGIN in existing and END in existing:
        start = existing.index(BEGIN)
        rest = existing[existing.index(END, start) + len(END):]
        return existing[:start] + block + re.sub(r"\A\r?\n", "", rest)
    if existing and not existing.endswith("\n"):
        existing += "\n"
    return existing + ("\n" if existing else "") + block


def _write_if_other(file: Path, text: str) -> None:
    if file.exists() and file.read_text(encoding="utf-8", errors="replace") == text:
        return
    new = file.with_name(file.name + ".new")  # in one step: AutoCAD may be reading it
    new.write_text(text, encoding="utf-8")
    os.replace(new, file)


def _keep_original(support: Path, text: str) -> None:
    backup = support / f"{STARTUP}.before-archapps"
    if not backup.exists():
        backup.write_text(text, encoding="utf-8")


# ------------------------------------------------------------------ finding AutoCAD's folders
def support_folders() -> list[Path]:
    """Every AutoCAD (not LT) 'Support' folder under ~/Library/Application Support/Autodesk*,
    whatever the version, language or layout is on this computer."""
    found = {support for root in _autodesk_roots() for support in _supports_under(root)}
    # Most specific first (roaming user folder before others); stable order.
    return sorted(found, key=lambda p: ("roaming" not in [x.lower() for x in p.parts], str(p)))


def _supports_under(root: Path) -> list[Path]:
    found = []
    for here_text, subfolders, _ in os.walk(root):
        here = Path(here_text)
        inside = [part.lower() for part in here.parts[len(root.parts):]]
        too_deep = len(inside) >= SEARCH_DEPTH
        subfolders[:] = [] if too_deep else [d for d in subfolders if d.lower() not in SKIP_DIRS]
        if here.name.lower() == "support" and _is_autocad(inside):
            found.append(here)
            subfolders[:] = []
    return found


def _is_autocad(folders: list[str]) -> bool:
    return (any(name.startswith("autocad") for name in folders)
            and not any(name.startswith("autocad lt") for name in folders))


def _autodesk_roots() -> list[Path]:
    library = Path.home() / "Library" / "Application Support"
    return sorted(p for p in library.glob("Autodesk*") if p.is_dir())


def _autodesk_overview(limit: int = 30) -> list[str]:
    """What exists under Autodesk (3 levels), to diagnose a computer where nothing was found."""
    seen = []
    for root in _autodesk_roots():
        for path in sorted(root.glob("*/*/*"))[:limit] or sorted(root.glob("*"))[:limit]:
            seen.append(str(path.relative_to(root.parent)))
    return seen[:limit]


def _version(path: Path) -> str:
    """"autocad 2026", from the first folder in the path that says so."""
    return next((part.lower() for part in path.parts if part.lower().startswith("autocad")), "autocad")


# ------------------------------------------------------------------ the helper drawing and the Stop app
def install_helper_drawing() -> Path | None:
    """The empty drawing Claude opens to connect by itself: a copy of one of AutoCAD's own templates
    (a template is an ordinary drawing with another ending). None: then the user types claude."""
    helper = folder.create() / folder.HELPER
    if helper.exists():
        return helper
    try:
        templates = _templates()
        if not templates:
            return None
        # The oldest version's template opens in every newer one; metric before imperial.
        oldest = min(templates, key=lambda f: (_version(f), f.name.lower() != "acadiso.dwt", str(f)))
        shutil.copyfile(oldest, helper)  # not its permissions: a read-only drawing would bring up a question
        return helper
    except OSError:
        return None


def _templates() -> list[Path]:
    programs = [p for p in APPLICATIONS.glob("AutoCAD*") if " LT" not in p.name]
    return [f for root in [*_autodesk_roots(), *programs] for f in root.rglob("*.dwt")
            if f.name.lower() in ("acadiso.dwt", "acad.dwt")]


def install_stop_app() -> str | None:
    """A tiny Mac app (Spotlight: "Stop Claude") that ends AutoCAD live mode without Esc. None: there is
    still Esc, and the button on the blue frame."""
    target = Path.home() / "Applications" / STOP_APP
    stop_file = str(folder.create() / "stop.txt").replace('"', '\\"')
    script = (
        f'do shell script "printf app > " & quoted form of "{stop_file}"\n'
        'display notification "AutoCAD is yours again." with title "Claude live mode stopped"'
    )
    marker = target / "Contents" / "Resources" / ".archapps"
    if marker.exists() and marker.read_text(encoding="utf-8") == script:
        return str(target)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        made = subprocess.run(["osacompile", "-o", str(target), "-e", script],
                              capture_output=True, text=True, timeout=60)
        if made.returncode != 0:
            return None
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(script, encoding="utf-8")
        return str(target)
    except (OSError, subprocess.SubprocessError):
        return None
