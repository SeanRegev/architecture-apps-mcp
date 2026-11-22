"""Project version control: "git for architects".

One repo per project folder. Real git underneath (dulwich, pure Python), hidden from the user:
the repo lives in a hidden `.archgit` folder at the project root, as a *bare* git repository
(objects + refs only). The engine builds trees from the files on disk itself and writes files
back itself, so there is no git index and nothing git-specific in the project folder. Users never
see git words; the AI tools in server.py translate.

CONTRACT (Phase 1). Every public function:
  - takes `path`: any file or folder inside the project (the project root is found by walking up
    to the folder that holds `.archgit`), except `init`, which takes the folder to track;
  - returns plain JSON-safe dicts/lists (str, int, bool, None, list, dict) - no Path objects;
  - raises ProjectError (a BridgeError) with a short, plain-language message on any user-level
    problem (not a project, unknown version, nothing to commit, would lose uncommitted work...).

Words used below:
  ref      - how a version is named: a commit id or a unique prefix of one (>= 4 hex chars),
             a branch ("option") name, a tag ("approval") name, "HEAD", or "HEAD~N".
  files    - paths relative to the project root, always with forward slashes, sorted.
  changes  - {"added": [files], "changed": [files], "deleted": [files]}.
  id       - full 40-char commit id; `short` is its first 8 chars.

Tracking rules: every file under the root is tracked except the default ignore patterns below,
anything matched by an optional `.archignore` file at the root (gitignore-style lines, `#`
comments), and the `.archgit` folder itself. Empty folders are not tracked.

Safety rule (the most important one): no operation may overwrite or delete a file that has
uncommitted changes unless the caller passed put_aside=True, in which case those changes are
first put aside (stashed) and the result says so. Every operation that changes refs or files is
recorded in the operation log and can be undone with undo_last_operation().

IMPLEMENTATION NOTES
  Layout of .archgit: a bare git repo (HEAD, objects/, refs/) plus
    project.json   {"name", "created", "format"}
    stash.json     put-aside list, newest first; each stash is a commit kept alive by
                   refs/archgit/stash/<id> (those refs are never deleted, so undo can bring a
                   dropped stash back)
    oplog.jsonl    one JSON object per operation (see _record); the snapshot of the working
                   folder taken just before each operation is a commit at refs/archgit/ops/<n>
    cache.json     (size, mtime_ns) -> blob id cache, so unchanged drawings are not re-read
    tag_order.json creation time (ns) of each approval, to order approvals made in one second
    lock           present while a write operation runs (older than _LOCK_STALE s = stale)
  Blobs are written and read with our own streaming code (loose objects, zlib level 1, 1 MiB
  chunks) so a 500 MB drawing is never held in memory; dulwich handles trees, commits, tags and
  refs. storage_pack may pack them later; packed blobs are read with its lean reader.
  Option/approval names may contain spaces and any letters: in the ref name every character that
  is not a letter, digit, "-" or "_" is %-encoded (e.g. "Option B" -> refs/heads/Option%20B).
  Names are compared without regard to upper/lower case (Windows and macOS file systems).
  Ignore patterns (gitignore-style, simplified, case-insensitive):
    "name" / "*.ext"   (no "/")  matches a file or folder name at any depth
    "folder/"          (ends "/") matches folders only, at any depth (everything inside is ignored)
    "a/b*.png", "/x"   (has "/") matched against the whole path from the root ("*" may span "/")
    "!negation" lines are not supported and are skipped.
  Symbolic links, and sub-folders that are projects of their own (hold their own .archgit),
  are never tracked or touched.
"""
from __future__ import annotations

import contextlib
import datetime as _dt
import fnmatch
import getpass
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import unicodedata
import zlib
from pathlib import Path
from urllib.parse import unquote

from dulwich.diff_tree import tree_changes
from dulwich.objects import Commit, Tag, Tree
from dulwich.refs import check_ref_format
from dulwich.repo import Repo

from .util import BridgeError

REPO_DIR = ".archgit"
IGNORE_FILE = ".archignore"
LARGE_FILE_BYTES = 100 * 1024 * 1024  # status lists tracked files above this size under "large"
MAIN_BRANCH = "main"

# Never tracked: backups, temp/lock files of the apps, OS junk, older version folders.
DEFAULT_IGNORES = [
    REPO_DIR + "/",
    ".archapps-versions/",
    "*_backup-*",          # backups made by backup_file / the safety net
    "*.bak", "*.tmp", "*.temp", "~$*", "*~",
    "*.dwl", "*.dwl2", "*.sv$", "*.ac$",          # AutoCAD locks/autosaves
    "*.3dmbak", "*.rhl", "*.rws",                  # Rhino backups/locks
    "*.[0-9][0-9][0-9][0-9].rvt", "*.[0-9][0-9][0-9][0-9].rfa", "*.slog",  # Revit backups/logs
    "*.idlk", "*.lck",                             # InDesign / generic locks
    ".DS_Store", "Thumbs.db", "desktop.ini",
]


# Message when a version's file contents were removed by thinning (storage_thin).
CONTENT_THINNED = ("The contents of that old version were thinned out to save space (its record "
                   "is still in the history). Pick a newer version or an approval instead.")


class ProjectError(BridgeError):
    """A plain-language problem with a project operation, safe to show to the user."""


_META = "project.json"
_STASH = "stash.json"
_OPLOG = "oplog.jsonl"
_CACHE = "cache.json"
_TAG_ORDER = "tag_order.json"  # creation order of approvals made in the same second
_LOCK = "lock"
_LOCK_STALE = 600.0      # seconds after which a leftover lock file is considered abandoned
_LOCK_WAIT = 5.0         # seconds to wait for another operation to finish
_CHUNK = 1024 * 1024
_RACY_NS = 2_000_000_000  # files modified in the last 2 s are not cached (same-size rewrites)
_FILE_MODE = 0o100644
_DIR_MODE = 0o040000
_TMP_SUFFIX = ".archtmp.tmp"  # matches "*.tmp", so a leftover temp file is never tracked
_NO_VERSIONS = "This project has no saved versions yet."
_SYNC_NAMES = ("dropbox", "google drive", "googledrive", "my drive", "icloud drive",
               "mobile documents", "com~apple~clouddocs")


# ------------------------------------------------------------------ small helpers

def _b(s: str) -> bytes:
    return s.encode("utf-8", "surrogateescape")


def _s(b: bytes) -> str:
    return b.decode("utf-8", "surrogateescape")


def _short(cid: bytes | str | None) -> str | None:
    if cid is None:
        return None
    return (cid.decode() if isinstance(cid, bytes) else cid)[:8]


def _now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _iso(ts: int, tz: int) -> str:
    return _dt.datetime.fromtimestamp(ts, _dt.timezone(_dt.timedelta(seconds=tz))).isoformat(
        timespec="seconds")


def _tz_offset(ts: int) -> int:
    off = _dt.datetime.fromtimestamp(ts).astimezone().utcoffset()
    return int(off.total_seconds()) if off else 0


def _user() -> str:
    try:
        name = getpass.getuser()
    except Exception:  # no user name available (rare on Windows services)
        name = ""
    return name.strip() or "architect"


def _full_name() -> str:
    """The person's full name as the computer knows it ("Noam Ashkenazi", "נועם אשכנזי"), shown
    as the author of new versions; the login name when there is none.
    macOS: `id -F` (the account's full name). Windows: GetUserNameExW(NameDisplay), which is
    empty on computers outside a domain, then the account's full name from NetUserGetInfo.
    Linux/others: the GECOS field of the password entry."""
    name = ""
    try:
        if sys.platform == "darwin":
            import subprocess
            r = subprocess.run(["id", "-F"], capture_output=True, text=True, timeout=3)
            name = r.stdout.strip() if r.returncode == 0 else ""
        elif sys.platform == "win32":
            name = _windows_full_name()
        else:
            import pwd
            name = pwd.getpwuid(os.getuid()).pw_gecos.split(",")[0].strip()
    except Exception:  # noqa: BLE001 - any problem: fall back to the login name
        name = ""
    name = re.sub(r"[<>\n\r]", "", name).strip()
    return name or _user()


def _windows_full_name() -> str:  # pragma: no cover - Windows only, checked by hand
    import ctypes
    size = ctypes.c_ulong(0)
    secur32 = ctypes.windll.secur32
    secur32.GetUserNameExW(3, None, ctypes.byref(size))  # 3 = NameDisplay
    if size.value:
        buf = ctypes.create_unicode_buffer(size.value)
        if secur32.GetUserNameExW(3, buf, ctypes.byref(size)) and buf.value.strip():
            return buf.value.strip()
    netapi = ctypes.windll.netapi32
    ptr = ctypes.c_void_p()
    if netapi.NetUserGetInfo(None, _user(), 2, ctypes.byref(ptr)) == 0 and ptr.value:
        try:
            # USER_INFO_2: usri2_full_name is the 12th pointer-sized field
            fields = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_wchar_p * 12)).contents
            return (fields[11] or "").strip()
        finally:
            netapi.NetApiBufferFree(ptr)
    return ""


def _ident(author: str) -> bytes:
    name = (author or "").strip() or _full_name()
    name = re.sub(r"[<>\n\r]", "", name) or "architect"
    slug = re.sub(r"[^a-z0-9._-]", "", _user().lower()) or "architect"
    return f"{name} <{slug}@archapps.local>".encode("utf-8")


def _person(ident: bytes) -> str:
    return _s(ident).split(" <")[0].strip()


def _list(files, limit: int = 10) -> str:
    files = list(files)
    text = ", ".join(files[:limit])
    if len(files) > limit:
        text += f" and {len(files) - limit} more"
    return text


def _changes(old: dict, new: dict) -> dict:
    return {
        "added": sorted(p for p in new if p not in old),
        "changed": sorted(p for p in new if p in old and old[p] != new[p]),
        "deleted": sorted(p for p in old if p not in new),
    }


def _changed_paths(ch: dict) -> list[str]:
    return sorted(ch["added"] + ch["changed"] + ch["deleted"])


def _expand(rel: str, keys) -> list[str]:
    """`rel` itself if it is one of keys, else every key inside folder `rel`."""
    if rel in keys:
        return [rel]
    prefix = rel + "/" if rel else ""
    return sorted(k for k in keys if k.startswith(prefix))


def _atomic_write(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, data) -> None:
    _atomic_write(path, json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8"))


def _sync_warning(root: Path) -> str | None:
    for part in root.parts:
        low = part.lower()
        if low.startswith("onedrive") or low in _SYNC_NAMES:
            return (f"This project is inside a cloud-synced folder ({part}). Syncing can damage "
                    "the version history if the project is changed on two computers at once; "
                    "a local folder is safer.")
    return None


# ------------------------------------------------------------------ names of options/approvals

def _enc_name(name: str) -> str:
    return "".join(ch if (ch.isalnum() or ch in "-_") else
                   "".join("%%%02X" % x for x in ch.encode("utf-8")) for ch in name)


def _dec_name(raw: bytes) -> str:
    return unicodedata.normalize("NFC", unquote(_s(raw)))


def _key(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


def _clean_name(name: str, what: str) -> str:
    name = unicodedata.normalize("NFC", (name or "").strip())
    bad = (not name or len(name) > 100 or name.upper() == "HEAD"
           or ".." in name or ":" in name or name.startswith(("/", "\\"))
           or any(ord(c) < 32 or ord(c) == 127 or c in "~^" for c in name)
           or not check_ref_format(b"refs/heads/" + _enc_name(name).encode()))
    if bad:
        raise ProjectError(f"'{name}' can't be used as {what} name. Use a short name with "
                           "letters, numbers and spaces (no ~ ^ : or two dots).")
    return name


# ------------------------------------------------------------------ ignore rules

def _compile(pattern: str) -> tuple[bool, bool, str]:
    p = pattern.strip().replace("\\", "/")
    dir_only = p.endswith("/")
    p = p.rstrip("/")
    anchored = "/" in p
    return dir_only, anchored, p.lstrip("/").lower()


def _load_patterns(root: Path) -> list:
    pats = list(DEFAULT_IGNORES)
    try:
        text = (root / IGNORE_FILE).read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith(("#", "!")) and line.strip("/"):
            pats.append(line)
    return [_compile(p) for p in pats]


def _ignored(rel: str, is_dir: bool, pats) -> bool:
    parts = rel.lower().split("/")
    last = len(parts) - 1
    for dir_only, anchored, pat in pats:
        for i in range(len(parts)):
            if i == last and dir_only and not is_dir:
                continue
            name = "/".join(parts[:i + 1]) if anchored else parts[i]
            if fnmatch.fnmatchcase(name, pat):
                return True
    return False


# ------------------------------------------------------------------ the lock

@contextlib.contextmanager
def _locked(gitdir: Path):
    lock = gitdir / _LOCK
    deadline = time.monotonic() + _LOCK_WAIT
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            try:
                age = time.time() - lock.stat().st_mtime
            except OSError:
                continue
            if age > _LOCK_STALE:
                with contextlib.suppress(OSError):
                    lock.unlink()
                continue
            if time.monotonic() >= deadline:
                raise ProjectError("Another change to this project is still in progress. "
                                   "Please try again in a moment.") from None
            time.sleep(0.2)
    try:
        os.write(fd, f"{os.getpid()} {_now_iso()}".encode())
    finally:
        os.close(fd)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            lock.unlink()


# ------------------------------------------------------------------ the project object

def _existing(path: str) -> Path:
    p = Path(os.path.abspath(os.path.expanduser(str(path))))
    while not p.exists() and p.parent != p:
        p = p.parent
    return p.resolve()


class _Proj:
    """An open project: the repo plus everything derived from the folder on disk."""

    def __init__(self, root: Path):
        self.root = root
        self.gd = root / REPO_DIR
        self.objdir = self.gd / "objects"
        self.repo = Repo(str(self.gd))
        self.meta = _read_json(self.gd / _META, {})
        self.pats = _load_patterns(root)
        self.sizes: dict[str, int] = {}
        self._trees: dict[bytes, dict] = {}

    # ---- names
    @property
    def name(self) -> str:
        return self.meta.get("name") or self.root.name

    def branch_ref(self) -> bytes:
        target = self.repo.refs.read_ref(b"HEAD") or b""
        if target.startswith(b"ref: "):
            return target[5:].strip()
        return b"refs/heads/" + MAIN_BRANCH.encode()  # pragma: no cover - HEAD always symbolic

    def branch(self) -> str:
        return _dec_name(self.branch_ref()[len(b"refs/heads/"):])

    def head(self) -> bytes | None:
        return self.repo.refs.as_dict().get(self.branch_ref())

    def refs_in(self, prefix: bytes) -> dict[bytes, bytes]:
        """{full ref name: id} under prefix."""
        return {prefix + k: v for k, v in self.repo.refs.as_dict(prefix).items()}

    def branches_map(self) -> dict[str, tuple[bytes, bytes]]:
        return {_dec_name(r[len(b"refs/heads/"):]): (r, v)
                for r, v in self.refs_in(b"refs/heads/").items()}

    def tags_map(self) -> dict[str, tuple[bytes, bytes]]:
        return {_dec_name(r[len(b"refs/tags/"):]): (r, v)
                for r, v in self.refs_in(b"refs/tags/").items()}

    @staticmethod
    def find(mapping: dict, name: str):
        k = _key(name.strip())
        for n, v in mapping.items():
            if _key(n) == k:
                return n, v
        return None

    # ---- objects
    def obj(self, sha: bytes):
        return self.repo.object_store[sha]

    def peel(self, sha: bytes) -> bytes:
        o = self.obj(sha)
        while isinstance(o, Tag):
            sha = o.object[1]
            o = self.obj(sha)
        return sha

    def commit_files(self, cid: bytes | None) -> dict[str, str]:
        if cid is None:
            return {}
        return self.tree_files(self.obj(cid).tree)

    def tree_files(self, tree: bytes) -> dict[str, str]:
        if tree not in self._trees:
            self._trees[tree] = {
                _s(e.path): e.sha.decode()
                for e in self.repo.object_store.iter_tree_contents(tree)
                if e.mode & 0o170000 == 0o100000}
        return dict(self._trees[tree])

    def tracked(self, files: dict[str, str]) -> dict[str, str]:
        """Drop paths the current ignore rules say must never be touched."""
        return {p: s for p, s in files.items() if not _ignored(p, False, self.pats)}

    def build_tree(self, files: dict[str, str]) -> bytes:
        nested: dict = {}
        for rel, sha in files.items():
            parts = rel.split("/")
            d = nested
            for part in parts[:-1]:
                d = d.setdefault(part, {})
            d[parts[-1]] = sha
        store = self.repo.object_store

        def make(d: dict) -> bytes:
            t = Tree()
            for name, v in d.items():
                if isinstance(v, dict):
                    t.add(_b(name), _DIR_MODE, make(v))
                else:
                    t.add(_b(name), _FILE_MODE, v.encode())
            store.add_object(t)
            return t.id

        return make(nested)

    def make_commit(self, tree: bytes, parents: list[bytes], message: str,
                    author: str = "") -> Commit:
        c = Commit()
        c.tree = tree
        c.parents = parents
        c.author = c.committer = _ident(author)
        now = int(time.time())
        c.author_time = c.commit_time = now
        c.author_timezone = c.commit_timezone = _tz_offset(now)
        c.message = message.encode("utf-8")
        self.repo.object_store.add_object(c)
        return c

    def describe(self, c: Commit) -> dict:
        return {"id": c.id.decode(), "short": _short(c.id), "message": _s(c.message),
                "date": _iso(c.commit_time, c.commit_timezone), "author": _person(c.author)}

    # ---- resolving versions
    def resolve(self, ref: str) -> bytes:
        ref = (ref or "").strip()
        if self.head() is None and not self.refs_in(b"refs/heads/"):
            raise ProjectError(_NO_VERSIONS)
        m = re.fullmatch(r"(.+?)~(\d*)", ref)
        base, steps = (m.group(1), int(m.group(2) or 1)) if m else (ref, 0)
        cid = self._resolve_base(base, ref)
        for _ in range(steps):
            parents = self.obj(cid).parents
            if not parents:
                raise ProjectError(f"'{ref}' goes back further than the first version.")
            cid = parents[0]
        return cid

    def _resolve_base(self, base: str, ref: str) -> bytes:
        if base.upper() == "HEAD":
            head = self.head()
            if head is None:
                raise ProjectError(_NO_VERSIONS)
            return head
        hit = self.find(self.branches_map(), base)
        if hit:
            return hit[1][1]
        hit = self.find(self.tags_map(), base)
        if hit:
            return self.peel(hit[1][1])
        if re.fullmatch(r"[0-9a-fA-F]{4,40}", base):
            found = [s for s in self.repo.object_store.iter_prefix(base.lower().encode())
                     if self.obj(s).type_name == b"commit"]
            if len(found) == 1:
                return found[0]
            if len(found) > 1:
                raise ProjectError(f"'{ref}' matches more than one version; "
                                   "use a few more characters of its number.")
        raise ProjectError(f"I can't find a version called '{ref}'.")

    # ---- paths
    def rel(self, f: str) -> str:
        s = str(f).strip().replace("\\", "/")
        if os.path.isabs(s) or re.match(r"^[A-Za-z]:/", s):
            try:
                s = Path(s).resolve().relative_to(self.root).as_posix()
            except ValueError:
                raise ProjectError(f"'{f}' is not inside this project.") from None
        parts = [x for x in s.split("/") if x not in ("", ".")]
        if ".." in parts:
            raise ProjectError(f"'{f}' is not inside this project.")
        return "/".join(parts)

    def abs(self, rel: str) -> Path:
        parts = rel.split("/")
        if not rel or any(p in ("", ".", "..") for p in parts) or ":" in parts[0]:
            raise ProjectError(f"'{rel}' is not a valid file name in this project.")
        p = self.root.joinpath(*parts)
        try:
            p.parent.resolve().relative_to(self.root)
        except ValueError:
            raise ProjectError(f"'{rel}' is not inside this project.") from None
        return p

    # ---- the folder on disk
    def scan(self) -> dict[str, Path]:
        out: dict[str, Path] = {}

        def walk(d: Path, prefix: str) -> None:
            try:
                entries = list(os.scandir(d))
            except OSError:
                return
            for e in entries:
                rel = prefix + e.name
                if e.is_symlink() or getattr(e, "is_junction", lambda: False)():
                    continue
                if e.is_dir(follow_symlinks=False):
                    if (e.name.lower() == REPO_DIR or _ignored(rel, True, self.pats)
                            or os.path.isdir(os.path.join(e.path, REPO_DIR))):
                        continue
                    walk(Path(e.path), rel + "/")
                elif e.is_file(follow_symlinks=False) and not _ignored(rel, False, self.pats):
                    out[rel] = Path(e.path)

        walk(self.root, "")
        return dict(sorted(out.items()))

    def disk(self) -> dict[str, str]:
        """{tracked file: blob id} of the folder on disk now (content hashes, cached)."""
        cache = _read_json(self.gd / _CACHE, {})
        if not isinstance(cache, dict):
            cache = {}
        fresh: dict[str, list] = {}
        out: dict[str, str] = {}
        self.sizes = {}
        for rel, p in self.scan().items():
            try:
                st = p.stat()
                c = cache.get(rel)
                if (isinstance(c, list) and len(c) == 3 and c[0] == st.st_size
                        and c[1] == st.st_mtime_ns):
                    sha = c[2]
                else:
                    sha = self.hash_file(rel, p)
            except FileNotFoundError:
                continue
            out[rel] = sha
            self.sizes[rel] = st.st_size
            if st.st_mtime_ns < time.time_ns() - _RACY_NS:
                fresh[rel] = [st.st_size, st.st_mtime_ns, sha]
        if fresh != cache:
            with contextlib.suppress(OSError):
                _write_json(self.gd / _CACHE, fresh)
        return out

    def _open_read(self, rel: str, p: Path):
        try:
            return open(p, "rb")
        except FileNotFoundError:
            raise
        except OSError:
            raise ProjectError(f"I couldn't read '{rel}'. If it is open in another program, "
                               "close it and try again.") from None

    def _changing(self, rel: str) -> ProjectError:
        return ProjectError(f"'{rel}' is being changed by another program right now. "
                            "Let it finish saving, then try again.")

    def hash_file(self, rel: str, p: Path) -> str:
        with self._open_read(rel, p) as f:
            size = os.fstat(f.fileno()).st_size
            h = hashlib.sha1(b"blob %d\0" % size)
            n = 0
            while chunk := f.read(_CHUNK):
                n += len(chunk)
                h.update(chunk)
        if n != size:
            raise self._changing(rel)
        return h.hexdigest()

    def _loose(self, sha: str) -> Path:
        return self.objdir / sha[:2] / sha[2:]

    def has(self, sha: str) -> bool:
        return self._loose(sha).exists() or sha.encode() in self.repo.object_store

    def store(self, rel: str, sha: str) -> None:
        """Make sure the content of file `rel` (expected blob id `sha`) is in the repo."""
        if self.has(sha):
            return
        p = self.abs(rel)
        fd, tmp = tempfile.mkstemp(dir=self.objdir, prefix="tmp_obj_")
        try:
            with os.fdopen(fd, "wb") as out, self._open_read(rel, p) as f:
                size = os.fstat(f.fileno()).st_size
                header = b"blob %d\0" % size
                h = hashlib.sha1(header)
                z = zlib.compressobj(1)
                out.write(z.compress(header))
                n = 0
                while chunk := f.read(_CHUNK):
                    n += len(chunk)
                    h.update(chunk)
                    out.write(z.compress(chunk))
                out.write(z.flush())
                out.flush()
                os.fsync(out.fileno())
            if n != size or h.hexdigest() != sha:
                raise self._changing(rel)
            dest = self._loose(sha)
            dest.parent.mkdir(exist_ok=True)
            os.replace(tmp, dest)
        except FileNotFoundError:
            raise self._changing(rel) from None
        finally:
            with contextlib.suppress(OSError):
                os.unlink(tmp)

    def store_all(self, files: dict[str, str]) -> None:
        for rel, sha in files.items():
            self.store(rel, sha)

    def _blob_chunks(self, sha: str):
        loose = self._loose(sha)
        if not loose.exists():  # packed (storage_pack), or thinned away (storage_thin)
            from . import storage_pack  # (it imports this module)
            chunks = storage_pack.read_packed(self.objdir, sha, self.repo.object_format)
            if chunks is not None:  # lean: ~2x the file in memory (dulwich takes ~15x)
                yield from chunks
                return
            if sha.encode() not in self.repo.object_store:
                raise ProjectError(CONTENT_THINNED)
            yield from self.obj(sha.encode()).as_raw_chunks()
            return
        d = zlib.decompressobj()
        head = b""
        header_done = False
        with open(loose, "rb") as f:
            while True:
                chunk = f.read(_CHUNK)
                pieces = []
                if chunk:
                    pieces.append(d.decompress(chunk, _CHUNK))
                    while d.unconsumed_tail:
                        pieces.append(d.decompress(d.unconsumed_tail, _CHUNK))
                else:
                    pieces.append(d.flush())
                for data in pieces:
                    if not header_done:
                        head += data
                        if b"\0" not in head:
                            continue
                        data = head[head.index(b"\0") + 1:]
                        header_done = True
                    if data:
                        yield data
                if not chunk:
                    break

    def write_file(self, rel: str, sha: str) -> None:
        dest = self.abs(rel)
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".", suffix=_TMP_SUFFIX)
        except OSError:
            raise ProjectError(f"I couldn't write '{rel}': a file is in the way of its "
                               "folder.") from None
        try:
            with os.fdopen(fd, "wb") as out:
                for data in self._blob_chunks(sha):
                    out.write(data)
            os.replace(tmp, dest)
        except OSError:
            raise ProjectError(f"I couldn't write '{rel}'. If it is open in another program "
                               "(AutoCAD, Rhino, Revit...), close it and try again.") from None
        finally:
            with contextlib.suppress(OSError):
                os.unlink(tmp)

    def delete_file(self, rel: str) -> None:
        p = self.abs(rel)
        try:
            p.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            raise ProjectError(f"I couldn't remove '{rel}'. If it is open in another program, "
                               "close it and try again.") from None
        d = p.parent
        while d != self.root:
            try:
                d.rmdir()
            except OSError:
                break
            d = d.parent

    def apply(self, disk: dict[str, str], writes: dict[str, str],
              deletes: list[str]) -> dict[str, str]:
        """Change the folder: delete `deletes`, write `writes` ({file: blob id}). Returns the
        new disk map. On failure, files already changed are put back (all their old contents
        are in the repo: every operation snapshots the folder first)."""
        # Check every needed content first (some may have been thinned): refuse before touching
        # any file, so a refused operation changes nothing at all.
        if any(disk.get(rel) != sha and not self.has(sha) for rel, sha in writes.items()):
            raise ProjectError(CONTENT_THINNED)
        done: list[tuple[str, str | None]] = []
        try:
            for rel in deletes:
                if rel in disk:
                    self.delete_file(rel)
                    done.append((rel, disk[rel]))
            for rel, sha in writes.items():
                if disk.get(rel) != sha:
                    self.write_file(rel, sha)
                    done.append((rel, disk.get(rel)))
        except ProjectError:
            for rel, old in reversed(done):
                with contextlib.suppress(ProjectError):
                    if old is None:
                        self.delete_file(rel)
                    else:
                        self.write_file(rel, old)
            raise
        new = dict(disk)
        for rel in deletes:
            new.pop(rel, None)
        new.update(writes)
        return dict(sorted(new.items()))

    # ---- put-aside list
    def stashes(self) -> list[dict]:
        data = _read_json(self.gd / _STASH, [])
        return data if isinstance(data, list) else []

    def save_stashes(self, data: list[dict]) -> None:
        _write_json(self.gd / _STASH, data)

    def stash(self, disk: dict[str, str], paths: list[str],
              message: str = "") -> tuple[dict, dict[str, str]]:
        """Put the uncommitted state of `paths` aside and reset them to the last version."""
        head = self.head()
        if head is None:
            raise ProjectError("Save a first version of the project before putting changes "
                               "aside.")
        head_files = self.commit_files(head)
        files = dict(head_files)
        for p in paths:
            if p in disk:
                self.store(p, disk[p])
                files[p] = disk[p]
            else:
                files.pop(p, None)
        when = _now_iso()[:16].replace("T", " ")
        message = (message or "").strip() or f"Changes put aside {when}"
        c = self.make_commit(self.build_tree(files), [head], message)
        self.repo.refs[b"refs/archgit/stash/" + c.id] = c.id
        entry = {"id": c.id.decode(), "message": message,
                 "date": _iso(c.commit_time, c.commit_timezone),
                 "branch": self.branch(), "files": sorted(paths)}
        self.save_stashes([entry] + self.stashes())
        writes = {p: head_files[p] for p in paths if p in head_files}
        deletes = [p for p in paths if p not in head_files]
        new = self.apply(disk, writes, deletes)
        return {"index": 0, "message": message, "files": sorted(paths)}, new

    # ---- operation log
    def ops(self) -> list[dict]:
        out = []
        try:
            lines = (self.gd / _OPLOG).read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        for line in lines:
            with contextlib.suppress(ValueError):
                out.append(json.loads(line))
        return out

    def save_ops(self, ops: list[dict]) -> None:
        _atomic_write(self.gd / _OPLOG, "".join(
            json.dumps(o, ensure_ascii=False) + "\n" for o in ops).encode("utf-8"))

    def snapshot(self, disk: dict[str, str]) -> dict:
        """State just before an operation: refs, put-aside list and the whole folder."""
        self.store_all(disk)
        c = self.make_commit(self.build_tree(disk), [], "Snapshot before an operation")
        refs = {**self.refs_in(b"refs/heads/"), **self.refs_in(b"refs/tags/")}
        return {"snapshot": c.id.decode(), "head": _s(self.branch_ref()),
                "refs": {_s(k): v.decode() for k, v in refs.items()},
                "stash": self.stashes()}

    def record(self, op: str, summary: str, before: dict, disk_after: dict[str, str]) -> None:
        ops = self.ops()
        n = max((o.get("n", 0) for o in ops), default=0) + 1
        self.repo.refs[f"refs/archgit/ops/{n}".encode()] = before["snapshot"].encode()
        ops.append({"n": n, "op": op, "summary": summary, "date": _now_iso(), "undone": False,
                    **before, "tree_after": self.build_tree(disk_after).decode()})
        self.save_ops(ops)


@contextlib.contextmanager
def _open(path: str, write: bool = False):
    root = find_project(path)
    if root is None:
        raise ProjectError("This folder is not a tracked project yet. Start tracking it first.")
    gd = Path(root) / REPO_DIR
    with _locked(gd) if write else contextlib.nullcontext():
        p = _Proj(Path(root))
        try:
            yield p
        finally:
            p.repo.close()


def _risky(disk: dict, head_files: dict, paths) -> list[str]:
    """Of `paths`, those with uncommitted changes (would lose work if overwritten/deleted)."""
    return sorted(p for p in paths if disk.get(p) != head_files.get(p))


def _refuse(files: list[str]) -> ProjectError:
    return ProjectError(f"These files have changes that aren't saved in a version yet, and they would be lost: {_list(files)}. "
                        "Save a version first, or put the changes aside.")


# ------------------------------------------------------------------ Step 1: projects

def find_project(path: str) -> str | None:
    """The project root (absolute path) that contains `path`, or None if it isn't in a project."""
    p = _existing(path)
    if not p.is_dir():
        p = p.parent
    for d in (p, *p.parents):
        if (d / REPO_DIR / "HEAD").is_file():
            return str(d)
    return None


def init(folder: str, name: str) -> dict:
    """Start tracking `folder` as a project called `name`. Makes no commit (the AI asks first).
    -> {"project": name, "root": abs path, "branch": "main", "files": [tracked files now]}
    Errors: folder missing; already a project (message names the existing project);
    folder is inside another project."""
    root = Path(os.path.abspath(os.path.expanduser(str(folder))))
    if not root.exists():
        raise ProjectError(f"The folder '{folder}' doesn't exist.")
    if not root.is_dir():
        raise ProjectError(f"'{folder}' is a file, not a folder.")
    root = root.resolve()
    gd = root / REPO_DIR
    if gd.exists():
        existing = _read_json(gd / _META, {}).get("name") or root.name
        raise ProjectError(f"This folder is already the project '{existing}'.")
    if root.parent != root:
        outer = find_project(str(root.parent))
        if outer:
            outer_name = _read_json(Path(outer) / REPO_DIR / _META, {}).get("name") or \
                Path(outer).name
            raise ProjectError(f"This folder is inside the project '{outer_name}' ({outer}). "
                               "Use that project, or pick a folder outside it.")
    name = (name or "").strip() or root.name
    Repo.init_bare(str(gd), mkdir=True, default_branch=MAIN_BRANCH.encode()).close()
    if sys.platform == "win32":  # pragma: no cover - hide the folder in Explorer
        with contextlib.suppress(Exception):
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(str(gd), 0x02)
    _write_json(gd / _META, {"name": name, "created": _now_iso(), "format": 1})
    _write_json(gd / _STASH, [])
    (gd / _OPLOG).touch()
    with _open(str(root)) as p:
        files = sorted(p.scan())
    out = {"project": name, "root": str(root), "branch": MAIN_BRANCH, "files": files}
    warning = _sync_warning(root)
    if warning:
        out["warning"] = warning
    return out


# ------------------------------------------------------------------ Step 2: status + commit

def status(path: str) -> dict:
    """What changed since the last commit on the current branch.
    -> {"project", "root", "branch", "head": short id or None (no commits yet),
        "added", "changed", "deleted", "clean": bool, "large": [tracked files > LARGE_FILE_BYTES],
        "put_aside": number of stashes}"""
    with _open(path) as p:
        head = p.head()
        disk = p.disk()
        ch = _changes(p.tracked(p.commit_files(head)), disk)
        out = {"project": p.name, "root": str(p.root), "branch": p.branch(),
               "head": _short(head), **ch, "clean": not _changed_paths(ch),
               "large": sorted(r for r, n in p.sizes.items() if n > LARGE_FILE_BYTES),
               "put_aside": len(p.stashes())}
        warning = _sync_warning(p.root)
        if warning:
            out["warning"] = warning
        return out


def commit(path: str, message: str, files: list[str] | None = None, author: str = "") -> dict:
    """Commit all changes (or only `files`, which may include deleted ones) on the current branch.
    author defaults to the computer's user name.
    -> {"id", "short", "message", "branch", "date" (ISO 8601 with offset), "author", **changes}
    Errors: empty message; nothing to commit; a listed file is unknown/unchanged."""
    message = (message or "").strip()
    if not message:
        raise ProjectError("Please describe this version in a short message.")
    with _open(path, write=True) as p:
        head = p.head()
        head_files = p.commit_files(head)
        disk = p.disk()
        ch = _changes(p.tracked(head_files), disk)
        changed = set(_changed_paths(ch))
        if files is None:
            chosen = changed
        else:
            chosen = set()
            for f in files:
                rel = p.rel(f)
                if rel and _ignored(rel, False, p.pats):
                    raise ProjectError(f"'{f}' is ignored, so it can't be saved in a version.")
                hit = _expand(rel, changed) if rel else []
                if not hit:
                    if rel and (_expand(rel, disk) or _expand(rel, head_files)):
                        raise ProjectError(f"'{f}' has no changes to save.")
                    raise ProjectError(f"I can't find '{f}' in this project.")
                chosen.update(hit)
        if not chosen:
            raise ProjectError("Nothing has changed since the last version, so there is "
                               "nothing to save.")
        new_files = dict(head_files)
        for rel in chosen:
            if rel in disk:
                new_files[rel] = disk[rel]
            else:
                new_files.pop(rel, None)
        before = p.snapshot(disk)  # stores every file on disk, incl. the chosen ones
        c = p.make_commit(p.build_tree(new_files), [head] if head else [], message, author)
        p.repo.refs[p.branch_ref()] = c.id
        result = {**p.describe(c), "branch": p.branch(), **_changes(head_files, new_files)}
        p.record("commit", f'Saved version {_short(c.id)}: "{message}"', before, disk)
        return {k: result[k] for k in ("id", "short", "message", "branch", "date", "author",
                                       "added", "changed", "deleted")}


# ------------------------------------------------------------------ Step 3: history + diff

def log(path: str, limit: int = 20, file: str = "", ref: str = "") -> list[dict]:
    """Commits, newest first, from `ref` (default: current branch). With `file`, only commits
    that touched it. -> [{"id", "short", "message", "date", "author", "branch_heads": [names],
    "tags": [names], **changes}]  (changes = vs. first parent; first commit: all added)"""
    with _open(path) as p:
        if ref.strip():
            start = p.resolve(ref)
        else:
            start = p.head()
            if start is None:
                return []
        rel = p.rel(file) if file and file.strip() else ""
        heads: dict[bytes, list[str]] = {}
        for n, (_, sha) in p.branches_map().items():
            heads.setdefault(sha, []).append(n)
        tagged: dict[bytes, list[str]] = {}
        for n, (_, sha) in p.tags_map().items():
            tagged.setdefault(p.peel(sha), []).append(n)
        out = []
        for entry in p.repo.get_walker(include=[start]):
            if len(out) >= max(0, int(limit)):
                break
            c = entry.commit
            parent_tree = p.obj(c.parents[0]).tree if c.parents else None
            ch = {"added": [], "changed": [], "deleted": []}
            for tc in tree_changes(p.repo.object_store, parent_tree, c.tree):
                if tc.type == "add":
                    ch["added"].append(_s(tc.new.path))
                elif tc.type == "delete":
                    ch["deleted"].append(_s(tc.old.path))
                else:
                    ch["changed"].append(_s(tc.new.path))
            ch = {k: sorted(v) for k, v in ch.items()}
            if rel and not _expand(rel, _changed_paths(ch)):
                continue
            out.append({**p.describe(c), "branch_heads": sorted(heads.get(c.id, [])),
                        "tags": sorted(tagged.get(c.id, [])), **ch})
        return out


def diff(path: str, old: str, new: str = "") -> dict:
    """File-level differences between two versions. new="" means the files on disk now.
    -> {"old": short id, "new": short id or "disk", **changes}"""
    with _open(path) as p:
        old_id = p.resolve(old)
        old_files = p.commit_files(old_id)
        if (new or "").strip():
            new_id = p.resolve(new)
            new_files, label = p.commit_files(new_id), _short(new_id)
        else:
            old_files = p.tracked(old_files)
            new_files, label = p.disk(), "disk"
        return {"old": _short(old_id), "new": label, **_changes(old_files, new_files)}


# ------------------------------------------------------------------ Step 4: going back

def restore(path: str, ref: str, files: list[str] | None = None, put_aside: bool = False) -> dict:
    """Bring files back as they were in `ref`: only `files`, or the whole project when None
    (files added since then are deleted). Does NOT move the branch: the result shows up as
    uncommitted changes, so the user can commit it ("go back to Tuesday" + commit).
    -> {"restored": [files], "deleted": [files], "from": short id, "put_aside": stash info or None}
    Errors: unknown ref/file; would overwrite uncommitted changes and put_aside is False
    (message lists those files)."""
    with _open(path, write=True) as p:
        cid = p.resolve(ref)
        target = p.tracked(p.commit_files(cid))
        head_files = p.tracked(p.commit_files(p.head()))
        disk = p.disk()
        if files is None:
            selected = sorted(target)
            deletes = sorted(r for r in disk if r not in target)
        else:
            chosen: set[str] = set()
            for f in files:
                rel = p.rel(f)
                if rel and _ignored(rel, False, p.pats):
                    raise ProjectError(f"'{f}' is ignored, so it can't be brought back.")
                hit = _expand(rel, target) if rel else []
                if not hit:
                    raise ProjectError(f"'{f}' isn't in version {_short(cid)}.")
                chosen.update(hit)
            selected, deletes = sorted(chosen), []

        def plan(d: dict) -> dict[str, str]:
            return {r: target[r] for r in selected if d.get(r) != target[r]}

        writes = plan(disk)
        risky = _risky(disk, head_files, [*writes, *deletes])
        if risky and not put_aside:
            raise _refuse(risky)
        result = {"restored": sorted(writes), "deleted": deletes, "from": _short(cid),
                  "put_aside": None}
        if not writes and not deletes:
            return result
        before = p.snapshot(disk)
        if risky:
            result["put_aside"], disk = p.stash(disk, risky)
            writes = plan(disk)
            deletes = [r for r in deletes if r in disk]
            result.update(restored=sorted(writes), deleted=deletes)
        disk = p.apply(disk, writes, deletes)
        n = len(writes) + len(deletes)
        p.record("restore", f"Brought back {n} file(s) as they were in version {_short(cid)}",
                 before, disk)
        return result


def revert(path: str, ref: str, put_aside: bool = False) -> dict:
    """Undo one past commit by making a NEW commit that reverses it, keeping later work.
    File level: each file the commit touched goes back to its version before the commit, but only
    if nobody changed it after; files changed later are left alone and listed as "conflicts".
    If every file conflicts, nothing is committed. Message: 'Undo "<original message>"'.
    -> {"commit": commit() result or None, "conflicts": [files], "reverted": short id}
    Errors: unknown ref; the first commit of the project; uncommitted changes in affected files
    and put_aside is False."""
    with _open(path, write=True) as p:
        cid = p.resolve(ref)
        c = p.obj(cid)
        if not c.parents:
            raise ProjectError("That is the first version of the project, so it can't be undone "
                               "on its own. Bring back files from it instead.")
        before_files = p.commit_files(c.parents[0])
        after_files = p.commit_files(cid)
        head = p.head()
        head_files = p.commit_files(head)
        touched = sorted(r for r in set(before_files) | set(after_files)
                         if before_files.get(r) != after_files.get(r)
                         and not _ignored(r, False, p.pats))
        ok = [r for r in touched if head_files.get(r) == after_files.get(r)]
        conflicts = [r for r in touched if r not in ok]
        result = {"commit": None, "conflicts": conflicts, "reverted": _short(cid)}
        if not ok or head is None:
            return result
        disk = p.disk()
        risky = _risky(disk, head_files, ok)
        if risky and not put_aside:
            raise _refuse(risky)
        before = p.snapshot(disk)
        if risky:
            _, disk = p.stash(disk, risky)
        new_files = dict(head_files)
        for r in ok:
            if r in before_files:
                new_files[r] = before_files[r]
            else:
                new_files.pop(r, None)
        disk = p.apply(disk, {r: before_files[r] for r in ok if r in before_files},
                       [r for r in ok if r not in before_files])
        message = f'Undo "{_s(c.message)}"'
        nc = p.make_commit(p.build_tree(new_files), [head], message)
        p.repo.refs[p.branch_ref()] = nc.id
        result["commit"] = {**p.describe(nc), "branch": p.branch(),
                            **_changes(head_files, new_files)}
        p.record("revert", f"Undid version {_short(cid)} as new version {_short(nc.id)}",
                 before, disk)
        return result


# ------------------------------------------------------------------ Step 5: options + approvals

def branches(path: str) -> dict:
    """-> {"current": name, "branches": [{"name", "head": short id or None, "message", "date"}]}"""
    with _open(path) as p:
        current = p.branch()
        items = []
        bmap = p.branches_map()
        for name in sorted(bmap, key=_key):
            c = p.obj(bmap[name][1])
            d = p.describe(c)
            items.append({"name": name, "head": d["short"], "message": d["message"],
                          "date": d["date"]})
        if not p.find(bmap, current):
            items.insert(0, {"name": current, "head": None, "message": "", "date": None})
        return {"current": current, "branches": items}


def create_branch(path: str, name: str, from_ref: str = "", switch: bool = True) -> dict:
    """New design option starting at `from_ref` (default: current commit). With switch=True the
    files on disk stay as they are (same commit), so uncommitted work simply carries over.
    -> {"branch": name, "from": short id, "switched": bool}
    Errors: name exists / invalid; no commits yet."""
    name = _clean_name(name, "an option")
    with _open(path, write=True) as p:
        head = p.head()
        if head is None:
            raise ProjectError("Save a first version of the project before creating a design "
                               "option.")
        hit = p.find(p.branches_map(), name)
        if hit:
            raise ProjectError(f"There is already an option called '{hit[0]}'.")
        start = p.resolve(from_ref) if from_ref.strip() else head
        disk = p.disk()
        writes: dict[str, str] = {}
        deletes: list[str] = []
        if switch and start != head:
            head_files = p.tracked(p.commit_files(head))
            dirty = _changed_paths(_changes(head_files, disk))
            if dirty:
                raise ProjectError("You have changes that aren't saved in a version yet. Save a version or put them "
                                   "aside before starting an option from another version: "
                                   f"{_list(dirty)}.")
            target = p.tracked(p.commit_files(start))
            writes = {r: s for r, s in target.items() if disk.get(r) != s}
            deletes = sorted(r for r in disk if r not in target)
        before = p.snapshot(disk)
        ref = b"refs/heads/" + _enc_name(name).encode()
        p.repo.refs[ref] = start
        if switch:
            disk = p.apply(disk, writes, deletes)
            p.repo.refs.set_symbolic_ref(b"HEAD", ref)
        p.record("create_branch", f'Created option "{name}" from version {_short(start)}',
                 before, disk)
        return {"branch": name, "from": _short(start), "switched": bool(switch)}


def switch(path: str, name: str, put_aside: bool = False) -> dict:
    """Switch to another option: files on disk become that branch's latest commit (tracked files
    are written/deleted; ignored and untracked-but-ignored files are never touched).
    -> {"branch": name, "head": short id, "written": [files], "deleted": [files],
        "put_aside": stash info or None}
    Errors: unknown branch; uncommitted changes and put_aside is False."""
    with _open(path, write=True) as p:
        bmap = p.branches_map()
        hit = p.find(bmap, name or "")
        if not hit:
            raise ProjectError(f"There is no option called '{name}'. Options: "
                               f"{_list(sorted(bmap, key=_key))}.")
        bname, (ref, tip) = hit
        result = {"branch": bname, "head": _short(tip), "written": [], "deleted": [],
                  "put_aside": None}
        if ref == p.branch_ref():
            return result
        head_files = p.tracked(p.commit_files(p.head()))
        disk = p.disk()
        dirty = _changed_paths(_changes(head_files, disk))
        if dirty and not put_aside:
            raise _refuse(dirty)
        before = p.snapshot(disk)
        if dirty:
            result["put_aside"], disk = p.stash(disk, dirty)
        target = p.tracked(p.commit_files(tip))
        writes = {r: s for r, s in target.items() if disk.get(r) != s}
        deletes = sorted(r for r in disk if r not in target)
        disk = p.apply(disk, writes, deletes)
        p.repo.refs.set_symbolic_ref(b"HEAD", ref)
        result.update(written=sorted(writes), deleted=deletes)
        p.record("switch", f'Switched to option "{bname}"', before, disk)
        return result


def delete_branch(path: str, name: str) -> dict:
    """-> {"deleted": name, "head": short id}  Errors: current branch; unknown; main."""
    with _open(path, write=True) as p:
        hit = p.find(p.branches_map(), name or "")
        if not hit:
            raise ProjectError(f"There is no option called '{name}'.")
        bname, (ref, tip) = hit
        if _key(bname) == _key(MAIN_BRANCH):
            raise ProjectError("The main option can't be deleted.")
        if ref == p.branch_ref():
            raise ProjectError(f"You are working in option '{bname}' right now. Switch to "
                               "another option first.")
        disk = p.disk()
        before = p.snapshot(disk)
        del p.repo.refs[ref]
        p.record("delete_branch", f'Deleted option "{bname}" (was at version {_short(tip)})',
                 before, disk)
        return {"deleted": bname, "head": _short(tip)}


def tag(path: str, name: str, ref: str = "", message: str = "") -> dict:
    """Permanent name on a version (e.g. "client approved 3 Dec").
    -> {"tag": name, "id", "short", "message"}  Errors: exists; unknown ref."""
    name = _clean_name(name, "an approval")
    with _open(path, write=True) as p:
        hit = p.find(p.tags_map(), name)
        if hit:
            raise ProjectError(f"There is already an approval called '{hit[0]}'.")
        cid = p.resolve(ref or "HEAD")
        message = (message or "").strip() or name
        t = Tag()
        t.tagger = _ident("")
        t.name = name.encode("utf-8")
        t.object = (Commit, cid)
        t.tag_time = int(time.time())
        t.tag_timezone = _tz_offset(t.tag_time)
        t.message = message.encode("utf-8")
        p.repo.object_store.add_object(t)
        disk = p.disk()
        before = p.snapshot(disk)
        ref_name = "refs/tags/" + _enc_name(name)
        p.repo.refs[ref_name.encode()] = t.id
        order = _read_json(p.gd / _TAG_ORDER, {})
        order = order if isinstance(order, dict) else {}
        order[ref_name] = time.time_ns()
        _write_json(p.gd / _TAG_ORDER, order)
        p.record("tag", f'Marked version {_short(cid)} as "{name}"', before, disk)
        return {"tag": name, "id": cid.decode(), "short": _short(cid), "message": message}


def tags(path: str) -> list[dict]:
    """-> [{"name", "id", "short", "message", "date"}] newest first"""
    with _open(path) as p:
        out = []
        order = _read_json(p.gd / _TAG_ORDER, {})
        order = order if isinstance(order, dict) else {}
        for name, (ref, sha) in p.tags_map().items():
            o = p.obj(sha)
            cid = p.peel(sha)
            if isinstance(o, Tag):
                msg, ts, tz = _s(o.message).strip(), o.tag_time, o.tag_timezone
            else:  # a plain (lightweight) tag made by another git tool
                c = p.obj(cid)
                msg, ts, tz = "", c.commit_time, c.commit_timezone
            out.append(((ts, order.get(_s(ref), 0)), {"name": name, "id": cid.decode(), "short": _short(cid),
                             "message": msg, "date": _iso(ts, tz)}))
        out.sort(key=lambda x: (-x[0][0], -x[0][1], _key(x[1]["name"])))
        return [d for _, d in out]


# ------------------------------------------------------------------ Step 6: put aside + undo

def stash_save(path: str, message: str = "") -> dict:
    """Put all uncommitted changes aside; files on disk go back to the last commit.
    -> {"index": 0, "message", "files": [files put aside]}  Errors: nothing to put aside."""
    with _open(path, write=True) as p:
        head = p.head()
        disk = p.disk()
        dirty = _changed_paths(_changes(p.tracked(p.commit_files(head)), disk))
        if not dirty:
            raise ProjectError("There are no unsaved changes to put aside.")
        if head is None:
            raise ProjectError("Save a first version of the project before putting changes "
                               "aside.")
        before = p.snapshot(disk)
        info, disk = p.stash(disk, dirty, message)
        p.record("stash_save", f"Put aside changes to {len(dirty)} file(s): {info['message']}",
                 before, disk)
        return info


def stash_list(path: str) -> list[dict]:
    """-> [{"index", "message", "date", "branch", "files"}]  index 0 = newest"""
    with _open(path) as p:
        return [{"index": i, "message": s.get("message", ""), "date": s.get("date"),
                 "branch": s.get("branch"), "files": list(s.get("files", []))}
                for i, s in enumerate(p.stashes())]


def stash_pop(path: str, index: int = 0) -> dict:
    """Bring put-aside changes back and drop them from the list.
    -> {"restored": [files], "conflicts": [files]}  A file that changed on disk since it was put
    aside is a conflict: left as is, the stash is kept, nothing else is applied.
    Errors: no such stash."""
    with _open(path, write=True) as p:
        stashes = p.stashes()
        if not isinstance(index, int) or not 0 <= index < len(stashes):
            if not stashes:
                raise ProjectError("Nothing has been put aside.")
            raise ProjectError(f"There is no put-aside entry number {index}. "
                               f"There are {len(stashes)} (0 is the newest).")
        entry = stashes[index]
        c = p.obj(entry["id"].encode())
        saved = p.commit_files(c.id)
        base = p.commit_files(c.parents[0]) if c.parents else {}
        files = [f for f in entry.get("files", []) if not _ignored(f, False, p.pats)]
        disk = p.disk()
        conflicts = sorted(f for f in files if disk.get(f) != base.get(f))
        if conflicts:
            return {"restored": [], "conflicts": conflicts}
        before = p.snapshot(disk)
        disk = p.apply(disk, {f: saved[f] for f in files if f in saved},
                       [f for f in files if f not in saved])
        p.save_stashes([s for i, s in enumerate(stashes) if i != index])
        p.record("stash_pop", f"Brought back {len(files)} put-aside file(s): "
                 f"{entry.get('message', '')}", before, disk)
        return {"restored": sorted(files), "conflicts": []}


def operations(path: str, limit: int = 20) -> list[dict]:
    """The operation log, newest first: [{"n", "op", "summary", "date", "undone": bool}]
    op is one of: commit, restore, revert, create_branch, switch, delete_branch, tag, thin,
    stash_save, stash_pop, undo."""
    with _open(path) as p:
        ops = list(reversed(p.ops()))[:max(0, int(limit))]
        return [{"n": o.get("n"), "op": o.get("op"), "summary": o.get("summary", ""),
                 "date": o.get("date"), "undone": bool(o.get("undone"))} for o in ops]


def undo_last_operation(path: str) -> dict:
    """Undo the newest not-yet-undone operation: refs AND files on disk go back to exactly how
    they were just before it (uncommitted work included). Undoing a commit leaves its changes
    as uncommitted changes. -> {"undone": {"n", "op", "summary"}, "files_changed": [files]}
    Errors: nothing to undo; files changed since that operation (lists them) - never lose work."""
    with _open(path, write=True) as p:
        ops = p.ops()
        todo = [o for o in ops if o.get("op") != "undo" and not o.get("undone")]
        if not todo:
            raise ProjectError("There is nothing to undo.")
        e = todo[-1]
        if e.get("op") == "thin" or e.get("expired"):
            raise ProjectError(f'"{e["summary"]}" is too old to undo (old undo steps are cleared '
                               "to save space, and thinning can't be undone). Go back to a version "
                               "from the history instead.")
        disk = p.disk()
        after = p.tracked(p.tree_files(e["tree_after"].encode()))
        moved = _changed_paths(_changes(after, disk))
        if moved:
            raise ProjectError(f'I can\'t undo "{e["summary"]}" because these files changed '
                               f"since then, and undoing would lose that work: {_list(moved)}.")
        target = p.tracked(p.commit_files(e["snapshot"].encode()))
        writes = {r: s for r, s in target.items() if disk.get(r) != s}
        deletes = sorted(r for r in disk if r not in target)
        p.apply(disk, writes, deletes)
        wanted = {k.encode(): v.encode() for k, v in e["refs"].items()}
        for r in {**p.refs_in(b"refs/heads/"), **p.refs_in(b"refs/tags/")}:
            if r not in wanted:
                del p.repo.refs[r]
        for r, v in wanted.items():
            p.repo.refs[r] = v
        p.repo.refs.set_symbolic_ref(b"HEAD", e["head"].encode())
        p.save_stashes(e["stash"])
        if isinstance(e.get("archived"), list):  # Phase 6a: archiving an option is undoable too
            _write_json(p.gd / ARCHIVED_FILE, e["archived"])
        e["undone"] = True
        ops.append({"n": max(o.get("n", 0) for o in ops) + 1, "op": "undo",
                    "summary": f"Undid: {e['summary']}", "date": _now_iso(), "undone": False,
                    "target": e["n"]})
        p.save_ops(ops)
        return {"undone": {"n": e["n"], "op": e["op"], "summary": e["summary"]},
                "files_changed": sorted([*writes, *deletes])}


# ------------------------------------------------------------------ Phase 4: reading versions

def files_at(path: str, ref: str = "") -> dict:
    """The files of one version, with their content ids (used by drawing_compare).
    ref="" means the files on disk now. Content ids are git blob ids: equal id = equal bytes.
    -> {"root": project root, "version": short id or "disk", "id": full commit id or None,
        "files": {file: content id}}"""
    with _open(path) as p:
        if (ref or "").strip():
            cid = p.resolve(ref)
            return {"root": str(p.root), "version": _short(cid), "id": cid.decode(),
                    "files": p.commit_files(cid)}
        return {"root": str(p.root), "version": "disk", "id": None, "files": p.disk()}


def read_file(path: str, ref: str, file: str, max_bytes: int | None = None) -> bytes:
    """The bytes of `file` (relative to the project root) as it is in version `ref`
    (ref="" = on disk now). Errors (ProjectError, plain): the file isn't in that version; it is
    larger than max_bytes (message starts with "too big:"); its contents were thinned out."""
    rel = (file or "").replace("\\", "/").strip("/")
    with _open(path) as p:
        if (ref or "").strip():
            cid = p.resolve(ref)
            sha = p.commit_files(cid).get(rel)
            if sha is None:
                raise ProjectError(f"'{rel}' isn't in version {_short(cid)}.")
            chunks, n = [], 0
            for data in p._blob_chunks(sha):
                n += len(data)
                if max_bytes is not None and n > max_bytes:
                    raise ProjectError(f"too big: '{rel}' is larger than {max_bytes // (1024 * 1024)} MB.")
                chunks.append(data)
            return b"".join(chunks)
        src = p.abs(rel)
        if not src.is_file() or rel not in p.scan():
            raise ProjectError(f"'{rel}' isn't in the project folder now.")
        if max_bytes is not None and src.stat().st_size > max_bytes:
            raise ProjectError(f"too big: '{rel}' is larger than {max_bytes // (1024 * 1024)} MB.")
        with p._open_read(rel, src) as f:
            return f.read()


# ------------------------------------------------------------------ Phase 6a: archived options

ARCHIVED_FILE = "archived.json"


def _archived(p) -> list[str]:
    """The stored archived names (as stored), whatever options exist."""
    data = _read_json(p.gd / ARCHIVED_FILE, [])
    return [n for n in data if isinstance(n, str)] if isinstance(data, list) else []


def archived_options(path: str) -> list[str]:
    """Names of archived options (hidden in the timeline, kept in the history), sorted.
    Only options that exist are listed, under their current spelling (names compared without
    regard to case); sorted like the options list (ignoring case)."""
    with _open(path) as p:
        keys = {_key(n) for n in _archived(p)}
        return sorted((n for n in p.branches_map() if _key(n) in keys), key=_key)


def archive_option(path: str, name: str, archive: bool = True) -> dict:
    """Archive (or bring back with archive=False) option `name`. Only an option whose every version
    is already in another option can be archived ("Option '<name>' has work that isn't in any other
    option yet. Merge it first."); the current option and main can't. Recorded in the operation log
    (undo_last_operation brings it back). -> {"option", "archived": bool, "contained_in": name}
    Details decided while implementing: "contained in" = the option's last version is in the
    history of another option (main first, then the others by name); an option with no work of
    its own (same last version as main) can be archived too. Archiving an archived option, or
    bringing back one that isn't archived, changes nothing and records nothing. contained_in is
    None when bringing back an option no other option contains. The op log entry ("archive" /
    "unarchive") keeps the archived list from before in its snapshot, and undo_last_operation
    writes it back."""
    with _open(path, write=True) as p:
        bmap = p.branches_map()
        hit = p.find(bmap, name or "")
        if not hit:
            raise ProjectError(f"There is no option called '{(name or '').strip()}'.")
        bname, (ref, tip) = hit
        others = sorted((n for n in bmap if n != bname),
                        key=lambda n: (_key(n) != _key(MAIN_BRANCH), _key(n)))
        from dulwich.graph import find_merge_base
        inside = next((n for n in others
                       if bmap[n][1] == tip or tip in find_merge_base(p.repo, [bmap[n][1], tip])),
                      None)
        stored = _archived(p)
        is_archived = any(_key(n) == _key(bname) for n in stored)
        result = {"option": bname, "archived": bool(archive), "contained_in": inside}
        if bool(archive) == is_archived:
            return result
        if archive:
            if _key(bname) == _key(MAIN_BRANCH):
                raise ProjectError("The main option can't be archived.")
            if ref == p.branch_ref():
                raise ProjectError(f"You are working in option '{bname}' right now. Switch to "
                                   "another option first.")
            if inside is None:
                raise ProjectError(f"Option '{bname}' has work that isn't in any other option "
                                   "yet. Merge it first.")
            new = [*stored, bname]
        else:
            new = [n for n in stored if _key(n) != _key(bname)]
        disk = p.disk()
        before = p.snapshot(disk)
        before["archived"] = stored
        _write_json(p.gd / ARCHIVED_FILE, new)
        if archive:
            p.record("archive", f'Archived option "{bname}"', before, disk)
        else:
            p.record("unarchive", f'Brought back option "{bname}"', before, disk)
        return result
