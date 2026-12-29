"""Arrange a proper project folder (Phase 2, mission 2D).

Before a folder becomes a project, check it. Desktop, Downloads, Documents, the home folder, a
drive root, or a folder holding several unrelated projects would track far too much. The AI then
proposes a project folder, shows the plan, and only after the user says yes moves the files in.
Files that may link to other files (AutoCAD xrefs, InDesign/Illustrator linked images, Revit
links, Rhino linked blocks) are COPIED instead of moved, so no link ever breaks; real link fixing
comes later. Every applied plan can be undone (files go back exactly; copies are removed only if
unchanged).

Link detection (heuristic, documented in code): a file of a type that can hold links
(LINKING_TYPES) is treated as linking when its bytes mention the name of another file it would
leave behind or take along (ASCII/UTF-8 and UTF-16LE), or for DXF when it has XREF/IMAGEDEF
entries. When unsure: copy. A file that a linking file which stays behind (copied or not
included) points to is copied too, so the original's links keep working. files=[] is an error.

CONTRACT. Paths returned are absolute for folders and relative to the source folder for files
(forward slashes), sorted. Plans are stored in settings.home("projects/plans") as JSON with an id.
Errors: ProjectError (from project.py) with short plain messages. Never moves or deletes anything
except in apply_plan / undo_plan.

HEURISTICS (all simple on purpose; "when unsure: copy" / "when unsure: not ok"):
- Tracked files are found like the engine finds them: DEFAULT_IGNORES + the folder's .archignore,
  never .archgit, never subfolders that are projects themselves, never links/shortcuts.
- Risky folder: the home folder, a drive / filesystem root, or a folder named like RISKY_FOLDERS
  directly under home (also under home/OneDrive*, where Windows often puts Desktop/Documents).
- Too big: more than MAX_FILES tracked files or more than MAX_BYTES. Counting stops at SCAN_CAP
  files, so a huge folder (like a whole drive) is not read to the end.
- Mixes projects: every drawing (DRAWING_TYPES) gets a group key = the first real word of its
  cleaned name (versions/dates/copies dropped). Generic words (plan, section, תכנית, חתך, ...),
  numbers and sheet codes like A-101 give no key. MIX_GROUPS or more different keys = mixed.
- Default files of a plan: the drawing, files in its folder with the same cleaned name
  ("Villa_v3.dwg", "Villa final.pdf", "Villa.pdf"), files whose names its bytes mention, and again
  the files those linking files mention.
- Mentions are found by looking for '.ext' (the extensions of the folder's files plus the usual
  drawing/image/PDF ones) in the bytes, ASCII/UTF-8 and UTF-16LE, and reading the name before it
  back to a character no file name can hold; it mentions a file when that name ends with the
  file's name (case-blind). This stays fast in folders with thousands of files.
- A LINKING_TYPES file that mentions any file name (of the folder, or anything that looks like a
  drawing/image/PDF file name) or, for DXF, has XREF blocks / IMAGEDEF / underlays, is copied.
  A file mentioned by a linking file that stays where it is (a copied file or a file left behind)
  is copied too, so the link of the original keeps working.
"""
from __future__ import annotations

import datetime as _dt
import errno
import hashlib
import os
import re
import secrets
import shutil
import unicodedata
from pathlib import Path

from ..core import settings
from . import project
from .project import ProjectError

LINKING_TYPES = (".dwg", ".dxf", ".3dm", ".indd", ".ai", ".rvt", ".rfa", ".psd", ".skp")
RISKY_FOLDERS = ("Desktop", "Downloads", "Documents", "שולחן העבודה", "הורדות", "מסמכים")

DRAWING_TYPES = (".dwg", ".dxf", ".3dm", ".rvt", ".rfa", ".skp", ".pln", ".ifc", ".indd", ".ai")
MAX_FILES = 200
MAX_BYTES = 5 * 1024 ** 3
SCAN_CAP = 10_000
MIX_GROUPS = 3
_CHUNK = 1024 * 1024

# Extensions of files that drawings typically link to (to notice links to files elsewhere).
_LINKED_EXTS = ("dwg", "dxf", "dwf", "dgn", "3dm", "rvt", "rfa", "ifc", "skp", "pdf", "png",
                "jpg", "jpeg", "tif", "tiff", "bmp", "gif", "psd", "ai", "eps", "svg", "indd")
_NAME_STOP = set(b'/\\:*?"<>|\x7f') | set(range(32))  # can't be part of a file name

_DXF_LINK_OBJECTS = {"IMAGEDEF", "PDFDEFINITION", "DWFDEFINITION", "DGNDEFINITION",
                     "UNDERLAYDEFINITION"}

_VERSION_TAIL = re.compile(
    r"(?:[\s_\-.]*\(\d+\)|[\s_\-.]+(?:v\d+[a-z]?|ver\.?\s*\d+|version\s*\d+|rev\.?\s*[a-z0-9]{1,3}|"
    r"r\d+|final\d*|copy(?:\s*\(\d+\)|\s*\d+)?|backup|old|new|draft|latest|"
    r"\d{4}[-_.]?\d{2}[-_.]?\d{2}|\d{1,2}[-_.]\d{1,2}[-_.]\d{2,4}|"
    r"סופי|עותק|העתק|גרסה\s*\d*|ישן|חדש))$", re.IGNORECASE)
_GENERIC = {
    "plan", "plans", "section", "sections", "elevation", "elevations", "detail", "details",
    "site", "floor", "ground", "first", "second", "third", "roof", "facade", "sheet", "sheets",
    "layout", "model", "xref", "xrefs", "base", "drawing", "drawings", "dwg", "dxf", "pdf",
    "print", "plot", "area", "areas", "survey", "kitchen", "bath", "bathroom", "furniture",
    "lighting", "electric", "electrical", "plumbing", "ceiling", "door", "doors", "window",
    "windows", "schedule", "render", "image", "logo", "title", "block", "blocks", "new", "old",
    "copy", "final", "draft", "level", "levels", "basement", "parking", "landscape", "cover",
    "תכנית", "תוכנית", "תכניות", "חתך", "חתכים", "חזית", "חזיתות", "פרט", "פרטים", "מפלס",
    "קומה", "קומת", "גג", "מרתף", "מודל", "גיליון", "גליון", "מדידה", "מטבח", "אמבטיה",
    "ריהוט", "תאורה", "חשמל", "אינסטלציה", "תקרה", "תקרות", "דלתות", "חלונות", "פריסה",
    "פריסות", "העמדה", "מגרש", "שטחים", "הגשה", "רקע", "חדש", "ישן", "סופי", "טיוטה",
}
_BAD_NAME_CHARS = set('/\\:*?"<>|')
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
             *(f"lpt{i}" for i in range(1, 10))}
_PLAN_ID = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_PLAN_KEYS = ("plan_id", "source", "target", "move", "copy", "leave", "summary")


# ------------------------------------------------------------------ small helpers

def _nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def _abs(path: str) -> Path:
    return Path(os.path.abspath(os.path.expanduser(str(path))))


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _clean_stem(stem: str) -> str:
    """'Herzliya_Villa_v3_final' -> 'Herzliya Villa' (versions, dates, copies dropped)."""
    s = _nfc(stem).strip()
    while True:
        new = _VERSION_TAIL.sub("", s)
        if new == s:
            break
        s = new
    s = re.sub(r"[\s_]+", " ", s).strip(" -._")
    return s or _nfc(stem).strip()


def _group_key(rel: str) -> str:
    """The project a drawing seems to belong to: the first real word of its cleaned name."""
    stem = _clean_stem(Path(rel).stem).casefold()
    for word in re.split(r"[\s_\-.,()\[\]+&]+", stem):
        word = word.strip("'\"")
        letters = re.sub(r"[^\w]|\d|_", "", word)
        if len(letters) < 2 or word in _GENERIC or letters in _GENERIC:
            continue
        if re.fullmatch(r"[a-z]{1,2}\d+", word):  # sheet codes like a101, ar12
            continue
        return letters
    return ""


def _check_name(name: str) -> str:
    name = _nfc((name or "").strip())
    if (not name or len(name) > 100 or name in (".", "..") or name.endswith((".", " "))
            or any(c in _BAD_NAME_CHARS or ord(c) < 32 or ord(c) == 127 for c in name)
            or name.split(".")[0].strip().casefold() in _RESERVED):
        raise ProjectError(f"'{name}' can't be used as a folder name. Use a short name with "
                           "letters, numbers and spaces (no / \\ : * ? \" < > |).")
    return name


def _sha1(p: Path) -> tuple[str, int]:
    h = hashlib.sha1()
    n = 0
    with open(p, "rb") as f:
        while True:
            b = f.read(_CHUNK)
            if not b:
                break
            h.update(b)
            n += len(b)
    return h.hexdigest(), n


def _project_name(root: str) -> str:
    meta = project._read_json(Path(root) / project.REPO_DIR / project._META, {})
    return (meta.get("name") if isinstance(meta, dict) else None) or Path(root).name


# ------------------------------------------------------------------ finding the files

def _walk(folder: Path, skip: Path | None = None, cap: int | None = None):
    """Files that would be tracked in `folder`, like the engine finds them.
    -> ({rel: (abs path, size)}, capped: bool)"""
    root = project.find_project(str(folder))
    base = Path(root) if root else folder
    pats = project._load_patterns(base)
    lead = folder.relative_to(base).as_posix() if folder != base else ""
    lead = lead + "/" if lead else ""
    out: dict[str, tuple[Path, int]] = {}

    def walk(d: Path, prefix: str) -> bool:
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name)
        except OSError:
            return True
        for e in entries:
            rel = prefix + e.name
            if e.is_symlink() or getattr(e, "is_junction", lambda: False)():
                continue
            if e.is_dir(follow_symlinks=False):
                if (e.name.lower() == project.REPO_DIR or project._ignored(lead + rel, True, pats)
                        or os.path.isdir(os.path.join(e.path, project.REPO_DIR))
                        or (skip is not None and Path(e.path) == skip)):
                    continue
                if not walk(Path(e.path), rel + "/"):
                    return False
            elif e.is_file(follow_symlinks=False) and not project._ignored(lead + rel, False, pats):
                try:
                    size = e.stat(follow_symlinks=False).st_size
                except OSError:
                    size = 0
                out[_nfc(rel)] = (Path(e.path), size)
                if cap is not None and len(out) >= cap:
                    return False
        return True

    complete = walk(folder, "")
    return dict(sorted(out.items())), not complete


def _is_risky(folder: Path) -> str:
    home = Path.home().resolve()
    if folder == home:
        return "This is your home folder: a project here would track everything you have."
    if folder.parent == folder:
        return "This is the top of a whole drive: a project here would track everything on it."
    risky = {_nfc(n).casefold() for n in RISKY_FOLDERS}
    parent = folder.parent
    under_home = parent == home or (parent.parent == home
                                    and parent.name.lower().startswith("onedrive"))
    if under_home and _nfc(folder.name).casefold() in risky:
        return (f"This is your {folder.name} folder: it holds files of many kinds and projects. "
                "Make a folder just for this project instead.")
    return ""


# ------------------------------------------------------------------ link detection

def _ext_regexes(exts) -> tuple[re.Pattern, re.Pattern]:
    """'.ext' written in UTF-8/ASCII and in UTF-16LE, for these extensions (lower case)."""
    alt = sorted(exts, key=lambda e: (-len(e), e))
    rx8 = re.compile(rb"\.(" + b"|".join(e.encode() for e in alt) + rb")(?![a-z0-9])")
    rx16 = re.compile(rb"\.\x00(" + b"|".join(e.encode("utf-16-le") for e in alt)
                      + rb")(?![a-z0-9]\x00)")
    return rx8, rx16


def _back_name(buf: bytes, end: int, utf16: bool) -> str:
    """The run of file-name characters written just before position `end` (where '.ext' is)."""
    start = end
    if utf16:
        while start >= 2 and end - start < 480:
            unit = buf[start - 2:start]
            if unit[1] == 0 and unit[0] in _NAME_STOP:
                break
            start -= 2
        return buf[start:end].decode("utf-16-le", errors="ignore")
    while start >= 1 and end - start < 240 and buf[start - 1] not in _NAME_STOP:
        start -= 1
    return buf[start:end].decode("utf-8", errors="ignore")


def _scan_bytes(p: Path, rx8: re.Pattern, rx16: re.Pattern, keys, own_key: str):
    """File names written inside the file at `p` (ASCII/UTF-8 and UTF-16LE).
    Every '.ext' found is read backwards to the start of its name; the name counts as a
    mention of a file of the folder when the end of it is that file's name (names are compared
    case-blind). -> (set of mentioned keys, outside: a mentioned drawing/image/PDF name that is
    neither this file nor a file of the folder, or "")"""
    found: set[str] = set()
    outside = ""
    tail = b""
    with open(p, "rb") as f:
        while True:
            chunk = f.read(_CHUNK)
            if not chunk:
                break
            buf = (tail + chunk).lower()
            for rx, utf16 in ((rx8, False), (rx16, True)):
                for m in rx.finditer(buf):
                    ext = m.group(1).decode("utf-16-le" if utf16 else "ascii")
                    run = _nfc(_back_name(buf, m.start(), utf16) + "." + ext).casefold()
                    hits = {run[k:] for k in range(len(run) - len(ext) - 1)} & keys
                    if own_key in hits:
                        hits.discard(own_key)
                    elif not hits and not outside and ext in _LINKED_EXTS \
                            and run[:-len(ext) - 1].strip():
                        outside = run
                    found |= hits
            tail = buf[-600:]
    return found, outside


def _dxf_links(p: Path) -> bool:
    """A text DXF with XREF blocks, image definitions or underlays."""
    try:
        with open(p, "rb") as f:
            head = f.read(22)
            if head.startswith(b"AutoCAD Binary DXF"):
                return False
            f.seek(0)
            lines = f.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return False
    in_block = False
    for i in range(0, len(lines) - 1, 2):
        code, value = lines[i].strip(), lines[i + 1].strip()
        if code == "0":
            if value in _DXF_LINK_OBJECTS:
                return True
            in_block = value == "BLOCK"
        elif in_block and code == "70":
            try:
                if int(value) & 4:
                    return True
            except ValueError:
                pass
    return False


class _Links:
    """Cached link facts of the files of one folder."""

    def __init__(self, pool: dict[str, tuple[Path, int]]):
        self.pool = pool
        self.by_name: dict[str, list[str]] = {}
        for rel in pool:
            self.by_name.setdefault(_nfc(rel.rsplit("/", 1)[-1]).casefold(), []).append(rel)
        self.keys = set(self.by_name)
        exts = {Path(k).suffix[1:] for k in self.keys} | set(_LINKED_EXTS)
        self.rx8, self.rx16 = _ext_regexes(e for e in exts if re.fullmatch(r"[a-z0-9]+", e))
        self._cache: dict[str, tuple[set[str], str, bool]] = {}

    def facts(self, rel: str) -> tuple[set[str], str, bool]:
        """-> (files of the folder it mentions, outside name or "", could not read)"""
        if rel not in self._cache:
            p = self.pool[rel][0]
            own_key = _nfc(rel.rsplit("/", 1)[-1]).casefold()
            try:
                names, outside = _scan_bytes(p, self.rx8, self.rx16, self.keys, own_key)
                bad = False
            except OSError:
                names, outside, bad = set(), "", True
            files = {f for n in names for f in self.by_name[n]} - {rel}
            if not bad and not outside and rel.lower().endswith(".dxf") and _dxf_links(p):
                outside = "xref"
            self._cache[rel] = (files, outside, bad)
        return self._cache[rel]

    def link_reason(self, rel: str) -> str:
        """Why a LINKING_TYPES file must be copied, or "" when it seems to link to nothing."""
        if not rel.lower().endswith(LINKING_TYPES):
            return ""
        files, outside, bad = self.facts(rel)
        if bad:
            return "I couldn't read it to check its links, so the original stays in place."
        if files:
            names = ", ".join(sorted(files)[:3]) + (" ..." if len(files) > 3 else "")
            return f"It links to other files ({names}), so the original stays in place."
        if outside:
            return "It links to other files, so the original stays in place."
        return ""


# ------------------------------------------------------------------ plans on disk

def _plans() -> Path:
    return settings.home("projects/plans")


def _plan_path(plan_id: str) -> Path:
    if not isinstance(plan_id, str) or not _PLAN_ID.match(plan_id.strip()):
        raise ProjectError("I can't find that folder plan. Make a new plan.")
    return _plans() / f"{plan_id.strip()}.json"


def _read_plan(plan_id: str) -> tuple[Path, dict]:
    pp = _plan_path(plan_id)
    data = project._read_json(pp, None)
    if not isinstance(data, dict) or not all(k in data for k in _PLAN_KEYS):
        raise ProjectError("I can't find that folder plan. Make a new plan.")
    return pp, data


def _save(pp: Path, data: dict) -> None:
    project._write_json(pp, data)


# ------------------------------------------------------------------ the contract

def check_folder(path: str) -> dict:
    """Is the folder of `path` (or `path` if a folder) a good project folder?
    -> {"folder", "ok": bool, "risky": bool, "reason": plain text or "", "files": count of files
        that would be tracked, "kinds": {".dwg": 3, ...}, "already_project": name or None,
        "suggested_name": a name from the drawing's name / folder}
    ok is False when risky, when it would track more than ~200 files or ~5 GB, or when it seems to
    mix projects (several unrelated drawing name groups)."""
    p = _abs(path)
    if not p.exists():
        raise ProjectError(f"I can't find '{path}'.")
    p = p.resolve()
    folder = p if p.is_dir() else p.parent
    root = project.find_project(str(folder))
    already = _project_name(root) if root else None

    risky_reason = _is_risky(folder)
    files, capped = _walk(folder, cap=SCAN_CAP)
    total = sum(size for _, size in files.values())
    kinds: dict[str, int] = {}
    for rel in files:
        ext = Path(rel).suffix.lower() or "(no type)"
        kinds[ext] = kinds.get(ext, 0) + 1
    drawings = [r for r in files if r.lower().endswith(DRAWING_TYPES)]
    groups = {k for k in map(_group_key, drawings) if k}

    reason = risky_reason
    if not reason and (capped or len(files) > MAX_FILES):
        count = f"more than {SCAN_CAP:,}" if capped else f"{len(files):,}"
        reason = (f"It has {count} files: too many for one project. "
                  "Make a folder just for this project instead.")
    if not reason and total > MAX_BYTES:
        reason = (f"It holds {total / 1024 ** 3:.1f} GB: too much for one project. "
                  "Make a folder just for this project instead.")
    if not reason and len(groups) >= MIX_GROUPS:
        reason = ("It seems to hold drawings of several different projects. "
                  "Make a folder for each project instead.")
    ok = not reason
    if ok and already:
        reason = f"It is already the project '{already}'."

    if p.is_file():
        suggested = _clean_stem(p.stem)
    elif not risky_reason and folder.name:
        suggested = _clean_stem(folder.name)
    elif drawings:
        newest = max(drawings, key=lambda r: (files[r][0].stat().st_mtime, r))
        suggested = _clean_stem(Path(newest).stem)
    else:
        suggested = ""
    return {"folder": str(folder), "ok": ok, "risky": bool(risky_reason), "reason": reason,
            "files": len(files), "kinds": dict(sorted(kinds.items())),
            "already_project": already, "suggested_name": suggested}


def _rel_in(source: Path, f: str) -> str:
    s = _nfc(str(f).strip().replace("\\", "/"))
    if os.path.isabs(s) or re.match(r"^[A-Za-z]:/", s):
        try:
            s = _abs(s).relative_to(source).as_posix()
        except ValueError:
            raise ProjectError(f"'{f}' is not in the folder '{source.name}'.") from None
    parts = [x for x in s.split("/") if x not in ("", ".")]
    if ".." in parts or not parts:
        raise ProjectError(f"'{f}' is not in the folder '{source.name}'.")
    return "/".join(parts)


def _pick(source: Path, pool: dict, files: list[str]) -> set[str]:
    chosen: set[str] = set()
    for f in files:
        rel = _rel_in(source, f)
        if rel in pool:
            chosen.add(rel)
            continue
        under = [r for r in pool if r.startswith(rel + "/")]
        if under:
            chosen.update(under)
            continue
        q = source.joinpath(*rel.split("/"))
        if not q.exists():
            raise ProjectError(f"I can't find '{f}' in the folder '{source.name}'.")
        raise ProjectError(f"'{f}' can't be moved: it is a backup, temporary or system file, "
                           "or part of another project.")
    return chosen


def _default(drawing: str, pool: dict, links: _Links) -> set[str]:
    folder = drawing.rsplit("/", 1)[0] if "/" in drawing else ""
    key = _clean_stem(Path(drawing).stem).casefold()
    chosen = {drawing}
    for rel in pool:
        rf = rel.rsplit("/", 1)[0] if "/" in rel else ""
        if rf == folder and _clean_stem(Path(rel).stem).casefold() == key:
            chosen.add(rel)
    chosen |= links.facts(drawing)[0]
    todo = [r for r in chosen if r.lower().endswith(LINKING_TYPES)]
    seen = {drawing}
    while todo:
        rel = todo.pop()
        if rel in seen:
            continue
        seen.add(rel)
        for other in links.facts(rel)[0]:
            if other not in chosen:
                chosen.add(other)
                if other.lower().endswith(LINKING_TYPES):
                    todo.append(other)
    return chosen


def _summary(name: str, move: list, copy: list) -> str:
    total = len(move) + len(copy)
    text = f"Make folder '{name}' and move {_plural(total, 'file')} in"
    if copy:
        n = len(copy)
        if all(c["reason"].startswith("It links") for c in copy):
            why = "it links" if n == 1 else "they link"
            text += f" ({n} copied because {why} to other files)"
        else:
            text += f" ({n} copied instead of moved, so links between files keep working)"
    return text + "."


def plan(path: str, name: str, files: list[str] | None = None) -> dict:
    """Propose moving files into a new project folder `name` created next to them (inside the
    source folder). files: which files (relative to the source folder); default = the drawing of
    `path` plus files that look related (same name stem, files it mentions, its sheets/xrefs).
    -> {"plan_id", "source", "target", "move": [files], "copy": [{"file", "reason"}],
        "leave": [files not included], "summary": one plain line to show the user}
    Errors: target exists and isn't empty; name invalid; nothing to move."""
    p = _abs(path)
    if not p.exists():
        raise ProjectError(f"I can't find '{path}'.")
    p = p.resolve()
    source = p if p.is_dir() else p.parent
    root = project.find_project(str(source))
    if root:
        raise ProjectError(f"This folder is already part of the project '{_project_name(root)}', "
                           "so it doesn't need a new project folder.")
    name = _check_name(name)
    target = source / name
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise ProjectError(f"There is already a folder or file called '{name}' here, with things "
                           "in it. Choose another name.")
    pool, _ = _walk(source, skip=target)
    links = _Links(pool)
    if files is not None and not files:
        raise ProjectError("No files were chosen to move. Say which files belong to the project.")
    if files:
        chosen = _pick(source, pool, files)
    elif p.is_file():
        drawing = _nfc(p.relative_to(source).as_posix())
        if drawing not in pool:
            raise ProjectError(f"'{p.name}' is a backup, temporary or system file, "
                               "so it isn't moved into a project.")
        chosen = _default(drawing, pool, links)
    else:
        chosen = set()
    if not chosen:
        raise ProjectError("There is nothing to move. Tell me which drawing or files belong "
                           "to this project.")

    copy: dict[str, str] = {}
    for rel in sorted(chosen):
        why = links.link_reason(rel)
        if why:
            copy[rel] = why
    # Files linked by a linking file that stays in place (copied, or left behind) are copied
    # too, so that the original's link keeps working.
    leave = sorted(set(pool) - chosen)
    stayers = sorted(copy) + [r for r in leave if r.lower().endswith(LINKING_TYPES)]
    for s in stayers:
        for linked in sorted(links.facts(s)[0]):
            if linked in chosen and linked not in copy:
                copy[linked] = f"'{s}' links to it and stays where it is, so the original stays too."
    move = sorted(chosen - set(copy))
    copy_list = [{"file": f, "reason": copy[f]} for f in sorted(copy)]

    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    plan_id = f"{stamp}-{secrets.token_hex(3)}"
    out = {"plan_id": plan_id, "source": str(source), "target": str(target), "move": move,
           "copy": copy_list, "leave": leave, "summary": _summary(name, move, copy_list)}
    _save(_plans() / f"{plan_id}.json",
          {**out, "name": name, "created": project._now_iso(), "applied": False,
           "undone": False, "made_target": False, "record": []})
    return out


def load_plan(plan_id: str) -> dict:
    """The stored plan (same shape as plan() returns, plus "applied": bool, "undone": bool).
    Errors: unknown plan."""
    _, data = _read_plan(plan_id)
    out = {k: data[k] for k in _PLAN_KEYS}
    out["applied"] = bool(data.get("applied"))
    out["undone"] = bool(data.get("undone"))
    return out


def _copy_new(src: Path, dst: Path) -> tuple[str, int]:
    """Copy src to a NEW file dst (never overwrites), with dates. -> (sha1, size) of the copy."""
    h = hashlib.sha1()
    n = 0
    with open(src, "rb") as fs:
        fd = open(dst, "xb")  # fails if dst exists: never overwrite
        try:
            with fd:
                while True:
                    b = fs.read(_CHUNK)
                    if not b:
                        break
                    h.update(b)
                    n += len(b)
                    fd.write(b)
            shutil.copystat(src, dst)
        except BaseException:
            try:
                dst.unlink()
            except OSError:  # pragma: no cover - the half copy can't be removed
                pass
            raise
    return h.hexdigest(), n


def _move(src: Path, dst: Path) -> tuple[str, int]:
    """Move src to the new place dst (never overwrites). Across drives: copy, check, delete.
    -> (sha1, size)"""
    if dst.exists():
        raise FileExistsError(str(dst))
    sha, size = _sha1(src)
    try:
        os.replace(src, dst)
        return sha, size
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
    got, n = _copy_new(src, dst)
    if (got, n) != (sha, size) or _sha1(dst) != (sha, size):
        dst.unlink()
        raise OSError(errno.EIO, "the copy on the other drive didn't match the original")
    try:
        os.unlink(src)
    except OSError:
        dst.unlink()
        raise
    return sha, size


def _why(e: BaseException, what: str) -> str:
    if isinstance(e, FileExistsError):
        return "A file with this name is already in the new folder, so I didn't overwrite it."
    if isinstance(e, FileNotFoundError):
        return "It is no longer there."
    if isinstance(e, PermissionError):
        return f"It is in use by another program, or I'm not allowed to {what} it."
    if isinstance(e, OSError) and e.errno == errno.ENOSPC:
        return "The drive is full."
    return f"I couldn't {what} it ({getattr(e, 'strerror', None) or e})."


def apply_plan(plan_id: str) -> dict:
    """Do it (only after the user said yes). Never overwrites. Files open in an app with unsaved
    changes are refused (caller checks apps first), files locked by an app are reported as failed.
    -> {"target", "moved": [files], "copied": [files], "failed": [{"file", "reason"}]}"""
    pp, data = _read_plan(plan_id)
    if data.get("undone"):
        raise ProjectError("This plan was undone. Make a new plan.")
    if data.get("applied"):
        raise ProjectError("This plan was already carried out.")
    source, target = Path(data["source"]), Path(data["target"])
    if not source.is_dir():
        raise ProjectError(f"The folder '{source}' is no longer there.")
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise ProjectError(f"There is already a folder or file called '{target.name}' with things "
                           "in it now. Make a new plan with another name.")
    made = not target.exists()
    try:
        target.mkdir(parents=False, exist_ok=True)
    except OSError as e:
        raise ProjectError(f"I couldn't make the folder '{target.name}' "
                           f"({getattr(e, 'strerror', None) or e}).") from None
    data.update(applied=True, made_target=made, record=[])
    _save(pp, data)

    jobs = [("copy", c["file"]) for c in data["copy"]] + [("move", f) for f in data["move"]]
    moved, copied, failed = [], [], []
    for i, (kind, rel) in enumerate(jobs):
        src = source.joinpath(*rel.split("/"))
        dst = target.joinpath(*rel.split("/"))
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if kind == "copy":
                if not src.is_file():
                    raise FileNotFoundError(str(src))
                sha, size = _copy_new(src, dst)
            else:
                sha, size = _move(src, dst)
        except OSError as e:
            failed.append({"file": rel, "reason": _why(e, kind)})
            failed += [{"file": r, "reason": "Not done: I stopped after the problem above."}
                       for _, r in jobs[i + 1:]]
            break
        (copied if kind == "copy" else moved).append(rel)
        data["record"].append({"file": rel, "action": "copied" if kind == "copy" else "moved",
                               "size": size, "sha1": sha})
        _save(pp, data)
    data["failed"] = failed
    _save(pp, data)
    return {"target": str(target), "moved": sorted(moved), "copied": sorted(copied),
            "failed": failed}


def _remove_empty_dirs(top: Path) -> None:
    """Remove empty folders inside `top`, deepest first, then `top` itself if empty."""
    for d, _, _ in sorted(os.walk(top), key=lambda t: -len(t[0])):
        try:
            os.rmdir(d)
        except OSError:
            pass


def undo_plan(plan_id: str) -> dict:
    """Put moved files back where they were and remove copies that are unchanged.
    -> {"restored": [files], "removed_copies": [files], "kept": [{"file", "reason"}]}
    Errors: unknown plan; plan not applied; already undone."""
    pp, data = _read_plan(plan_id)
    if data.get("undone"):
        raise ProjectError("This plan was already undone.")
    if not data.get("applied"):
        raise ProjectError("This plan wasn't carried out, so there is nothing to undo.")
    source, target = Path(data["source"]), Path(data["target"])
    restored, removed, kept = [], [], []
    for rec in reversed(data.get("record", [])):
        rel = rec["file"]
        here = target.joinpath(*rel.split("/"))
        back = source.joinpath(*rel.split("/"))
        if not here.is_file():
            if rec["action"] == "moved":
                kept.append({"file": rel, "reason": "It is no longer in the new folder."})
            continue
        if rec["action"] == "copied":
            try:
                same = _sha1(here) == (rec["sha1"], rec["size"])
            except OSError:
                same = False
            if not same:
                kept.append({"file": rel, "reason": "It was changed after it was copied, so I "
                             "left it in the new folder."})
                continue
            try:
                here.unlink()
                removed.append(rel)
            except OSError as e:
                kept.append({"file": rel, "reason": _why(e, "remove")})
            continue
        if back.exists():
            kept.append({"file": rel, "reason": "Another file is now in its old place, so I left "
                         "it in the new folder."})
            continue
        try:
            back.parent.mkdir(parents=True, exist_ok=True)
            _move(here, back)
            restored.append(rel)
        except OSError as e:
            kept.append({"file": rel, "reason": _why(e, "move")})
    if target.is_dir():
        _remove_empty_dirs(target)
    data["undone"] = True
    data["undo"] = {"restored": restored, "removed_copies": removed, "kept": kept}
    _save(pp, data)
    return {"restored": sorted(restored), "removed_copies": sorted(removed),
            "kept": sorted(kept, key=lambda k: k["file"])}
