"""Tests for compacting the project history (storage_pack.py), on real temporary projects."""
from __future__ import annotations

import hashlib
import random
import shutil
import subprocess
import zlib
from pathlib import Path

import pytest
from arch_apps_mcp.versions import project as pj
from arch_apps_mcp.versions import storage_pack as sp
from arch_apps_mcp.versions.project import ProjectError
from dulwich.pack import apply_delta

MB = 1024 * 1024
REAL_3DM = Path("/tmp/cad/on/example_files/V1/v1_Soccer.3dm")  # used when present (dev machine)


def start_bytes(seed: int, size: int) -> bytearray:
    if seed == 0 and REAL_3DM.is_file():
        return bytearray(REAL_3DM.read_bytes())
    r = random.Random(seed)
    # drawing-like: random records with some repeated structure
    rec = [r.randbytes(r.randrange(40, 400)) for _ in range(64)]
    out = bytearray()
    while len(out) < size:
        out += rec[r.randrange(64)] + r.randbytes(r.randrange(8, 200))
    return out[:size]


def noise(seed: int, size: int) -> bytearray:
    """Incompressible contents (like a DWG, which is compressed inside)."""
    return bytearray(random.Random(seed).randbytes(size))


def edit(data: bytearray, r: random.Random) -> bytearray:
    """A new version: a few objects changed, one added, one removed."""
    data = bytearray(data)
    for _ in range(3):
        p = r.randrange(len(data) - 3000)
        data[p:p + 1500] = r.randbytes(1500)
    p = r.randrange(len(data))
    data[p:p] = r.randbytes(4000)
    p = r.randrange(len(data) - 3000)
    del data[p:p + 2500]
    return data


def obj_files(d: Path) -> dict[str, int]:
    od = d / ".archgit" / "objects"
    return {str(f.relative_to(od)): f.stat().st_size for f in od.rglob("*") if f.is_file()}


def packs(d: Path) -> list[Path]:
    return sorted((d / ".archgit" / "objects" / "pack").glob("*.pack"))


def build(tmp_path: Path, versions: int = 8, size: int = 600_000) -> tuple[Path, dict]:
    """A project with many versions of two drawings, an option, an approval and a put-aside
    change. -> (folder, {commit id: {file: bytes}})."""
    d = tmp_path / "Villa"
    d.mkdir()
    r = random.Random(7)
    a, b = start_bytes(0, size), start_bytes(1, size)
    (d / "model.3dm").write_bytes(a)
    (d / "plans").mkdir()
    (d / "plans" / "ground.dwg").write_bytes(b)
    (d / "notes.txt").write_text("first")
    pj.init(str(d), "Villa")
    expected = {}

    def save(msg):
        return save_version(d, msg, expected)

    save("v0")
    for i in range(1, versions):
        a = edit(a, r)
        (d / "model.3dm").write_bytes(a)
        if i % 2:
            b = edit(b, r)
            (d / "plans" / "ground.dwg").write_bytes(b)
        save(f"v{i}")
    pj.tag(str(d), "Client OK")
    pj.create_branch(str(d), "Option B")
    (d / "model.3dm").write_bytes(edit(a, r))
    save("option b")
    pj.switch(str(d), "main")
    (d / "notes.txt").write_text("unsaved idea")
    pj.stash_save(str(d), "idea")
    return d, expected


def files_now(d: Path) -> dict[str, bytes]:
    return {str(f.relative_to(d)).replace("\\", "/"): f.read_bytes()
            for f in d.rglob("*") if f.is_file() and ".archgit" not in f.parts}


def save_version(d: Path, msg: str, expected: dict) -> str:
    cid = pj.commit(str(d), msg)["id"]
    expected[cid] = files_now(d)
    return cid


def check_versions(d: Path, expected: dict) -> None:
    """Every version comes back byte-exact (restore, compare, undo)."""
    for cid, files in expected.items():
        done = pj.restore(str(d), cid)
        for rel, data in files.items():
            assert (d / rel).read_bytes() == data, (cid, rel)
        if done["restored"] or done["deleted"]:  # (restoring the current version does nothing)
            pj.undo_last_operation(str(d))
    assert pj.status(str(d))["clean"]


def git_fsck(d: Path) -> None:
    if shutil.which("git"):
        out = subprocess.run(["git", "--git-dir", str(d / ".archgit"), "fsck", "--full", "--strict"],
                             capture_output=True, text=True)
        assert out.returncode == 0, out.stderr


@pytest.fixture
def built(tmp_path):
    return build(tmp_path)


# ------------------------------------------------------------------ the delta encoder

def roundtrip(base: bytes, target: bytes, limit: int | None = None):
    d = sp._delta(base, target, limit or len(target) + 64)
    if d is not None:
        assert b"".join(apply_delta(base, bytes(d))) == target
    return d


def test_delta_encoder_cases():
    r = random.Random(3)
    base = bytes(start_bytes(5, 3 * MB))
    # scattered edits, insertions, deletions
    t = bytes(edit(edit(bytearray(base), r), r))
    d = roundtrip(base, t)
    assert d is not None and len(d) < 40_000
    # a moved part (found through the global index), and a long new stretch in the middle
    moved = base[2 * MB:2 * MB + 300_000] + base[:2 * MB] + r.randbytes(1_200_000) + base[-5000:]
    d = roundtrip(base, moved)
    assert d is not None and len(d) < 1_300_000
    # unrelated contents: given up early
    assert roundtrip(base, r.randbytes(3 * MB), int(3 * MB * 0.9)) is None
    # limits, tiny and empty inputs, repetitive data
    assert roundtrip(base, t, 100) is None
    assert roundtrip(b"", b"abc") is not None
    assert roundtrip(b"abc", b"") is not None
    assert roundtrip(b"", b"") is not None
    zeros = bytes(200_000)
    roundtrip(zeros, zeros[:150_000] + b"x" * 300 + zeros)
    roundtrip(b"ab" * 100_000, b"ba" * 100_000)
    # big copies (over 16 MB in one op) and long literal runs
    big = r.randbytes(17 * MB)
    assert len(roundtrip(big, big)) < 64
    for _ in range(30):  # fuzz
        n = r.randrange(1, 300_000)
        b0 = bytes(start_bytes(r.randrange(100), n))
        t0 = bytearray(b0)
        for _ in range(r.randrange(0, 6)):
            p = r.randrange(len(t0) + 1)
            if r.random() < 0.5:
                t0[p:p] = r.randbytes(r.randrange(1, 5000))
            else:
                del t0[p:p + r.randrange(1, 5000)]
        roundtrip(b0, bytes(t0))


def test_apply_delta_checks_everything():
    base = bytes(range(256)) * 10
    target = base[100:900] + b"new" + base[:50]
    d = bytes(sp._delta(base, target, len(target)))
    assert sp._apply_delta(base, d) == target
    big = bytes(70_000)
    # a copy with no size bytes means 0x10000 (git's rule)
    assert sp._apply_delta(big, b"\xf0\xa2\x04\x80\x80\x04\x80") == bytes(0x10000)
    with pytest.raises(ValueError, match="another base"):
        sp._apply_delta(base[:-1], d)
    with pytest.raises(ValueError, match="outside its base"):
        sp._apply_delta(b"ab", b"\x02\x05\x91\x01\x05")  # copy 5 bytes from offset 1
    with pytest.raises(ValueError, match="cut short"):
        sp._apply_delta(b"ab", b"\x02\x05\x05abc")  # insert 5, only 3 given
    with pytest.raises(ValueError, match="cut short"):
        sp._apply_delta(b"ab", b"\x02\x05\x01a")  # target shorter than announced
    with pytest.raises(ValueError, match="unknown instruction"):
        sp._apply_delta(b"ab", b"\x02\x05\x00")


def test_anchor_byte():
    assert sp._anchor_byte(b"") is None
    assert sp._anchor_byte(bytes(100_000)) is None
    assert sp._Index(bytes(1000)).lookup(b"x" * 100, 0, 100) is None
    assert sp._anchor_byte(random.Random(1).randbytes(100_000)) is not None


# ------------------------------------------------------------------ compact

def test_compact_shrinks_and_keeps_every_version(built):
    d, expected = built
    before_log = pj.log(str(d), limit=1000)
    before_branches, before_tags = pj.branches(str(d)), pj.tags(str(d))
    loose = sp.loose_bytes(str(d))
    assert loose > 3 * MB  # real sample (dev machine) or generated stand-in (CI)

    res = sp.compact(str(d / "plans"))
    assert set(res) == {"before", "after", "packed", "kept_loose", "seconds"}
    assert res["before"] >= loose
    assert res["after"] < res["before"] / 4
    assert res["packed"] > 20 and res["kept_loose"] == []
    assert isinstance(res["seconds"], float)
    assert sp.loose_bytes(str(d)) == 0
    assert len(packs(d)) == 1
    assert not (d / ".archgit" / "lock").exists()
    assert not list((d / ".archgit" / "objects" / "pack").glob("tmp*"))
    git_fsck(d)

    assert pj.log(str(d), limit=1000) == before_log
    assert pj.branches(str(d)) == before_branches and pj.tags(str(d)) == before_tags
    assert pj.status(str(d))["clean"]
    check_versions(d, expected)
    pj.switch(str(d), "Option B")
    pj.switch(str(d), "main")
    pj.stash_pop(str(d))
    assert (d / "notes.txt").read_text() == "unsaved idea"


def test_compact_twice_and_new_versions_after(built):
    d, expected = built
    sp.compact(str(d))
    again = sp.compact(str(d))
    assert again["kept_loose"] == []
    assert len(packs(d)) == 1
    # the engine keeps adding loose versions; a second compact packs them in a new pack
    r = random.Random(11)
    data = bytearray((d / "model.3dm").read_bytes())
    for i in range(4):
        data = edit(data, r)
        (d / "model.3dm").write_bytes(data)
        save_version(d, f"after {i}", expected)
    assert sp.loose_bytes(str(d)) > 1 * MB
    res = sp.compact(str(d))
    assert res["packed"] > 4
    assert sp.loose_bytes(str(d)) == 0
    assert len(packs(d)) == 2
    git_fsck(d)
    for cid in list(expected)[-4:]:
        if pj.restore(str(d), cid, files=["model.3dm"])["restored"]:
            assert (d / "model.3dm").read_bytes() == expected[cid]["model.3dm"]
            pj.undo_last_operation(str(d))
    check_versions(d, expected)


def test_small_memory_batches_depth_and_big_files_stay_loose(tmp_path, monkeypatch):
    d, expected = build(tmp_path, versions=10, size=900_000)
    big = noise(9, 5 * MB)
    (d / "site" / "survey").mkdir(parents=True)
    (d / "site" / "survey" / "scan.dwg").write_bytes(big)
    save_version(d, "survey", expected)
    (d / "site" / "survey" / "scan.dwg").write_bytes(edit(big, random.Random(1)))
    save_version(d, "survey 2", expected)
    monkeypatch.setattr(sp, "_MAX_DEPTH", 2)
    monkeypatch.setattr(sp, "_BATCH_FACTOR", 0.25)

    res = sp.compact(str(d), memory_mb=16)  # blobs > 4 MB stay loose; 4 MB packs
    assert [k["file"] for k in res["kept_loose"]] == ["site/survey/scan.dwg"] * 2
    assert all(k["bytes"] > 4 * MB for k in res["kept_loose"])
    assert len(packs(d)) >= 2
    assert sp.loose_bytes(str(d)) == sum(k["bytes"] for k in res["kept_loose"])
    git_fsck(d)
    check_versions(d, expected)
    # memory_mb is clamped to a sane minimum
    assert sp.compact(str(d), memory_mb=1)["kept_loose"] == res["kept_loose"]


def test_kept_loose_file_name_is_the_newest_path(tmp_path):
    d = tmp_path / "p"
    d.mkdir()
    data = noise(4, 5 * MB)
    (d / "old name.3dm").write_bytes(data)
    pj.init(str(d), "p")
    pj.commit(str(d), "one")
    (d / "old name.3dm").rename(d / "new name.3dm")
    pj.commit(str(d), "renamed")
    res = sp.compact(str(d), memory_mb=16)
    assert res["kept_loose"] == [{"file": "new name.3dm", "bytes": res["kept_loose"][0]["bytes"]}]


def test_duplicates_unreachable_and_damaged_loose_objects(built):
    d, expected = built
    sp.compact(str(d))
    od = d / ".archgit" / "objects"
    # a loose copy of an object that is already packed (e.g. written again by the engine)
    blob = (d / "model.3dm").read_bytes()
    raw = b"blob %d\0" % len(blob) + blob
    sha = hashlib.sha1(raw).hexdigest()
    (od / sha[:2]).mkdir(exist_ok=True)
    (od / sha[:2] / sha[2:]).write_bytes(zlib.compress(raw, 1))
    # an object no version uses (left by an interrupted save)
    orphan = b"blob 9\0leftover!"
    osha = hashlib.sha1(orphan).hexdigest()
    (od / osha[:2]).mkdir(exist_ok=True)
    (od / osha[:2] / osha[2:]).write_bytes(zlib.compress(orphan))
    # damaged: not zlib at all / content that doesn't match its name
    bad1 = od / "ab" / ("c" * 38)
    bad1.parent.mkdir(exist_ok=True)
    bad1.write_bytes(b"not an object")
    bad2 = od / "ab" / ("d" * 38)
    bad2.write_bytes(zlib.compress(b"blob 5\0hello"))
    bad3 = od / "ab" / ("e" * 38)
    bad3.write_bytes(zlib.compress(b"x" * 100))  # no header end within 64 bytes
    bad4 = od / "ab" / ("f" * 38)
    bad4.write_bytes(zlib.compress(b"blob 5000\0" + random.Random(2).randbytes(5000))[:-100])
    bad5 = od / "ab" / ("a" * 38)
    bad5.write_bytes(zlib.compress(b"blob"))  # ends before the header does
    bad6 = od / "ab" / ("b" * 38)
    bad6.write_bytes(zlib.compress(b"blob 5\0hello world"))  # longer than it says

    res = sp.compact(str(d))
    assert res["packed"] == 2
    assert not (od / sha[:2] / sha[2:]).exists()
    assert not (od / osha[:2] / osha[2:]).exists()
    assert all(f.exists() for f in (bad1, bad2, bad3, bad4, bad5, bad6))
    assert sp._size(od / "nothing here") == 0
    with pj._open(str(d)) as p:
        assert p.repo.object_store[osha.encode()].data == b"leftover!"
    check_versions(d, expected)


def test_damaged_blob_in_the_middle_of_a_chain(built):
    d, expected = built
    log = pj.log(str(d), limit=1000)
    with pj._open(str(d)) as p:
        files = p.commit_files(p.resolve(log[3]["id"]))
    sha = files["model.3dm"]
    f = d / ".archgit" / "objects" / sha[:2] / sha[2:]
    good = f.read_bytes()
    f.write_bytes(zlib.compress(b"blob 3\0bad"))
    sp.compact(str(d))
    assert f.exists() and sp.loose_bytes(str(d)) == f.stat().st_size
    f.write_bytes(good)  # repaired: everything still restores (the damaged one stayed loose)
    check_versions(d, expected)
    sp.compact(str(d))
    assert sp.loose_bytes(str(d)) == 0


def test_lock_held_refuses_and_changes_nothing(built, monkeypatch):
    d, _ = built
    monkeypatch.setattr(pj, "_LOCK_WAIT", 0.3)
    (d / ".archgit" / "lock").write_text("12345 busy")
    before = obj_files(d)
    with pytest.raises(ProjectError, match="Another change to this project"):
        sp.compact(str(d))
    assert sp.maybe_compact(str(d), threshold_mb=0) is None
    assert obj_files(d) == before


def test_failure_after_pack_written_leaves_everything_readable(built, monkeypatch):
    d, expected = built
    before = obj_files(d)

    def broken(*a, **k):
        raise RuntimeError("disk hiccup")

    monkeypatch.setattr(sp, "_verify", broken)
    with pytest.raises(ProjectError, match="nothing was lost"):
        sp.compact(str(d))
    assert packs(d) == []
    assert obj_files(d) == before
    monkeypatch.undo()
    check_versions(d, expected)


def test_failure_while_writing_and_while_committing(built, monkeypatch):
    d, expected = built
    before = obj_files(d)
    real = sp._records

    def records(batch, loose):
        for i, rec in enumerate(real(batch, loose)):
            if i == 5:
                raise OSError("disk full")
            yield rec

    monkeypatch.setattr(sp, "_records", records)
    with pytest.raises(ProjectError, match="disk full"):
        sp.compact(str(d))
    assert obj_files(d) == before
    monkeypatch.undo()

    # the pack is written but writing its index fails
    def no_index(*a, **k):
        raise OSError("index failed")

    monkeypatch.setattr(sp, "write_pack_index", no_index)
    with pytest.raises(ProjectError, match="index failed"):
        sp.compact(str(d))
    assert obj_files(d) == before
    monkeypatch.undo()
    check_versions(d, expected)


def test_objects_that_dont_match_their_id_are_left_alone(built, monkeypatch):
    d, expected = built
    before = obj_files(d)
    monkeypatch.setattr(sp, "_sha", lambda t, data: "0" * 40)
    res = sp.compact(str(d))  # every object looks damaged: nothing is packed, nothing lost
    assert res["packed"] == 0 and packs(d) == [] and obj_files(d) == before
    monkeypatch.undo()
    check_versions(d, expected)


def test_a_pack_that_reads_back_wrong_is_removed(built, monkeypatch):
    d, expected = built
    before = obj_files(d)
    real = sp._apply_delta
    monkeypatch.setattr(sp, "_apply_delta", lambda base, delta: real(base, delta) + b"!")
    with pytest.raises(ProjectError, match="reads back wrong"):
        sp.compact(str(d))
    assert packs(d) == [] and obj_files(d) == before
    assert not list((d / ".archgit" / "objects" / "pack").glob("tmp*"))
    monkeypatch.undo()
    check_versions(d, expected)


def write_test_pack(tmp_path: Path, records, index_entries=None) -> str:
    """A pack (and its index) from (type, sha, delta base or None, chunks) records."""
    from dulwich.object_format import DEFAULT_OBJECT_FORMAT
    from dulwich.pack import UnpackedObject, write_pack_data, write_pack_index
    base = str(tmp_path / "pack-test")
    recs = [UnpackedObject(t, sha=bytes.fromhex(s), delta_base=b and bytes.fromhex(b),
                           decomp_chunks=c) for t, s, b, c in records]
    with open(base + ".pack", "wb") as f:
        entries, checksum = write_pack_data(f.write, iter(recs), DEFAULT_OBJECT_FORMAT,
                                            num_records=len(recs))
    with open(base + ".idx", "wb") as f:
        write_pack_index(f, sorted((k, o, c) for k, (o, c) in entries.items()), checksum)
    return base


def test_verify_rejects_bad_packs(tmp_path):
    from dulwich.object_format import DEFAULT_OBJECT_FORMAT as FMT
    a, b, c = b"A" * 5000, b"B" * 5000, b"A" * 4000 + b"C" * 1000
    sa, sb, sc = (sp._sha(3, x) for x in (a, b, c))
    dc = bytes(sp._delta(a, c, len(c)))
    good = write_test_pack(tmp_path, [(3, sa, None, [a]), (3, sc, sa, [dc])])
    sp._verify(good, [(sa, None), (sc, sa)], FMT)
    with pytest.raises(ValueError, match="doesn't list every object"):
        sp._verify(good, [(sa, None), (sc, sa), (sb, None)], FMT)
    with pytest.raises(ValueError, match="reads back wrong"):
        sp._verify(good, [(sa, None), (sb, None)], FMT)
    (tmp_path / "x").mkdir()
    wrong_base = write_test_pack(tmp_path / "x", [(3, sa, None, [a]), (3, sb, None, [b]),
                                                  (3, sc, sa, [dc])])
    with pytest.raises(ValueError, match="wrong base"):
        sp._verify(wrong_base, [(sa, None), (sb, None), (sc, sa)], FMT)
    (tmp_path / "y").mkdir()
    ref_delta = write_test_pack(tmp_path / "y", [(3, sc, sa, [dc])])  # base not in the pack
    with pytest.raises(ValueError, match="unexpected entry"):
        sp._verify(ref_delta, [(sc, sa)], FMT)
    (tmp_path / "z").mkdir()
    twice = write_test_pack(tmp_path / "z", [(3, sa, None, [a]), (3, sa, None, [a])])
    with pytest.raises(AssertionError, match="Length mismatch"):
        sp._verify(twice, [(sa, None)], FMT)


def test_leftovers_of_a_crash_are_removed(built):
    d, _ = built
    left = d / ".archgit" / "objects" / "pack" / (sp._TMP_PREFIX + "x.pack")
    left.write_bytes(b"half a pack")
    sp.compact(str(d))
    assert not left.exists()


def test_not_a_project(tmp_path):
    with pytest.raises(ProjectError, match="not a tracked project"):
        sp.compact(str(tmp_path))
    with pytest.raises(ProjectError, match="not a tracked project"):
        sp.loose_bytes(str(tmp_path))
    assert sp.maybe_compact(str(tmp_path), threshold_mb=0) is None


def test_empty_project(tmp_path):
    d = tmp_path / "e"
    d.mkdir()
    pj.init(str(d), "e")
    res = sp.compact(str(d))
    assert res["packed"] == 0 and res["kept_loose"] == [] and packs(d) == []


# ------------------------------------------------------------------ maybe_compact

def test_maybe_compact_threshold(built):
    d, expected = built
    assert sp.maybe_compact(str(d)) is None  # a few MB: under the default 300 MB
    assert sp.maybe_compact(str(d), threshold_mb=1000) is None
    assert packs(d) == []
    res = sp.maybe_compact(str(d), threshold_mb=1)
    assert res is not None and res["packed"] > 20
    assert sp.maybe_compact(str(d), threshold_mb=0) is None  # nothing loose left
    check_versions(d, expected)


def test_maybe_compact_ignores_blobs_too_big_to_pack(tmp_path):
    d = tmp_path / "p"
    d.mkdir()
    (d / "scan.dwg").write_bytes(noise(8, 5 * MB))
    pj.init(str(d), "p")
    pj.commit(str(d), "one")
    assert sp.loose_bytes(str(d)) > 4 * MB
    # only the big blob is over the threshold: compacting would leave it loose anyway
    assert sp.maybe_compact(str(d), threshold_mb=1, memory_mb=16) is None
    assert sp.maybe_compact(str(d), threshold_mb=1, memory_mb=64)["packed"] >= 3


def test_maybe_compact_never_raises(built, monkeypatch):
    d, _ = built

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(sp, "compact", boom)
    assert sp.maybe_compact(str(d), threshold_mb=0) is None


# ------------------------------------------------------------------ the lean packed reader

def hand_pack(pdir: Path, fmt, external: bytes | None = None):
    """x = REF delta on y (y written later), y whole, z = OFS delta on x, w whole; optionally a
    REF delta on an object in no pack of this folder."""
    from dulwich.objects import Blob
    from dulwich.pack import REF_DELTA, UnpackedObject, write_pack_data, write_pack_index
    base = random.Random(4).randbytes(300_000)
    y, x, z, w = (Blob.from_string(b) for b in (base + b"y", base + b"xx" + base[:5000],
                                                   base[1000:] + b"xxz", b"standalone"))

    def dl(a, b):
        return [bytes(sp._delta(a.as_raw_string(), b.as_raw_string(), 10**9))]

    recs = [UnpackedObject(REF_DELTA, delta_base=y.sha().digest(), decomp_chunks=dl(y, x),
                           sha=x.sha().digest()),
            UnpackedObject(3, decomp_chunks=[y.as_raw_string()], sha=y.sha().digest()),
            UnpackedObject(3, delta_base=x.sha().digest(), decomp_chunks=dl(x, z),
                           sha=z.sha().digest()),
            UnpackedObject(3, decomp_chunks=[w.as_raw_string()], sha=w.sha().digest())]
    objs = {"x": x, "y": y, "z": z, "w": w}
    if external is not None:
        e = Blob.from_string(external + b"e")
        recs.append(UnpackedObject(REF_DELTA, delta_base=Blob.from_string(external).sha().digest(),
                                   decomp_chunks=[bytes(sp._delta(external, e.data, 10**9))],
                                   sha=e.sha().digest()))
        objs["e"] = e
    pdir.mkdir(parents=True, exist_ok=True)
    with open(pdir / "pack-hand.pack", "wb") as f:
        entries, checksum = write_pack_data(f.write, iter(recs), fmt, num_records=len(recs))
    with open(pdir / "pack-hand.idx", "wb") as f:
        write_pack_index(f, sorted((k, o, c) for k, (o, c) in entries.items()), checksum)
    return objs


def test_read_packed_resolves_ref_and_ofs_deltas(tmp_path):
    from dulwich.object_format import DEFAULT_OBJECT_FORMAT as FMT
    objdir = tmp_path / "objects"
    assert sp.read_packed(objdir, "0" * 40, FMT) is None  # no pack folder at all
    objs = hand_pack(objdir / "pack", FMT, external=b"elsewhere" * 100)
    for k in "xyzw":
        chunks = list(sp.read_packed(objdir, objs[k].id.decode(), FMT))
        assert all(len(c) <= MB for c in chunks)
        assert b"".join(chunks) == objs[k].as_raw_string(), k
    assert sp.read_packed(objdir, "0" * 40, FMT) is None             # in no pack
    assert sp.read_packed(objdir, objs["e"].id.decode(), FMT) is None  # base elsewhere: dulwich
    # the one-object cache used when taking a pack apart in order
    with sp._PackFile(str(objdir / "pack" / "pack-hand"), FMT) as pf:
        pf.cache = (-1, 0, bytearray())
        offs = sorted(off for _, off, _ in pf.idx.iterentries())
        got = {}
        for off in offs[:4]:
            t, content = pf.resolve(off)
            got[sp._sha(t, content)] = bytes(content)
        assert set(got) == {objs[k].id.decode() for k in "xyzw"}
        assert pf.resolve(offs[3])[1] == got[objs["w"].id.decode()]  # straight from the cache


def test_read_packed_damaged_entries(tmp_path):
    from dulwich.object_format import DEFAULT_OBJECT_FORMAT as FMT
    objdir = tmp_path / "objects"
    objs = hand_pack(objdir / "pack", FMT)
    with sp._PackFile(str(objdir / "pack" / "pack-hand"), FMT) as pf:
        off = pf.offset(objs["y"].sha().digest())
        kind, size, base, start = pf.header(off)
        assert (kind, base) == (3, None) and size == len(objs["y"].data)
        with pytest.raises(ValueError, match="longer than it says"):
            pf.inflate(start, size - 10)
        with pytest.raises(ValueError, match="cut short"):
            pf.inflate(start, size + 10)
        with pytest.raises(ValueError, match="unexpected entry"):
            pf.f = __import__("io").BytesIO(b"\x00" * 64)  # type 0 is no object
            pf.header(0)
    # a pack cut in the middle of an entry
    data = (objdir / "pack" / "pack-hand.pack").read_bytes()
    (objdir / "pack" / "pack-hand.pack").write_bytes(data[:len(data) // 3])
    with pytest.raises(ValueError, match="cut short"):
        b"".join(sp.read_packed(objdir, objs["y"].id.decode(), FMT))
    # a loop of deltas
    with sp._PackFile(str(objdir / "pack" / "pack-hand"), FMT) as pf:
        pf.header = lambda off: (6, 1, 12 if off == 34 else 34, 0)
        with pytest.raises(ValueError, match="loops"):
            pf.chain(12)
    # unreadable index: not handled here (dulwich decides)
    (objdir / "pack" / "pack-hand.idx").write_bytes(b"junk")
    assert sp.read_packed(objdir, objs["y"].id.decode(), FMT) is None


def test_engine_reads_packed_versions_leanly_and_falls_back(tmp_path):
    """Finding 3: restoring a packed version went through dulwich (~15x the file in memory).
    Here the oldest of a few versions of a 20 MB drawing is restored in a fresh process."""
    import sys
    import textwrap
    d = tmp_path / "big"
    d.mkdir()
    r = random.Random(3)
    data = noise(1, 20 * MB)
    (d / "model.3dm").write_bytes(data)
    pj.init(str(d), "Big")
    first = pj.commit(str(d), "v0")["id"]
    for i in range(3):
        data = edit(data, r)
        (d / "model.3dm").write_bytes(data)
        pj.commit(str(d), f"v{i + 1}")
    sp.compact(str(d))
    assert sp.loose_bytes(str(d)) == 0
    # VmHWM: the peak of this process alone (ru_maxrss can carry the parent's peak over exec)
    script = textwrap.dedent(f"""
        import os
        from arch_apps_mcp.versions import project

        def hwm():
            if not os.path.exists("/proc/self/status"):
                return 0
            for line in open("/proc/self/status"):
                if line.startswith("VmHWM"):
                    return int(line.split()[1]) // 1024
        start = hwm()
        project.restore({str(d)!r}, {first!r})
        print(start, hwm())
    """)
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    start_mb, peak_mb = map(int, out.stdout.split())
    if start_mb:  # Linux: measured
        assert peak_mb - start_mb < 3 * 20 + 20, (start_mb, peak_mb)
        assert peak_mb < 3 * 20 + 100, (start_mb, peak_mb)
    assert (d / "model.3dm").read_bytes() == bytes(noise(1, 20 * MB))
    pj.undo_last_operation(str(d))
    assert (d / "model.3dm").read_bytes() == bytes(data)


def test_engine_falls_back_to_dulwich_and_pack_open_errors(built, monkeypatch, tmp_path):
    d, expected = built
    sp.compact(str(d))
    monkeypatch.setattr(sp, "read_packed", lambda *a: None)  # e.g. a base in another pack
    check_versions(d, expected)
    monkeypatch.undo()
    from dulwich.object_format import DEFAULT_OBJECT_FORMAT as FMT
    (stem,) = [p.with_suffix("") for p in packs(d)]
    shutil.copy(str(stem) + ".idx", tmp_path / "lonely.idx")
    with pytest.raises(OSError):
        sp._PackFile(str(tmp_path / "lonely"), FMT)
