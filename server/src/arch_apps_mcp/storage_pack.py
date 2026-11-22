"""Compact the project history: store versions as differences (storage mission, part A).

Today every version of a changed file is a whole zlib-compressed loose object in .archgit/objects.
Measured on real Rhino models, 20 versions packed as git deltas take about the space of ONE
compressed version (147 MB -> 7.7 MB); DWG gains less (0-50%). Compacting moves loose objects into
git pack files with deltas, so dulwich/git can still read everything (the engine already reads
packed blobs through dulwich).

Memory: dulwich's packer holds objects in RAM (about 4x the file size while deltifying). So:
  - only blobs up to memory_mb / 4 are packed with deltas; bigger blobs stay loose (reported);
  - pair each blob with the previous version of the SAME file (walk the history) as delta base,
    which is what makes drawings shrink; small objects (trees, commits, tags) are packed too;
  - work in batches so peak memory stays under memory_mb; write each pack to a temp file, verify
    it (every object readable, sha matches), only then delete the loose copies;
  - always close the repo (Windows keeps packs mmapped/locked).
Never loses data: if anything fails, the loose objects stay and the half-written pack is removed.
Takes the project's write lock (see project.py) while working.

CONTRACT. `path` = any file/folder inside the project. Sizes in bytes. JSON-safe results.

IMPLEMENTATION NOTES
  Delta bases are chosen explicitly (dulwich's own deltify only looks at a window of objects
  sorted by size): the history of every ref (options, approvals, put-aside changes, undo
  snapshots) is walked oldest -> newest and, for each file path, the sequence of its distinct
  contents is collected. Within a pack, the NEWEST content of a file is stored whole and each
  older one as a git delta against the next newer one (like git: the versions people open
  most are the fastest to read). A chain is cut (stored whole again) after _MAX_DEPTH deltas,
  when a delta would not save at least 10%, and where a chain must be split between two packs.
  Records are handed to dulwich's pack writer with their base already set, so it only
  compresses and writes them (as OFS deltas: the base is always written first). Blobs no
  version uses (left by an interrupted operation) are packed whole; loose objects that can't be
  read or don't match their id are left exactly as they are.
  Deltas are made by our own encoder (_delta, git delta format, checked by reading every object
  back): dulwich's Rust create_delta needed ~20-45x the file size in RAM and seconds per version
  on real Rhino files with a few scattered edits (650 MB for one 11 MB pair), its Python one is
  far slower. Ours keeps base + target + delta + a sparse index (~1.5x the base) in memory.
  Memory per step is therefore about 4.5x the biggest blob packed, which is why blobs above
  memory_mb / 4 stay loose. Loose objects are decompressed straight into a buffer of the right
  size. Writing and checking stream object by object (the index is written from the writer's
  offsets and CRCs; the check reads the pack start to end, applying each delta to the blob just
  before it), so a pack's size does not drive memory: a batch closes at 8 x memory_mb of
  contents, which bounds the work redone after a failure without cutting many delta chains.
  Measured: 6 versions of a 100 MB model peak at 508 MB RSS (memory_mb 512); 20 versions of an
  11 MB Rhino model: 147 MB -> 7.6 MB in 2.4 s, 107 MB RSS.
  A pack is written under temporary names (_TMP_PREFIX), checked (its checksum, every object
  read back with deltas applied and re-hashed, every index entry) and only then renamed into
  place (pack, then index); only after that are the loose copies removed. On any failure the
  temporary files are deleted and nothing else changes. Packs from earlier runs stay as they
  are: compacting again packs only what is new.
  Reading (read_packed, used by the engine for every packed blob): the index gives the offset,
  the chain is walked through the entry headers, the whole base is inflated and the deltas are
  applied upwards one at a time with plain file reads, so memory is about base + result (2x the
  file; dulwich needed ~15x on real Rhino histories) and nothing is cached between calls. A whole
  object is streamed in 1 MiB pieces. Objects whose delta base is in another pack are left to
  dulwich. compact_open() is compact() for a caller that already holds the lock (thinning).
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import tempfile
import time
import zlib
from collections import Counter
from pathlib import Path

from dulwich.objects import Tag
from dulwich.pack import (
    OFS_DELTA,
    REF_DELTA,
    Pack,
    UnpackedObject,
    load_pack_index,
    write_pack_data,
    write_pack_index,
)
from dulwich.walk import ORDER_TOPO

from . import project

DEFAULT_MEMORY_MB = 512
AUTO_THRESHOLD_MB = 300   # maybe_compact runs when loose objects exceed this

_MB = 1024 * 1024
_TMP_PREFIX = "tmp_archpack_"   # a pack being written (removed if left by a crash)
_MAX_DEPTH = 50            # longest delta chain (git's default too)
_BATCH_FACTOR = 8          # a pack holds up to this x memory_mb of contents
_MIN_GAIN = 0.9            # a delta is used only if it is smaller than 90% of the whole object
# delta encoder (git delta format), see _delta
_PROBE = 64                # bytes compared to find where the old version picks up again
_STEP = 128                # ...tried every _STEP bytes of the new content
_NEAR = 8 << 10            # searched this far around the expected place in the base
_FAR = 256 << 10           # ...and every _FAR_EVERY probes this far
_FAR_EVERY = 32
_KEY = 48                  # content anchors of the global index: bytes hashed after an anchor
_FREQ = 64                 # anchor byte chosen to occur about once every _FREQ bytes
_CHECK = 1 << 20           # give up when, after each MiB, over 75% of it had no match
_TYPES = {b"commit": 1, b"tree": 2, b"blob": 3, b"tag": 4}
_NAMES = {v: k for k, v in _TYPES.items()}


# ------------------------------------------------------------------ loose objects on disk

def _objdir(path: str) -> Path:
    root = project.find_project(path)
    if root is None:
        raise project.ProjectError("This folder is not a tracked project yet. "
                                   "Start tracking it first.")
    return Path(root) / project.REPO_DIR / "objects"


def _loose(objdir: Path) -> dict[str, Path]:
    """{hex sha: file} of every loose object."""
    out: dict[str, Path] = {}
    with contextlib.suppress(OSError):
        for d in objdir.iterdir():
            if len(d.name) != 2 or not d.is_dir():
                continue
            for f in d.iterdir():
                if len(f.name) == 38 and f.is_file():
                    out[d.name + f.name] = f
    return out


def _size(f: Path) -> int:
    try:
        return f.stat().st_size
    except OSError:
        return 0


def _tree_bytes(d: Path) -> int:
    return sum(_size(f) for f in d.rglob("*") if f.is_file()) if d.is_dir() else 0


def _header(f: Path) -> tuple[bytes, int]:
    """(type, content size) read from the start of a loose object."""
    d = zlib.decompressobj()
    head = b""
    with open(f, "rb") as fh:
        while b"\0" not in head:
            chunk = fh.read(4096)
            if not chunk:
                raise ValueError(f"damaged object {f}")
            head += d.decompress(d.unconsumed_tail + chunk, 64 - len(head))
            if len(head) >= 64 and b"\0" not in head:
                raise ValueError(f"damaged object {f}")
    kind, size = head[:head.index(b"\0")].split(b" ")
    return kind, int(size)


def _read(f: Path) -> tuple[int, bytearray]:
    """(type number, content) of a loose object, decompressed straight into a buffer of the
    right size, so only the content is held (no compressed copy, no growing)."""
    kind, size = _header(f)
    head = len(kind) + 2 + len(str(size))
    out = bytearray(head + size)
    pos = 0
    d = zlib.decompressobj()
    with open(f, "rb") as fh:
        while True:
            chunk = fh.read(_MB)
            piece = d.decompress(chunk, _MB) if chunk else d.flush()
            while True:
                if pos + len(piece) > len(out):
                    raise ValueError(f"damaged object {f}")
                out[pos:pos + len(piece)] = piece
                pos += len(piece)
                if not d.unconsumed_tail:
                    break
                piece = d.decompress(d.unconsumed_tail, _MB)
            if not chunk:
                break
    if pos != len(out) or not d.eof:
        raise ValueError(f"damaged object {f}")
    del out[:head]  # cheap: bytearray drops a prefix without copying
    return _TYPES[kind], out


def _sha(type_num: int, data) -> str:
    """Object id of contents given as bytes or a list of chunks."""
    chunks = [data] if isinstance(data, (bytes, bytearray, memoryview)) else data
    h = hashlib.sha1(_NAMES[type_num] + b" %d\0" % sum(map(len, chunks)))
    for c in chunks:
        h.update(c)
    return h.hexdigest()


# ------------------------------------------------------------------ deltas

def _varint(n: int) -> bytearray:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if not n:
            out.append(b)
            return out
        out.append(b | 0x80)


def _emit_copy(out: bytearray, off: int, size: int) -> None:
    """Delta op: copy `size` bytes from the base at `off`."""
    while size:
        n = min(size, 0xFFFFFF)
        op, args = 0x80, bytearray()
        for k in range(4):
            byte = (off >> (8 * k)) & 0xFF
            if byte:
                op |= 1 << k
                args.append(byte)
        for k in range(3):
            byte = (n >> (8 * k)) & 0xFF
            if byte:
                op |= 0x10 << k
                args.append(byte)
        out.append(op)
        out += args
        off += n
        size -= n


def _emit_insert(out: bytearray, data: bytes, a: int, b: int) -> None:
    """Delta ops: insert data[a:b] literally (at most 127 bytes per op)."""
    while a < b:
        n = min(127, b - a)
        out.append(n)
        out += data[a:a + n]
        a += n


def _forward(t: bytes, i: int, b: bytes, j: int) -> int:
    """Length of the common run t[i:], b[j:]."""
    n = 0
    lim = min(len(t) - i, len(b) - j)
    c = 1 << 16
    while n < lim:
        c = min(c, lim - n)
        if t[i + n:i + n + c] == b[j + n:j + n + c]:
            n += c
            continue
        while c > 1:
            h = c // 2
            if t[i + n:i + n + h] == b[j + n:j + n + h]:
                n += h
                c -= h
            else:
                c = h
        return n
    return n


def _backward(t: bytes, i: int, lo: int, b: bytes, j: int) -> int:
    """Length of the common run ending at t[:i], b[:j], not going below t[lo]."""
    hi = min(i - lo, j)
    if hi <= 0 or t[i - 1] != b[j - 1]:
        return 0
    good, bad = 0, hi + 1
    while bad - good > 1:
        m = (good + bad) // 2
        if t[i - m:i] == b[j - m:j]:
            good = m
        else:
            bad = m
    return good


def _anchor_byte(data: bytes) -> bytes | None:
    """A byte value occurring about once every _FREQ bytes (anchors for the global index)."""
    n, w = len(data), 64 << 10
    sample = b"".join(data[k:k + w] for k in (0, n // 4, n // 2, 3 * n // 4, max(0, n - w)))
    if not sample:
        return None
    counts = Counter(sample)
    want = len(sample) / _FREQ
    best = min(range(256), key=lambda v: abs(counts.get(v, 0) - want))
    return bytes([best]) if counts.get(best, 0) else None


class _Index:
    """Content anchors of the base: hash of the _KEY bytes after each anchor byte -> offset."""

    def __init__(self, base: bytes):
        self.base = base
        self.v = _anchor_byte(base)
        self.map = {}
        if self.v is None:
            return
        find, v, m, cap = base.find, self.v, self.map, len(base) // 32 + 16  # bounds memory on odd data
        p = find(v)
        while p >= 0 and len(m) < cap:
            m.setdefault(hash(bytes(base[p:p + _KEY])), p)
            p = find(v, p + 1)

    def lookup(self, t: bytes, a: int, b: int) -> tuple[int, int] | None:
        """First (target pos, base pos) with matching anchored key, target anchors in [a, b)."""
        if self.v is None:
            return None
        find, v, m, base = t.find, self.v, self.map, self.base
        p = find(v, a, b)
        while p >= 0:
            key = bytes(t[p:p + _KEY])
            q = m.get(hash(key))
            if q is not None and base[q:q + _KEY] == key and len(key) == _KEY:
                return p, q
            p = find(v, p + 1, b)
        return None


def _delta(base: bytes, target: bytes, limit: int) -> bytearray | None:
    """Git delta turning `base` into `target`, or None if it would not be under `limit` bytes.
    Greedy: extend the current match; where it breaks, probe the target every _STEP bytes and
    look for the probe near the expected place in the base (insertions, replacements, small
    deletions), else through a content-anchored index of the whole base (moved parts). Gives up
    early on unrelated contents, so dissimilar drawings cost little time."""
    out = _varint(len(base)) + _varint(len(target))
    nb, nt = len(base), len(target)
    i = j = 0
    lit = 0          # start of pending literal bytes in target
    literal = 0      # total literal bytes so far
    check = _CHECK
    index = None
    while i < nt:
        n = _forward(target, i, base, j) if j < nb else 0
        if n >= 16:  # (shorter runs cost more as copy ops than as literal bytes)
            _emit_copy(out, j, n)
            i += n
            j += n
            lit = i
        else:
            # resync: probe the target every _STEP bytes, look nearby in the base
            probes, found = 0, False
            pos = i
            while pos + _PROBE <= nt:
                probe = target[pos:pos + _PROBE]
                w = _FAR if probes % _FAR_EVERY == _FAR_EVERY - 1 else _NEAR
                lo, hi = max(0, j - w), min(nb, j + w + _PROBE)
                q = base.find(probe, lo, hi)
                c = j + (pos - i)
                if q < 0 and c - w > hi:  # a replaced stretch: the base moved on as far
                    q = base.find(probe, c - w, min(nb, c + w + _PROBE))
                probes += 1
                if q >= 0:
                    found_at = pos
                else:
                    if index is None:
                        index = _Index(base)
                    hit = index.lookup(target, pos, min(nt, pos + _STEP))
                    if hit:
                        found_at, q = hit
                if q >= 0:
                    pos = found_at
                    m = _backward(target, pos, lit, base, q)
                    start, bpos = pos - m, q - m
                    literal += start - lit
                    _emit_insert(out, target, lit, start)
                    lit = i = start
                    j = bpos
                    found = True
                    break
                pos += _STEP
                if pos - i > _CHECK:
                    break
            if not found:
                if pos + _PROBE > nt:  # tail: no more probes fit
                    literal += nt - lit
                    _emit_insert(out, target, lit, nt)
                    i = lit = nt
                else:
                    # long stretch with no match: emit what we have, keep probing from there
                    literal += pos - lit
                    _emit_insert(out, target, lit, pos)
                    i = lit = pos
        if len(out) >= limit:
            return None
        if i >= check:
            if literal > 0.75 * i:
                return None
            check += _CHECK
    return out if len(out) < limit else None


# ------------------------------------------------------------------ history: file contents in order

def _history(p) -> tuple[dict[str, list[str]], dict[str, str]]:
    """({file: its distinct contents (blob ids), oldest first}, {blob id: newest file using it}),
    over every ref (options, approvals, put-aside changes, undo snapshots)."""
    store = p.repo.object_store
    starts, versions = [], []
    for ref, sha in p.repo.refs.as_dict().items():
        with contextlib.suppress(KeyError):
            o = store[sha]
            while isinstance(o, Tag):
                o = store[o.object[1]]
            if o.type_name == b"commit":
                starts.append(o.id)
                if ref.startswith((b"refs/heads/", b"refs/tags/")):
                    versions.append(o.id)
    seqs: dict[str, list[str]] = {}
    seen: dict[str, set] = {}
    owner: dict[str, str] = {}
    if not starts:
        return seqs, owner
    walker = p.repo.get_walker(include=starts, order=ORDER_TOPO)
    for entry in reversed(list(walker)):  # parents before children
        for rel, sha in p.tree_files(entry.commit.tree).items():
            owner[sha] = rel
            s = seen.setdefault(rel, set())
            if sha not in s:
                s.add(sha)
                seqs.setdefault(rel, []).append(sha)
    # The name a content goes by: from the real versions (options, approvals), newest last; undo
    # snapshots and put-aside changes (unordered among themselves) only name what nothing else uses.
    if versions:
        for entry in reversed(list(p.repo.get_walker(include=versions, order=ORDER_TOPO))):
            for rel, sha in p.tree_files(entry.commit.tree).items():
                owner[sha] = rel
    return seqs, owner


# ------------------------------------------------------------------ planning

def _plan(p, loose: dict[str, Path], memory_mb: int):
    """-> (batches, kept_loose, already_packed).
    batches: [[(sha, base sha or None)]] in write order; kept_loose: [{"file", "bytes"}]."""
    store = p.repo.object_store
    big = memory_mb * _MB // 4
    budget = int(_BATCH_FACTOR * memory_mb * _MB)
    seqs, owner = _history(p)

    already, small, blobs, kept, sizes = [], [], {}, [], {}
    for sha, f in sorted(loose.items()):
        if store.contains_packed(sha.encode()):
            already.append(sha)
            continue
        try:
            kind, size = _header(f)
        except (OSError, ValueError, zlib.error):
            continue  # damaged: leave it exactly as it is
        if kind != b"blob":
            small.append((sha, size))
            sizes[sha] = size
        elif size > big:
            kept.append({"file": owner.get(sha, ""), "bytes": _size(f)})
        else:
            blobs[sha] = size
    sizes.update(blobs)

    # chains: one per file, newest first; leftovers alone
    chains: list[list[str]] = []
    for rel in sorted(seqs):
        chain = [s for s in reversed(seqs[rel]) if s in blobs]
        for s in chain:
            blobs.pop(s)
        if chain:
            chains.append(chain)
    chains.extend([s] for s in sorted(blobs))
    batches: list[list[tuple[str, str | None]]] = []
    cur: list[tuple[str, str | None]] = [(s, None) for s, _ in small]
    used = sum(n for _, n in small)
    for chain in chains:
        prev, depth = None, 0
        for sha in chain:
            n = sizes[sha]
            if cur and used + n > budget:
                batches.append(cur)
                cur, used, prev = [], 0, None
            if prev is None or depth >= _MAX_DEPTH:
                cur.append((sha, None))
                depth = 0
            else:
                cur.append((sha, prev))
                depth += 1
            used += n
            prev = sha
    if cur:
        batches.append(cur)
    kept.sort(key=lambda k: (k["file"], -k["bytes"]))
    return batches, kept, already


# ------------------------------------------------------------------ writing and checking a pack

class _Damaged(Exception):
    """A loose object can't be read or doesn't match its id: it is left alone."""

    def __init__(self, sha: str):
        super().__init__(sha)
        self.sha = sha


def _records(batch, loose: dict[str, Path]):
    """UnpackedObject records for dulwich's pack writer, deltas against the planned base."""
    base_sha, base_data = None, None
    for sha, base in batch:
        try:
            type_num, data = _read(loose[sha])
        except (OSError, ValueError, KeyError, zlib.error):
            raise _Damaged(sha) from None
        if _sha(type_num, data) != sha:
            raise _Damaged(sha)
        record = None
        if base is not None and base == base_sha:
            delta = _delta(base_data, data, int(len(data) * _MIN_GAIN))
            if delta is not None:
                record = UnpackedObject(type_num, sha=bytes.fromhex(sha),
                                        delta_base=bytes.fromhex(base), decomp_chunks=[delta])
            delta = None
        if record is None:
            record = UnpackedObject(type_num, sha=bytes.fromhex(sha), decomp_chunks=[data])
        yield record
        record = None
        if type_num == 3:
            base_sha, base_data = sha, data
        data = None


def _apply_delta(base, delta: bytes) -> bytearray:
    """Apply a git delta into a buffer of the final size (copies go through memoryviews)."""
    def varint(i: int) -> tuple[int, int]:
        n = shift = 0
        while True:
            b = delta[i]
            i += 1
            n |= (b & 0x7F) << shift
            shift += 7
            if not b & 0x80:
                return n, i
    src_size, i = varint(0)
    size, i = varint(i)
    if src_size != len(base):
        raise ValueError("a delta was made against another base")
    out = bytearray(size)
    src, pos, end = memoryview(base), 0, len(delta)
    while i < end:
        op = delta[i]
        i += 1
        if op & 0x80:
            off = n = 0
            for k in range(4):
                if op & (1 << k):
                    off |= delta[i] << (8 * k)
                    i += 1
            for k in range(3):
                if op & (0x10 << k):
                    n |= delta[i] << (8 * k)
                    i += 1
            n = n or 0x10000
            if off + n > len(base) or pos + n > size:
                raise ValueError("a delta copies outside its base")
            out[pos:pos + n] = src[off:off + n]
        elif op:
            n = op
            if pos + n > size or i + n > end:
                raise ValueError("a delta is cut short")
            out[pos:pos + n] = delta[i:i + n]
            i += n
        else:
            raise ValueError("a delta has an unknown instruction")
        pos += n
    src.release()
    if pos != size:
        raise ValueError("a delta is cut short")
    return out


def _verify(pack_base: str, batch, object_format) -> None:
    """Read the new pack back from disk, start to end, and check it: its checksum, every object
    (deltas applied, content re-hashed against its id), each delta's base (the blob just before
    it) and the index entry of every object. Holds two blobs at most (dulwich's own lookups
    would re-resolve whole delta chains, or cache several big blobs)."""
    pack = Pack(pack_base, object_format=object_format)
    try:
        pack.check_length_and_checksum()  # also: as many objects in the pack as in its index
        want = {sha for sha, _ in batch}
        if len(pack.index) != len(want):
            raise ValueError("the pack index doesn't list every object")
        prev_off = prev_type = prev = None
        for u in pack.data.iter_unpacked():
            offset, kind, base, chunks = u.offset, u.pack_type_num, u.delta_base, u.decomp_chunks
            u = None
            if kind == OFS_DELTA:
                if offset - base != prev_off:
                    raise ValueError("a delta points at the wrong base")
                type_num, content = prev_type, _apply_delta(prev, b"".join(chunks))
            elif kind in _NAMES:
                type_num, content = kind, b"".join(chunks)
            else:
                raise ValueError("unexpected entry in the pack")
            chunks = None
            sha = _sha(type_num, content)
            if sha not in want or pack.index.object_offset(bytes.fromhex(sha)) != offset:
                raise ValueError(f"object {sha} reads back wrong")
            if type_num == 3:
                prev = None
                prev_off, prev_type, prev = offset, type_num, content
            content = None
    finally:
        pack.close()


def _write_batch(p, batch, loose: dict[str, Path]) -> None:
    """Write one pack under temporary names, verify it, move it into place, then remove the
    loose copies. On any failure the temporary files go and nothing else changes.
    (Not dulwich's add_pack(): its commit re-reads the whole pack to index it, resolving every
    delta again, which took more memory than writing. The writer already returns each object's
    offset and CRC, so the index is written from those; _verify then reads everything back.)"""
    store = p.repo.object_store
    pack_dir = Path(store.pack_dir)
    fd, tmp = tempfile.mkstemp(dir=pack_dir, prefix=_TMP_PREFIX, suffix=".pack")
    tmp_base = tmp[:-len(".pack")]
    try:
        with os.fdopen(fd, "wb") as f:
            entries, checksum = write_pack_data(f.write, _records(batch, loose),
                                                store.object_format, num_records=len(batch))
            f.flush()
            os.fsync(f.fileno())
        with open(tmp_base + ".idx", "wb") as f:
            write_pack_index(f, sorted((k, off, crc) for k, (off, crc) in entries.items()),
                             checksum, version=2)
            f.flush()
            os.fsync(f.fileno())
        _verify(tmp_base, batch, store.object_format)
        final = pack_dir / ("pack-" + checksum.hex())
        if not final.with_suffix(".idx").exists():
            os.replace(tmp, final.with_suffix(".pack"))  # the pack first, then its index
            os.replace(tmp_base + ".idx", final.with_suffix(".idx"))
    finally:
        for leftover in (tmp, tmp_base + ".idx"):
            with contextlib.suppress(OSError):
                os.unlink(leftover)
    _drop_loose([s for s, _ in batch], loose)


def _drop_loose(batch_shas: list[str], loose: dict[str, Path]) -> None:
    for sha in batch_shas:
        f = loose[sha]
        with contextlib.suppress(OSError):  # e.g. Windows: open elsewhere; the pack has it anyway
            f.unlink()
        with contextlib.suppress(OSError):
            f.parent.rmdir()


# ------------------------------------------------------------------ reading packed objects (lean)

class _Elsewhere(Exception):
    """A delta's base is not in the same pack: leave this object to dulwich."""


class _PackFile:
    """One pack + its index, read with plain file reads (no mmap of the pack, so nothing stays
    locked on Windows once closed). Objects are resolved by walking their delta chain through
    the headers first, then inflating the whole base and applying the deltas upwards one at a
    time: memory is about base + result (2x the object), never the chain."""

    def __init__(self, base: str, object_format):
        self.idx = load_pack_index(base + ".idx", object_format)
        try:
            self.f = open(base + ".pack", "rb")
        except BaseException:
            self.idx.close()
            raise
        self.cache: tuple[int, int, bytearray] | None = None  # (offset, type, content), opt-in

    def close(self) -> None:
        self.f.close()
        self.idx.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def offset(self, sha: bytes) -> int | None:
        try:
            return self.idx.object_offset(sha)
        except KeyError:
            return None

    def header(self, off: int) -> tuple[int, int, int | None, int]:
        """(pack type, size, base offset for deltas or None, offset of the zlib data)."""
        self.f.seek(off)
        buf = self.f.read(64)
        b = buf[0]
        kind, size, shift, i = (b >> 4) & 7, b & 15, 4, 1
        while b & 0x80:
            b = buf[i]
            i += 1
            size |= (b & 0x7F) << shift
            shift += 7
        base = None
        if kind == OFS_DELTA:
            b = buf[i]
            i += 1
            rel = b & 0x7F
            while b & 0x80:
                b = buf[i]
                i += 1
                rel = ((rel + 1) << 7) | (b & 0x7F)
            base = off - rel
        elif kind == REF_DELTA:
            base = self.offset(bytes(buf[i:i + 20]))
            i += 20
            if base is None:
                raise _Elsewhere
        elif kind not in _NAMES:
            raise ValueError("unexpected entry in a pack")
        return kind, size, base, off + i

    def stream(self, start: int, size: int):
        """The inflated data at `start`, in pieces of at most 1 MiB."""
        d = zlib.decompressobj()
        self.f.seek(start)
        got = 0
        while not d.eof:
            data = d.unconsumed_tail or self.f.read(_MB)
            if not data:
                raise ValueError("a pack entry is cut short")
            piece = d.decompress(data, _MB)
            got += len(piece)
            if got > size:
                raise ValueError("a pack entry is longer than it says")
            if piece:
                yield piece
        if got != size:
            raise ValueError("a pack entry is cut short")

    def inflate(self, start: int, size: int) -> bytearray:
        out = bytearray(size)
        pos = 0
        for piece in self.stream(start, size):
            out[pos:pos + len(piece)] = piece
            pos += len(piece)
        return out

    def chain(self, off: int) -> list[tuple[int, int, int | None, int]]:
        """Headers from the object down to the whole object its deltas start from."""
        out, seen = [], set()
        while True:
            if off in seen:
                raise ValueError("a delta chain loops")
            seen.add(off)
            h = self.header(off)
            out.append(h)
            if self.cache is not None and self.cache[0] == off:
                return out
            if h[2] is None:
                return out
            off = h[2]

    def resolve(self, off: int) -> tuple[int, bytearray]:
        """(object type, content) of the object at `off`."""
        hs = self.chain(off)
        offs = [off] + [h[2] for h in hs[:-1]]
        last = offs[-1]
        if self.cache is not None and self.cache[0] == last:
            kind, content = self.cache[1], self.cache[2]
        else:
            kind, size, _, start = hs[-1]
            content = self.inflate(start, size)
        for h in reversed(hs[:-1]):
            delta = bytes(self.inflate(h[3], h[1]))
            content = _apply_delta(content, delta)
            delta = None
        if self.cache is not None:
            self.cache = (off, kind, content)
        return kind, content


def _pack_bases(objdir: Path) -> list[str]:
    pdir = objdir / "pack"
    if not pdir.is_dir():
        return []
    return sorted(str(f)[:-len(".idx")] for f in pdir.glob("pack-*.idx")
                  if f.with_suffix(".pack").is_file())


def read_packed(objdir: str | Path, sha: str, object_format):
    """The content of a packed object as an iterator of chunks (at most 1 MiB each), or None
    when no pack holds it (or its delta base is in another pack: then let dulwich read it).
    A whole object is streamed; a delta is resolved with base + result in memory (~2x the
    object), however long its chain. Nothing is kept between calls."""
    raw = bytes.fromhex(sha)
    for base in _pack_bases(Path(objdir)):
        try:
            with _PackFile(base, object_format) as pf:
                off = pf.offset(raw)
                if off is None:
                    continue
                whole = pf.header(off)[2] is None
        except Exception:  # noqa: BLE001 - base elsewhere, odd or unreadable pack: dulwich decides
            return None
        return _packed_chunks(base, object_format, off, whole)
    return None


def _packed_chunks(base: str, object_format, off: int, whole: bool):
    with _PackFile(base, object_format) as pf:
        if whole:
            _, size, _, start = pf.header(off)
            yield from pf.stream(start, size)
            return
        _, content = pf.resolve(off)
        view = memoryview(content)
        try:
            for i in range(0, len(content), _MB):
                yield bytes(view[i:i + _MB])
        finally:
            view.release()


# ------------------------------------------------------------------ public

def loose_bytes(path: str) -> int:
    """Bytes in loose objects (not yet compacted)."""
    return sum(_size(f) for f in _loose(_objdir(path)).values())


def compact(path: str, memory_mb: int = DEFAULT_MEMORY_MB) -> dict:
    """Pack loose objects with deltas.
    -> {"before": bytes of .archgit/objects, "after": bytes, "packed": n objects,
        "kept_loose": [{"file": a project file name it belongs to (or ""), "bytes": n}],
        "seconds": float}
    Errors: ProjectError (not a project, another operation is running)."""
    with project._open(path, write=True) as p:
        return compact_open(p, memory_mb)


def compact_open(p, memory_mb: int = DEFAULT_MEMORY_MB) -> dict:
    """compact() on a project already opened with the write lock held (storage_thin uses it
    after thinning packed contents). Same result and errors."""
    t0 = time.monotonic()
    memory_mb = max(int(memory_mb), 1)
    objdir = p.objdir
    before = _tree_bytes(objdir)
    for leftover in (objdir / "pack").glob(_TMP_PREFIX + "*"):  # from a crash
        with contextlib.suppress(OSError):
            leftover.unlink()
    loose = _loose(objdir)
    try:
        batches, kept, already = _plan(p, loose, memory_mb)
        _drop_loose(already, loose)
        packed = len(already)
        for batch in batches:
            while batch:
                try:
                    _write_batch(p, batch, loose)
                except _Damaged as e:  # pack the rest of the batch without it
                    batch = [(s, None if b == e.sha else b) for s, b in batch if s != e.sha]
                    continue
                packed += len(batch)
                break
    except Exception as e:  # say it plainly; nothing was lost
        raise project.ProjectError(
            "I couldn't finish compacting the history this time, but nothing was lost: "
            f"every version is still there and readable. (Details: {e})") from e
    after = _tree_bytes(objdir)
    return {"before": before, "after": after, "packed": packed, "kept_loose": kept,
            "seconds": round(time.monotonic() - t0, 2)}


def _packable_loose_bytes(path: str, memory_mb: int) -> int:
    big = max(int(memory_mb), 1) * _MB // 4
    total = 0
    for f in _loose(_objdir(path)).values():
        with contextlib.suppress(OSError, ValueError):
            if _header(f)[1] <= big:
                total += _size(f)
    return total


def maybe_compact(path: str, threshold_mb: int = AUTO_THRESHOLD_MB,
                  memory_mb: int = DEFAULT_MEMORY_MB) -> dict | None:
    """Called after a version is saved: compact only when loose objects exceed threshold_mb.
    -> None when not needed; else the compact() result. Never raises (problems -> None).
    Loose blobs too big to pack (> memory_mb / 4) don't count, so they can't make every save
    start a compaction that would leave them loose anyway."""
    try:
        limit = threshold_mb * _MB
        if loose_bytes(path) <= limit or _packable_loose_bytes(path, memory_mb) <= limit:
            return None
        return compact(path, memory_mb)
    except Exception:  # noqa: BLE001 - the save already happened; compacting can wait
        return None
