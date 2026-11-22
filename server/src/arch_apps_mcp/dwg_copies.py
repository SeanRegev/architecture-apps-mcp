"""Hidden DXF copies of DWG drawings (fix 2): DWG can only be read by AutoCAD, so whenever a version
is saved while a project DWG is open in AutoCAD, AutoCAD also writes a DXF copy of it into the
project's history. Compare and combine read those copies (drawing_compare, combine).

CONTRACT
FOLDER: <root>/.archgit/dwg/ ; a copy is "<content id of the DWG>.dxf" (content id = the git blob
  id project.files_at gives for the .dwg), so a copy belongs to exact DWG bytes and never goes stale.

make_copies(root, files) -> {"made": [files], "skipped": [{"file", "reason"}]}
  For each ".dwg" (case-insensitive) in `files` (relative paths) that is OPEN IN AUTOCAD right now
  and saved (no unsaved changes, so its bytes on disk are what AutoCAD has): ask AutoCAD to write a
  DXF of that drawing to a temp file with an ASCII name, then move it to FOLDER under the content
  id of the DWG on disk. Already existing copy -> nothing to do (counted as made).
  It must NOT change the user's drawing: not its name, not its file format, not "saved" state,
  not the current view. (Find the AutoCAD command that writes a DXF copy without renaming the open
  drawing - e.g. a SAVEAS DXF to another path would rename it: not allowed. Check DXFOUT,
  -WBLOCK * <path>.dxf, or COM Document.Export/SaveAs with care; document what is used and why.)
  Windows: through COM (autocad.py). Mac: through live mode jobs (autocad_mac.py) - only when live
  mode is on; otherwise skipped with a plain reason. Drawings that aren't open: skipped silently
  (no reason needed). Never raises: any problem -> skipped with a plain reason. Hebrew paths must work.
  Called after a version is saved (server.project_save, after project.commit) and after the
  automatic "before Claude's changes" version (apps_sync.version_before_change), for the DWG files
  of that version. A failure never fails the save.

dxf_for(root, sha) -> bytes | None     the copy's bytes for a DWG content id, or None.

has_copy(root, sha) -> bool

to_dwg(root, dxf_bytes, dest) -> None
  Turn a combined DXF back into a DWG at `dest` (a path relative to the project root) using AutoCAD:
  open the DXF (temp, ASCII name) in AutoCAD, save it as DWG to a temp path, close it, move the DWG
  into place atomically, and store `dxf_bytes` as the copy of the new DWG's content id. Same
  DWG format version as the existing file at dest when possible.
  Raises CompareError(NEEDS_AUTOCAD) when AutoCAD isn't reachable (Windows: not open; Mac: live
  mode off), CompareError(plain reason) on any other failure (dest untouched).

------------------------------------------------------------------------------- how (decided)
Extra helpers (used by combine.py): require_autocad() raises CompareError(NEEDS_AUTOCAD) when
AutoCAD can't be reached; dwg_bytes(root, dxf_bytes, like=b"") -> the DWG bytes (to_dwg without
writing dest; the copy is stored) so combine can put the DWG in place through the engine's own
safe write. dwg_format(data) -> "2018" / "2013" / ... from a DWG's first 6 bytes ("AC1032"...).

WINDOWS, making a copy - the user's open drawing is never asked to write anything:
  1. the DWG's bytes on disk (they equal AutoCAD's drawing: it has no unsaved changes) are copied
     to a temp file with an ASCII name; the copy's content id is the key.
  2. ObjectDBX side database: app.GetInterfaceObject("ObjectDBX.AxDbDocument.<major version>"),
     .Open(temp dwg), .DxfOut(temp dxf). No window, no dialog, the editor isn't involved at all.
  3. if (2) fails in any way: Documents.Open(temp dwg, ReadOnly=True) -> SaveAs(temp dxf,
     ac2018_dxf=65) -> Close(False), then the user's drawing is made the active one again. Only the
     throwaway copy is renamed by SaveAs; the user's document is never touched.
  Why not the others: Document.SaveAs / SAVEAS / (most likely) DXFOUT on the user's document make
  it BECOME the DXF (later saves would go to the temp file); Document.Export's DXF support is
  poorly documented; -WBLOCK writes DWG.
WINDOWS, to_dwg: Documents.Open(temp dxf) -> SaveAs(temp dwg, the dest's DWG format code: 2000=12,
  2004=24, 2007=36, 2010=48, 2013=60, 2018=64) -> Close(False) -> the user's drawing in front again.
MAC (AutoCAD for Mac has no COM, no ObjectDBX, no vla-; only AutoLISP and commands, in the drawing
  in front, through live mode), making a copy: one live-mode job in the user's drawing:
    FILEDIA 0, (command "_.DXFOUT" <temp.dxf> "16") (16 = full precision; extra prompts answered
    with Enter), FILEDIA back, and it reports the drawing's name and DBMOD before and after.
  The DWG's content id is read before and after; the copy is kept only when the drawing in front
  is the one asked for, DBMOD was 0 before and after and the file on disk didn't change.
  SAFETY NET: if the name AFTER differs (meaning this AutoCAD's DXFOUT renamed the drawing like
  SAVEAS), the same job puts it straight back with SAVEAS <format> <original path> Yes (same
  drawing content, rewritten once), and a marker file (dxfout_renames.txt in ~/ArchApps/autocad)
  turns Mac copies off on that computer for good, with a plain reason.
MAC, to_dwg: a live-mode job starts a one-off AutoCAD script: OPEN <temp.dxf>, SAVEAS <format>
  <temp.dwg>, CLOSE, FILEDIA back, then live mode's own script again (archapps_live.scr). Python
  waits for the DWG to appear (header "AC10", size steady).
TO BE VERIFIED ON A REAL AUTOCAD FOR MAC (pilot), before release:
  a. DXFOUT keeps the drawing's name: after it, the tab/title still shows the .dwg, DBMOD is 0,
     the view didn't move (if not: the safety net above kicks in once).
  b. DXFOUT's command-line prompts with FILEDIA=0 are "file name" then "decimal places" (16).
  c. The script chain of to_dwg: does the script carry on in the DXF document after OPEN, and in
     the user's drawing after CLOSE (live mode comes back by itself)?
  d. Hebrew text and layer names survive DXFOUT (read the copy with project_compare).
  Windows (no machine here either): ObjectDBX DxfOut exists on AxDbDocument for the installed
  version; the fallback works with a read-only open.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import threading
import time
import uuid
from pathlib import Path

from .drawing_compare import CompareError  # noqa: F401

FOLDER = "dwg"
NEEDS_AUTOCAD = ("Combining this DWG needs AutoCAD open (on a Mac: type claude in AutoCAD), so AutoCAD "
                 "can save the combined drawing as DWG.")

COPY_SECONDS = 45.0     # all copies of one save together get at most this long
ASK_SECONDS = 10.0
WORK_SECONDS = 180.0    # one DXF -> DWG for a combine
MARKER = "dxfout_renames.txt"

_FORMATS = {"AC1015": "2000", "AC1018": "2004", "AC1021": "2007", "AC1024": "2010",
            "AC1027": "2013", "AC1032": "2018"}
_DWG_CODE = {"2000": 12, "2004": 24, "2007": 36, "2010": 48, "2013": 60, "2018": 64}
AC2018_DXF = 65

R_MAC_OFF = ("AutoCAD's live mode was off, so no readable copy of this drawing was kept for "
             "comparing versions. Next time, type claude in AutoCAD before saving a version.")
R_UNSAVED = ("It had unsaved changes in AutoCAD, so no readable copy was kept for comparing "
             "versions.")
R_SLOW = "AutoCAD took too long, so no readable copy of this drawing was kept for comparing versions."
R_MAC_RENAMES = ("This AutoCAD for Mac renames the drawing when it writes a DXF, so readable copies "
                 "are turned off on this computer.")
R_CHANGED = "The drawing changed while AutoCAD was writing the copy, so it wasn't kept."
R_NOT_FRONT = "It wasn't the drawing in front in AutoCAD any more, so no copy was kept."
_KNOWN = (R_UNSAVED, R_MAC_RENAMES, R_CHANGED, R_NOT_FRONT)


class _Timeout(Exception):
    pass


# ------------------------------------------------------------------ small helpers
def _folder(root) -> Path:
    from . import project
    return Path(root) / project.REPO_DIR / FOLDER


def _ok_sha(sha) -> bool:
    return isinstance(sha, str) and len(sha) == 40 and all(c in "0123456789abcdef" for c in sha)


def blob_id(path: Path) -> str:
    """The git content id of a file (sha1 over "blob <size>\\0" + bytes), read in chunks."""
    h = hashlib.sha1(f"blob {path.stat().st_size}\0".encode())
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _bytes_id(data: bytes) -> str:
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def dwg_format(data: bytes) -> str:
    return _FORMATS.get(bytes(data[:6]).decode("ascii", "replace"), "2018")


def _looks_dxf(data: bytes) -> bool:
    if data.startswith(b"AutoCAD Binary DXF"):
        return True
    return data.lstrip()[:1] == b"0" and b"EOF" in data[-64:]


def _looks_dwg(data: bytes) -> bool:
    return data[:4] == b"AC10" and len(data) > 6


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{uuid.uuid4().hex[:8]}.part")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def _store(root, sha: str, data: bytes) -> None:
    _write_atomic(_folder(root) / f"{sha}.dxf", data)


def _temp(ext: str) -> Path:
    """A fresh temp file name (ASCII) in Claude's AutoCAD folder."""
    from .util import home
    folder = home("autocad") / "copies"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"c-{uuid.uuid4().hex[:10]}{ext}"


def _cleanup(*paths: Path) -> None:
    for p in paths:
        try:
            if p and p.is_file():
                p.unlink()
        except OSError:
            pass


def _timed(fn, seconds: float):
    """Run fn() with a time limit; a stuck AutoCAD call is left behind in its own thread."""
    box: dict = {}

    def run():
        try:
            box["value"] = fn()
        except BaseException as e:  # noqa: BLE001 - handed to the caller
            box["error"] = e

    t = threading.Thread(target=run, name="dwg-copies", daemon=True)
    t.start()
    t.join(max(0.1, seconds))
    if t.is_alive():
        raise _Timeout()
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _plain(e: BaseException) -> str:
    text = str(e).strip() or type(e).__name__
    return f"AutoCAD couldn't write a readable copy of it ({text.rstrip('.')})."


def _wait_file(path: Path, seconds: float, check) -> bytes:
    """Wait until `path` exists, passes `check` and its size stays the same for a moment."""
    end = time.time() + seconds
    last = -1
    while time.time() < end:
        try:
            size = path.stat().st_size
        except OSError:
            size = -1
        if size > 0 and size == last:
            data = path.read_bytes()
            if check(data):
                return data
        last = size
        time.sleep(0.3)
    raise _Timeout()


# ------------------------------------------------------------------ reading copies
def dxf_for(root: str, sha: str) -> bytes | None:
    if not _ok_sha(sha):
        return None
    try:
        return (_folder(root) / f"{sha}.dxf").read_bytes()
    except OSError:
        return None


def has_copy(root: str, sha: str) -> bool:
    return _ok_sha(sha) and (_folder(root) / f"{sha}.dxf").is_file()


# ------------------------------------------------------------------ is AutoCAD there?
def _win() -> bool:
    from . import autocad
    return bool(autocad.IS_WIN)


def _reachable() -> bool:
    from . import autocad
    from . import autocad_mac as mac
    if autocad.IS_WIN:
        return bool(autocad.running().get("connected"))
    return bool(mac.is_live())


def require_autocad() -> None:
    try:
        ok = _timed(_reachable, ASK_SECONDS)
    except Exception:  # noqa: BLE001
        ok = False
    if not ok:
        raise CompareError(NEEDS_AUTOCAD)


def _open_drawings() -> list[dict] | None:
    """[{"path": AutoCAD's path, "unsaved": bool}] of drawings open in AutoCAD; None = not running.
    Raises _MacOff when AutoCAD for Mac may be open but live mode is off."""
    from . import apps_sync, autocad
    from . import autocad_mac as mac
    if autocad.IS_WIN:
        if not autocad.running().get("connected"):
            return None
        return apps_sync._autocad_list()
    if not mac.is_live():
        if apps_sync._autocad_surely_closed_on_mac():
            return None
        raise _MacOff()
    return apps_sync._autocad_list()


class _MacOff(Exception):
    pass


# ------------------------------------------------------------------ Windows
def _win_restore_front(app, front) -> None:
    from . import autocad
    if front is None:
        return
    try:
        if str(autocad._retry(lambda: app.ActiveDocument.FullName) or "") != str(front.FullName or ""):
            app.ActiveDocument = front
    except Exception:  # noqa: BLE001 - the drawing in front is a nicety
        pass


def _win_front(app):
    from . import autocad
    try:
        return autocad._retry(lambda: app.ActiveDocument)
    except Exception:  # noqa: BLE001
        return None


def _win_convert(src: Path, out: Path, save_type: int, dbx_first: bool) -> None:
    """src -> out through AutoCAD on Windows, never touching the user's documents."""
    from . import autocad
    app = autocad._app()
    if dbx_first:
        try:
            major = str(autocad._retry(lambda: app.Version)).split(".")[0]
            dbx = app.GetInterfaceObject(f"ObjectDBX.AxDbDocument.{major}")
            dbx.Open(str(src))
            dbx.DxfOut(str(out))
            del dbx
            if out.is_file() and out.stat().st_size > 0:
                return
        except Exception:  # noqa: BLE001 - fall back to a read-only copy in the editor
            pass
        _cleanup(out)
    front = _win_front(app)
    doc = None
    try:
        doc = autocad._retry(lambda: app.Documents.Open(str(src), True))
        autocad._retry(lambda: doc.SaveAs(str(out), save_type))
    finally:
        if doc is not None:
            try:
                autocad._retry(lambda: doc.Close(False))
            except Exception:  # noqa: BLE001
                pass
        _win_restore_front(app, front)


def _win_copy(root, disk: Path) -> str:
    """-> the content id the copy was stored under."""
    src, out = _temp(".dwg"), _temp(".dxf")
    try:
        shutil.copyfile(disk, src)
        sha = blob_id(src)
        if has_copy(root, sha):
            return sha
        _win_convert(src, out, AC2018_DXF, True)
        data = out.read_bytes() if out.is_file() else b""
        if not _looks_dxf(data):
            raise CompareError("AutoCAD didn't write the copy")
        _store(root, sha, data)
        return sha
    finally:
        _cleanup(src, out)


# ------------------------------------------------------------------ Mac
_MAC_COPY = """(setq aa-n0 (strcat (getvar "DWGPREFIX") (getvar "DWGNAME")) aa-m0 (getvar "DBMOD")
 aa-fd (getvar "FILEDIA") aa-rn nil)
(if (= aa-m0 0)
 (progn
  (setvar "FILEDIA" 0)
  (command "_.DXFOUT" <<OUT>> "16")
  (while (> (getvar "CMDACTIVE") 0) (command ""))
  (setvar "FILEDIA" aa-fd)
  (if (/= (strcat (getvar "DWGPREFIX") (getvar "DWGNAME")) aa-n0)
   (progn
    (setq aa-rn T aa-ex (getvar "EXPERT"))
    (setvar "EXPERT" 0) (setvar "FILEDIA" 0)
    (command "_.SAVEAS" <<FMT>> aa-n0 "_Y")
    (while (> (getvar "CMDACTIVE") 0) (command ""))
    (setvar "FILEDIA" aa-fd) (setvar "EXPERT" aa-ex)))))
(list aa-n0 aa-m0 (strcat (getvar "DWGPREFIX") (getvar "DWGNAME")) (getvar "DBMOD") (if aa-rn 1 0))"""

_MAC_SCRIPT_JOB = """(setq aa-live (findfile "archapps_live.scr"))
(if aa-live
 (progn
  (setq aa-f (open <<SCR>> "a"))
  (write-line "FILEDIA" aa-f) (write-line (itoa (getvar "FILEDIA")) aa-f)
  (write-line "_.SCRIPT" aa-f) (write-line (strcat "\\"" aa-live "\\"") aa-f)
  (close aa-f)
  (command "_.SCRIPT" <<SCR>>)
  "started")
 "no-live")"""


def _lisp_str(s: str) -> str:
    return '"' + s.replace("\\", "/").replace('"', '\\"') + '"'


def _marker() -> Path:
    from .util import home
    return home("autocad") / MARKER


def _same(a: str, b: str) -> bool:
    def n(p):
        return os.path.normcase(os.path.realpath(os.path.expanduser(str(p))))
    return n(a) == n(b)


def _mac_copy(root, disk: Path, app_path: str, seconds: float) -> str:
    from . import autocad
    if _marker().exists():
        raise CompareError(R_MAC_RENAMES)
    sha = blob_id(disk)
    if has_copy(root, sha):
        return sha
    out = _temp(".dxf")
    try:
        code = _MAC_COPY.replace("<<OUT>>", _lisp_str(str(out))).replace("<<FMT>>", _lisp_str(dwg_format(disk.read_bytes()[:6])))
        v = autocad.run_lisp(code, max(1.0, seconds)).get("result")
        v = (list(v) if isinstance(v, list) else []) + [None] * 5
        n0, m0, n1, m1, renamed = v[:5]
        if renamed == 1:
            try:
                _marker().write_text("DXFOUT renamed the drawing; Mac copies are off.\n", encoding="utf-8")
            except OSError:
                pass
        if not n0 or not _same(n0, app_path):
            raise CompareError(R_NOT_FRONT)
        if m0 not in (0, None):
            raise CompareError(R_UNSAVED)
        data = out.read_bytes() if out.is_file() else b""
        if not _looks_dxf(data):
            raise CompareError("AutoCAD didn't write the copy")
        after = blob_id(disk)
        if renamed == 1:  # put back by the safety net: same drawing, file written again
            _store(root, sha, data)
            _store(root, after, data)
            return after
        if after != sha or m1 not in (0, None):
            raise CompareError(R_CHANGED)
        _store(root, sha, data)
        return sha
    finally:
        _cleanup(out)


# ------------------------------------------------------------------ making copies
def _norm_rel(f) -> str:
    return "/".join(x for x in str(f).strip().replace("\\", "/").split("/") if x not in ("", "."))


def make_copies(root: str, files: list[str]) -> dict:
    out: dict = {"made": [], "skipped": []}
    try:
        return _make(root, files, out)
    except Exception as e:  # noqa: BLE001 - never fails a save
        done = set(out["made"]) | {s["file"] for s in out["skipped"]}
        for f in files or []:
            rel = _norm_rel(f)
            if rel.lower().endswith(".dwg") and rel not in done:
                out["skipped"].append({"file": rel, "reason": _plain(e)})
        return out


def _make(root: str, files, out: dict) -> dict:
    from . import apps_sync
    deadline = time.time() + COPY_SECONDS
    try:
        base = Path(root).resolve()
    except (OSError, RuntimeError):
        return out
    pending = []
    seen = set()
    for f in files or []:
        rel = _norm_rel(f)
        if not rel.lower().endswith(".dwg") or rel in seen:
            continue
        seen.add(rel)
        p = base / rel
        if not p.is_file():
            continue
        try:
            if has_copy(base, blob_id(p)):
                out["made"].append(rel)
                continue
        except OSError:
            continue
        pending.append((rel, p))
    if not pending:
        return out
    try:
        docs = _timed(_open_drawings, ASK_SECONDS)
    except _MacOff:
        out["skipped"] += [{"file": rel, "reason": R_MAC_OFF} for rel, _ in pending]
        return out
    except _Timeout:
        out["skipped"] += [{"file": rel, "reason": R_SLOW} for rel, _ in pending]
        return out
    except Exception as e:  # noqa: BLE001
        out["skipped"] += [{"file": rel, "reason": _plain(e)} for rel, _ in pending]
        return out
    by_rel = {}
    for d in docs or []:
        if isinstance(d, dict):
            r = apps_sync._rel(base, d.get("path"))
            if r is not None:
                by_rel.setdefault(r.lower(), d)
    for rel, p in pending:
        d = by_rel.get(rel.lower())
        if d is None:
            continue  # not open in AutoCAD: nothing to say
        if d.get("unsaved"):
            out["skipped"].append({"file": rel, "reason": R_UNSAVED})
            continue
        left = deadline - time.time()
        if left < 1:
            out["skipped"].append({"file": rel, "reason": R_SLOW})
            continue
        try:
            if _win():
                _timed(lambda p=p: _win_copy(base, p), left)
            else:
                _timed(lambda p=p, d=d, left=left: _mac_copy(base, p, d["path"], left), left + 2)
            out["made"].append(rel)
        except _Timeout:
            out["skipped"].append({"file": rel, "reason": R_SLOW})
        except CompareError as e:
            out["skipped"].append({"file": rel, "reason": str(e) if str(e) in _KNOWN else _plain(e)})
        except Exception as e:  # noqa: BLE001
            out["skipped"].append({"file": rel, "reason": _plain(e)})
    return out


# ------------------------------------------------------------------ back to DWG
def _mac_to_dwg(src: Path, dst: Path, fmt: str, seconds: float) -> None:
    from . import autocad
    scr = _temp(".scr")
    try:
        scr.write_text("\n".join(["FILEDIA", "0", "_.OPEN", f'"{src}"', "_.SAVEAS", fmt, f'"{dst}"',
                                  "_.CLOSE", ""]), encoding="utf-8")
        v = autocad.run_lisp(_MAC_SCRIPT_JOB.replace("<<SCR>>", _lisp_str(str(scr))), ASK_SECONDS * 3).get("result")
        if v != "started":
            raise CompareError("Claude's part in AutoCAD is missing a file; call autocad_check_connection")
        _wait_file(dst, seconds, _looks_dwg)
    finally:
        _cleanup(scr)


def dwg_bytes(root: str, dxf_bytes: bytes, like: bytes = b"") -> bytes:
    """The DWG AutoCAD makes of `dxf_bytes` (format of `like`'s header when given); the copy is
    stored under the new DWG's content id. CompareError(NEEDS_AUTOCAD) / CompareError(plain)."""
    if not isinstance(dxf_bytes, (bytes, bytearray)) or not dxf_bytes:
        raise CompareError("There is no drawing to save as DWG.")
    require_autocad()
    fmt = dwg_format(like) if like else "2018"
    src, dst = _temp(".dxf"), _temp(".dwg")
    try:
        src.write_bytes(bytes(dxf_bytes))
        if _win():
            _timed(lambda: _win_convert(src, dst, _DWG_CODE[fmt], False), WORK_SECONDS)
        else:
            _timed(lambda: _mac_to_dwg(src, dst, fmt, WORK_SECONDS), WORK_SECONDS + ASK_SECONDS * 3)
        data = dst.read_bytes() if dst.is_file() else b""
        if not _looks_dwg(data):
            raise CompareError("AutoCAD didn't save the combined drawing as DWG.")
        _store(root, _bytes_id(data), bytes(dxf_bytes))
        return data
    except CompareError:
        raise
    except _Timeout:
        raise CompareError("AutoCAD took too long to save the combined drawing as DWG.") from None
    except Exception as e:  # noqa: BLE001
        raise CompareError(f"AutoCAD couldn't save the combined drawing as DWG ({str(e).strip().rstrip('.') or type(e).__name__}).") from None
    finally:
        _cleanup(src, dst)


def to_dwg(root: str, dxf_bytes: bytes, dest: str) -> None:
    rel = _norm_rel(dest)
    if not rel:
        raise CompareError("Say where the combined drawing goes.")
    target = Path(root) / rel
    try:
        like = target.read_bytes()[:6] if target.is_file() else b""
    except OSError:
        like = b""
    data = dwg_bytes(root, dxf_bytes, like)
    try:
        _write_atomic(target, data)
    except OSError as e:
        raise CompareError(f"The combined drawing couldn't be written ({e.strerror or e}).") from None
