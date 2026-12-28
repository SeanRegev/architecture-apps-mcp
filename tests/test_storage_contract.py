"""Storage mission, black-box contract tests: compacting the history (storage_pack), thinning old
versions (storage_thin) and the tool wiring (server.py).

Written from the contracts only (the docstrings of storage_pack.py / storage_thin.py, storage.py,
project.py and server.py). The focus is DATA SAFETY: every version that is supposed to keep its
contents still comes back byte-exact, nothing outside .archgit is touched, and a version that was
thinned is refused with the plain CONTENT_THINNED message instead of producing broken files.

Time: thinning depends on how old versions are. The engine (project.py) dates versions with
time.time() and dates operations with datetime.now(); the `clock` fixture swaps those two clocks
inside project.py only while a version is being made, so the history looks months old. Planning and
thinning always run on the real clock.
"""
import datetime as real_dt
import hashlib
import json
import random
import sys
import time as real_time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp.tools import project as project_tools  # noqa: E402
from arch_apps_mcp.versions import pictures, project, storage, storage_pack, storage_thin, sync  # noqa: E402
from arch_apps_mcp.core import settings  # noqa: E402
from arch_apps_mcp.core.errors import BridgeError  # noqa: E402

GD = project.REPO_DIR
MiB = 1024 * 1024
AUTO_MESSAGE = "Before Claude's changes"
AUTO_AUTHOR = "Claude (automatic)"


# ================================================================== helpers

class Clock:
    """now=None -> the real clock; else a fixed unix time used by project.py."""

    def __init__(self):
        self.now = None

    def time(self):
        return self.now if self.now is not None else real_time.time()

    def time_ns(self):
        return int(self.now * 1e9) if self.now is not None else real_time.time_ns()


@pytest.fixture
def clock(monkeypatch):
    c = Clock()

    class FakeDateTime(real_dt.datetime):
        @classmethod
        def now(cls, tz=None):
            if c.now is None:
                return real_dt.datetime.now(tz)
            return real_dt.datetime.fromtimestamp(c.now, tz)

    monkeypatch.setattr(project, "time", types.SimpleNamespace(
        time=c.time, time_ns=c.time_ns, monotonic=real_time.monotonic, sleep=real_time.sleep))
    monkeypatch.setattr(project, "_dt", types.SimpleNamespace(
        datetime=FakeDateTime, timezone=real_dt.timezone, timedelta=real_dt.timedelta))
    return c


def at(day: real_dt.date, hour: int, minute: int = 0) -> float:
    """Unix time of a local date + time."""
    return real_dt.datetime.combine(day, real_dt.time(hour, minute)).timestamp()


def days_ago(n: int) -> real_dt.date:
    return real_dt.date.today() - real_dt.timedelta(days=n)


def disk_files(root) -> dict:
    """{relative path: bytes} of the project's own files (everything outside .archgit)."""
    root = Path(root)
    out = {}
    for f in root.rglob("*"):
        rel = f.relative_to(root)
        if f.is_file() and GD not in rel.parts:
            out[rel.as_posix()] = f.read_bytes()
    return out


def disk_state(root) -> dict:
    """Like disk_files but also with mtimes: to prove nothing was rewritten."""
    root = Path(root)
    out = {}
    for f in root.rglob("*"):
        rel = f.relative_to(root)
        if f.is_file() and GD not in rel.parts:
            out[rel.as_posix()] = (f.read_bytes(), f.stat().st_mtime_ns)
    return out


def repo_state(root) -> dict:
    """{path inside .archgit: sha256} (lock and cache.json left out: the cache of file hashes may
    be refreshed by any read)."""
    gd = Path(root) / GD
    out = {}
    for f in gd.rglob("*"):
        rel = f.relative_to(gd).as_posix()
        if f.is_file() and rel not in ("lock", "cache.json"):
            out[rel] = hashlib.sha256(f.read_bytes()).hexdigest()
    return out


def put_disk(root, files: dict) -> None:
    """Make the project folder hold exactly `files` (used to go back to the last version after a
    restore check, without going through the engine)."""
    root = Path(root)
    for rel in disk_files(root):
        (root / rel).unlink()
    for d in sorted((p for p in root.rglob("*") if p.is_dir() and GD not in p.relative_to(root).parts),
                    key=lambda p: len(p.parts), reverse=True):
        if not any(d.iterdir()):
            d.rmdir()
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)


def dir_bytes(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.exists() else 0


def objects_bytes(root) -> int:
    return dir_bytes(Path(root) / GD / "objects")


def blob_id(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def loose_path(root, sha: str) -> Path:
    return Path(root) / GD / "objects" / sha[:2] / sha[2:]


def oplog(root) -> list:
    text = (Path(root) / GD / "oplog.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def op_ref(root, n) -> bool:
    """Does refs/archgit/ops/<n> still exist (loose or packed ref)?"""
    gd = Path(root) / GD
    if (gd / "refs" / "archgit" / "ops" / str(n)).exists():
        return True
    packed = gd / "packed-refs"
    return packed.exists() and f" refs/archgit/ops/{n}\n" in packed.read_text() + "\n"


class Hist:
    """Builds a history and remembers the full contents of every version."""

    def __init__(self, root: Path, clock: Clock | None = None):
        self.root = root
        self.r = str(root)
        self.clock = clock
        self.files: dict[str, bytes] = {}
        self.v: dict[str, tuple[str, dict]] = {}   # name -> (full id, {file: bytes})

    def write(self, rel: str, data: bytes) -> None:
        self.files[rel] = data
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel).write_bytes(data)

    def delete(self, rel: str) -> None:
        self.files.pop(rel)
        (self.root / rel).unlink()

    def _when(self, when):
        if self.clock is not None:
            self.clock.now = when

    def commit(self, name: str, when=None, message: str = "", author: str = "") -> str:
        self._when(when)
        try:
            r = project.commit(self.r, message or name, author=author)
        finally:
            self._when(None)
        self.v[name] = (r["id"], dict(self.files))
        return r["id"]

    def do(self, when, fn, *a, **kw):
        """Run an engine operation at a given time."""
        self._when(when)
        try:
            return fn(self.r, *a, **kw)
        finally:
            self._when(None)

    def id(self, name: str) -> str:
        return self.v[name][0]

    def head_files(self) -> dict:
        return dict(self.files)


def assert_restores(h: Hist, names, head_files: dict) -> None:
    """Restore the whole project from each version: byte-exact, then back to the last version."""
    for name in names:
        cid, files = h.v[name]
        project.restore(h.r, cid)
        assert disk_files(h.root) == files, f"version {name} did not come back byte-exact"
        put_disk(h.root, head_files)
        assert project.status(h.r)["clean"], name


def history_view(r: str, branches=("main",)) -> dict:
    """Everything the user can see of the history (to compare before/after)."""
    return {
        "log": {b: project.log(r, limit=100000, ref=b) for b in branches},
        "branches": project.branches(r),
        "tags": project.tags(r),
        "stash": project.stash_list(r),
        "ops": project.operations(r, limit=100000),
    }


def new_project(tmp_path, name="proj") -> Path:
    root = tmp_path / name
    root.mkdir()
    project.init(str(root), "Test House")
    return root


# ================================================================== compact (storage_pack)

def build_similar_history(tmp_path) -> Hist:
    """20 versions of a 256 KB 'drawing' that changes a little each time, an option with 3
    versions, an approval and a put-aside change."""
    root = new_project(tmp_path)
    h = Hist(root)
    rng = random.Random(7)
    plan = bytearray(rng.randbytes(256 * 1024))
    h.write("details/door.dwg", rng.randbytes(20 * 1024))
    for i in range(20):
        off = (i * 9973) % (len(plan) - 64)
        plan[off:off + 64] = rng.randbytes(64)
        h.write("plan.dwg", bytes(plan))
        h.write("notes.txt", f"version {i}\n".encode())
        h.commit(f"v{i}")
        if i == 5:
            project.tag(h.r, "client approved")
        if i == 10:
            project.create_branch(h.r, "Option B")
            opt = bytearray(plan)
            for j in range(3):
                opt[1000 * j:1000 * j + 32] = rng.randbytes(32)
                h.write("plan.dwg", bytes(opt))
                h.write("option.txt", f"option B step {j}\n".encode())
                h.commit(f"b{j}")
            project.switch(h.r, "main")
            h.files = dict(h.v["v10"][1])
            assert disk_files(root) == h.files
    # something put aside before compacting
    (root / "notes.txt").write_bytes(b"draft, not saved yet\n")
    project.stash_save(h.r, "draft notes")
    assert disk_files(root) == h.files
    return h


def test_compact_every_version_restores_byte_exact(tmp_path):
    h = build_similar_history(tmp_path)
    head = h.head_files()
    storage_pack.compact(h.r)
    assert project.status(h.r)["clean"]
    assert_restores(h, list(h.v), head)


def test_compact_options_switch_byte_exact_and_back(tmp_path):
    h = build_similar_history(tmp_path)
    head = h.head_files()
    storage_pack.compact(h.r)
    project.switch(h.r, "Option B")
    assert disk_files(h.root) == h.v["b2"][1]
    project.switch(h.r, "main")
    assert disk_files(h.root) == head


def test_compact_put_aside_change_still_comes_back_byte_exact(tmp_path):
    h = build_similar_history(tmp_path)
    storage_pack.compact(h.r)
    out = project.stash_pop(h.r, 0)
    assert out["conflicts"] == [] and out["restored"] == ["notes.txt"]
    assert (h.root / "notes.txt").read_bytes() == b"draft, not saved yet\n"


def test_compact_leaves_history_log_and_compare_unchanged(tmp_path):
    h = build_similar_history(tmp_path)
    before = history_view(h.r, ("main", "Option B"))
    pairs = [("v0", "v19"), ("v3", "b2"), ("b0", "b1"), ("v10", "v11")]
    diffs = [project.diff(h.r, h.id(a), h.id(b)) for a, b in pairs]
    storage_pack.compact(h.r)
    assert history_view(h.r, ("main", "Option B")) == before
    assert [project.diff(h.r, h.id(a), h.id(b)) for a, b in pairs] == diffs
    assert project.diff(h.r, "HEAD") == {"old": h.id("v19")[:8], "new": "disk",
                                         "added": [], "changed": [], "deleted": []}
    assert project.status(h.r)["clean"]


def test_compact_shrinks_many_similar_versions(tmp_path):
    h = build_similar_history(tmp_path)
    measured_before = objects_bytes(h.r)
    loose_before = storage_pack.loose_bytes(h.r)
    assert loose_before > 0
    out = storage_pack.compact(h.r)
    measured_after = objects_bytes(h.r)
    assert set(out) >= {"before", "after", "packed", "kept_loose", "seconds"}
    json.dumps(out)  # JSON-safe
    assert measured_after < measured_before * 0.25, (measured_before, measured_after)
    assert abs(out["before"] - measured_before) <= measured_before * 0.05
    assert abs(out["after"] - measured_after) <= max(measured_after * 0.05, 4096)
    assert out["packed"] > 0
    assert out["kept_loose"] == []
    assert isinstance(out["seconds"], (int, float)) and out["seconds"] >= 0
    assert storage_pack.loose_bytes(h.r) < loose_before * 0.02


def test_compact_keeps_big_drawings_loose_and_reports_them(tmp_path):
    root = new_project(tmp_path)
    h = Hist(root)
    rng = random.Random(3)
    big1, big2 = rng.randbytes(MiB + MiB // 2), rng.randbytes(MiB + MiB // 2)
    h.write("model.3dm", big1)
    h.write("notes.txt", b"one")
    h.commit("first")
    h.write("model.3dm", big2)
    h.write("notes.txt", b"two")
    h.commit("second")
    out = storage_pack.compact(h.r, memory_mb=4)  # blobs above 1 MiB stay loose
    assert out["kept_loose"], out
    assert {e["file"] for e in out["kept_loose"]} == {"model.3dm"}
    assert sum(e["bytes"] for e in out["kept_loose"]) > 2 * MiB
    assert loose_path(root, blob_id(big1)).is_file() and loose_path(root, blob_id(big2)).is_file()
    assert storage_pack.loose_bytes(h.r) > 2 * MiB
    assert_restores(h, ["first", "second"], h.head_files())


def test_compact_twice_is_safe(tmp_path):
    h = build_similar_history(tmp_path)
    head = h.head_files()
    view = history_view(h.r, ("main", "Option B"))
    first = storage_pack.compact(h.r)
    second = storage_pack.compact(h.r)
    assert second["after"] <= first["after"] * 1.05 + 4096
    assert history_view(h.r, ("main", "Option B")) == view
    assert_restores(h, list(h.v), head)
    assert project.stash_pop(h.r, 0)["conflicts"] == []


def test_compact_after_new_versions_is_safe(tmp_path):
    h = build_similar_history(tmp_path)
    storage_pack.compact(h.r)
    rng = random.Random(11)
    plan = bytearray(h.files["plan.dwg"])
    for i in range(5):
        plan[5000 * i:5000 * i + 64] = rng.randbytes(64)
        h.write("plan.dwg", bytes(plan))
        h.write("later.txt", f"later {i}".encode())
        h.commit(f"later{i}")
    assert storage_pack.loose_bytes(h.r) > 0
    storage_pack.compact(h.r)
    assert storage_pack.loose_bytes(h.r) < 64 * 1024
    assert_restores(h, list(h.v), h.head_files())


def test_compact_changes_nothing_outside_archgit(tmp_path):
    h = build_similar_history(tmp_path)
    (h.root / "unsaved sketch.txt").write_bytes(b"not in any version")  # untracked work too
    before = disk_state(h.root)
    storage_pack.compact(h.r)
    assert disk_state(h.root) == before


def test_compact_refuses_while_another_operation_runs_and_loses_nothing(tmp_path, monkeypatch):
    h = build_similar_history(tmp_path)
    monkeypatch.setattr(project, "_LOCK_WAIT", 0.3)
    lock = h.root / GD / "lock"
    lock.write_text("12345 busy")
    before = repo_state(h.r)
    with pytest.raises(project.ProjectError):
        storage_pack.compact(h.r)
    assert storage_pack.maybe_compact(h.r, threshold_mb=0) is None
    assert repo_state(h.r) == before
    lock.unlink()
    assert_restores(h, ["v0", "v19", "b2"], h.head_files())


def test_compact_outside_a_project_is_a_plain_error(tmp_path):
    with pytest.raises(project.ProjectError):
        storage_pack.compact(str(tmp_path))


def test_maybe_compact_returns_none_under_the_threshold(tmp_path):
    h = build_similar_history(tmp_path)  # a few MB loose, far under 300 MB
    before = repo_state(h.r)
    assert storage_pack.maybe_compact(h.r) is None
    assert repo_state(h.r) == before


def test_maybe_compact_compacts_over_the_threshold(tmp_path):
    h = build_similar_history(tmp_path)
    head = h.head_files()
    before = objects_bytes(h.r)
    out = storage_pack.maybe_compact(h.r, threshold_mb=0)
    assert isinstance(out, dict) and out["packed"] > 0
    assert objects_bytes(h.r) < before
    assert_restores(h, ["v0", "v10", "v19", "b0", "b2"], head)


@pytest.mark.parametrize("where", ["not a project", "missing folder"])
def test_maybe_compact_never_raises(tmp_path, where):
    path = tmp_path if where == "not a project" else tmp_path / "nope" / "plan.dwg"
    assert storage_pack.maybe_compact(str(path), threshold_mb=0) is None


def test_maybe_compact_never_raises_and_loses_nothing_with_a_damaged_stray_object(tmp_path):
    h = build_similar_history(tmp_path)
    head = h.head_files()
    stray = h.root / GD / "objects" / "ab" / ("c" * 38)
    stray.parent.mkdir(exist_ok=True)
    stray.write_bytes(b"this is not a zlib git object")
    out = storage_pack.maybe_compact(h.r, threshold_mb=0)
    assert out is None or isinstance(out, dict)
    assert_restores(h, list(h.v), head)


# ================================================================== thin (storage_thin)

# Day/week rules apply per option: Option B's history is first, w1, w2, b1, so w2 is the newest
# version of week W on Option B and is kept (it's where the option started).
THINNED = {"w1", "d2", "auto50"}
KEPT = {"first", "w2", "w3", "b1", "s1", "s2", "d1", "d3", "r1", "r2", "auto3", "tip"}


def build_aged_history(tmp_path, clock) -> Hist:
    """A history spread over 200 days (default policy: keep all 14 days, daily to 90, weekly).

    main:  first (200 d) | week W: w1 Mon, w2 Tue, w3 Wed | auto50 (automatic, alone on its day)
           | day 45: s1 10:00 (base of a put-aside change), s2 14:00 | day 40: d1 09:00 (approved),
           d2 12:00, d3 15:00 | r1, r2 (5 d, same day) | auto3 (automatic, 3 d) | tip (1 d)
    Option B: from w2, one version b1 two weeks after W (its newest version).
    Contents: every version writes its own unique plan.dwg; details/door.dwg never changes (shared
    by all); d2 adds sheets/a1.pdf, d3 deletes it, tip adds the same bytes as sheets/a1_final.pdf;
    b1 keeps w2's notes.txt (shared between a thinned and a kept version)."""
    root = new_project(tmp_path)
    h = Hist(root, clock)
    rng = random.Random(42)

    def plan():
        h.write("plan.dwg", rng.randbytes(30 * 1024))

    w = days_ago(120)
    monday = w - real_dt.timedelta(days=w.weekday())
    week_day = lambda n: monday + real_dt.timedelta(days=n)  # noqa: E731

    h.write("details/door.dwg", rng.randbytes(8 * 1024))
    h.write("notes/aside.txt", b"aside v1\n")
    h.write("notes.txt", b"first\n")
    plan()
    h.commit("first", at(days_ago(200), 12))

    plan(); h.write("notes.txt", b"w1\n"); h.commit("w1", at(week_day(0), 10))  # noqa: E702
    plan(); h.write("notes.txt", b"w2\n"); h.commit("w2", at(week_day(1), 10))  # noqa: E702
    plan(); h.write("notes.txt", b"w3\n"); h.commit("w3", at(week_day(2), 10))  # noqa: E702

    # Option B from w2, its only version two ISO weeks later, then back to main
    h.do(at(week_day(2), 11), project.create_branch, "Option B", from_ref=h.id("w2"))
    h.files = dict(h.v["w2"][1])
    assert disk_files(root) == h.files
    plan()
    h.commit("b1", at(week_day(14), 12))
    h.do(at(week_day(14), 13), project.switch, "main")
    h.files = dict(h.v["w3"][1])
    assert disk_files(root) == h.files

    plan()
    h.commit("auto50", at(days_ago(50), 13), message=AUTO_MESSAGE, author=AUTO_AUTHOR)

    plan(); h.write("notes.txt", b"s1\n"); h.commit("s1", at(days_ago(45), 10))  # noqa: E702
    (root / "notes/aside.txt").write_bytes(b"aside v2 (draft)\n")
    h.do(at(days_ago(45), 10, 30), project.stash_save, "aside draft")
    assert disk_files(root) == h.files
    plan(); h.write("notes.txt", b"s2\n"); h.commit("s2", at(days_ago(45), 14))  # noqa: E702

    plan(); h.write("notes.txt", b"d1\n"); h.commit("d1", at(days_ago(40), 9))  # noqa: E702
    h.do(at(days_ago(40), 9, 30), project.tag, "client approved", ref=h.id("d1"))
    sheet = rng.randbytes(12 * 1024)
    plan(); h.write("notes.txt", b"d2\n"); h.write("sheets/a1.pdf", sheet)  # noqa: E702
    h.commit("d2", at(days_ago(40), 12))
    plan(); h.write("notes.txt", b"d3\n"); h.delete("sheets/a1.pdf")  # noqa: E702
    h.commit("d3", at(days_ago(40), 15))

    plan(); h.write("notes.txt", b"r1\n"); h.commit("r1", at(days_ago(5), 9))  # noqa: E702
    plan(); h.write("notes.txt", b"r2\n"); h.commit("r2", at(days_ago(5), 10))  # noqa: E702
    plan()
    h.commit("auto3", at(days_ago(3), 11), message=AUTO_MESSAGE, author=AUTO_AUTHOR)
    plan(); h.write("notes.txt", b"tip\n"); h.write("sheets/a1_final.pdf", sheet)  # noqa: E702
    h.commit("tip", at(days_ago(1), 10))
    assert set(h.v) == THINNED | KEPT
    return h


@pytest.fixture(params=["loose", "packed"])
def aged(request, tmp_path, clock):
    """The aged history, as loose objects or after compacting (thinning must work on both)."""
    h = build_aged_history(tmp_path, clock)
    if request.param == "packed":
        storage_pack.compact(h.r)
    return h


def thinned_names(h: Hist, ids) -> set:
    by_id = {cid: name for name, (cid, _) in h.v.items()}
    return {by_id.get(i, i) for i in ids}


def test_plan_thin_names_exactly_the_versions_the_policy_thins(aged):
    plan = storage_thin.plan_thin(aged.r)
    json.dumps(plan)
    assert set(plan) >= {"token", "policy", "keep", "thin", "frees_bytes", "snapshots_removed",
                         "summary"}
    assert plan["policy"] == storage_thin.DEFAULT_POLICY
    assert thinned_names(aged, [t["id"] for t in plan["thin"]]) == THINNED
    for t in plan["thin"]:
        name = thinned_names(aged, [t["id"]]).pop()
        assert t["short"] == t["id"][:8]
        log = {e["id"]: e for e in project.log(aged.r, limit=1000, ref=aged.id("tip"))}
        log.update({e["id"]: e for e in project.log(aged.r, limit=1000, ref="Option B")})
        assert t["message"] == log[t["id"]]["message"] and t["date"] == log[t["id"]]["date"], name
    assert plan["keep"] == len(KEPT)
    assert plan["frees_bytes"] > 0
    assert isinstance(plan["summary"], str) and plan["summary"].strip()


def test_plan_thin_changes_nothing_on_disk_or_in_the_history(aged):
    files = disk_state(aged.root)
    repo = repo_state(aged.r)
    view = history_view(aged.r, ("main", "Option B"))
    storage_thin.plan_thin(aged.r)
    assert disk_state(aged.root) == files
    after = repo_state(aged.r)
    # every file that was there is unchanged; a plan may at most remember itself outside objects/refs
    assert {k: after.get(k) for k in repo} == repo
    new = set(after) - set(repo)
    assert not [k for k in new if k.startswith(("objects/", "refs/")) or k == "packed-refs"], new
    assert history_view(aged.r, ("main", "Option B")) == view
    assert storage_thin.thinned(aged.r) == []
    assert_restores(aged, ["w1", "d2", "auto50"], aged.head_files())


def test_apply_thin_keeps_complete_contents_of_every_kept_version(aged):
    head = aged.head_files()
    plan = storage_thin.plan_thin(aged.r)
    out = storage_thin.apply_thin(aged.r, plan["token"])
    json.dumps(out)
    assert out["thinned"] == len(THINNED)
    assert project.status(aged.r)["clean"]
    assert disk_files(aged.root) == head
    # approvals, option tips, the first version, the recent ones, newest of day/week, stash base
    assert_restores(aged, sorted(KEPT), head)


def test_apply_thin_reports_thinned_versions_newest_first(aged):
    storage_thin.apply_thin(aged.r, storage_thin.plan_thin(aged.r)["token"])
    ids = storage_thin.thinned(aged.r)
    assert thinned_names(aged, ids) == THINNED and len(ids) == len(THINNED)
    assert all(len(i) == 40 for i in ids)
    log = {e["id"]: e for e in project.log(aged.r, limit=1000, ref=aged.id("tip"))}
    log.update({e["id"]: e for e in project.log(aged.r, limit=1000, ref="Option B")})
    dates = [real_dt.datetime.fromisoformat(log[i]["date"]) for i in ids]
    assert dates == sorted(dates, reverse=True)


def test_apply_thin_frees_space(aged):
    before = objects_bytes(aged.r)
    plan = storage_thin.plan_thin(aged.r)
    out = storage_thin.apply_thin(aged.r, plan["token"])
    assert out["freed_bytes"] > 0
    assert objects_bytes(aged.r) < before
    # 3 unique 30 KB random drawings were only needed by thinned versions (w1, d2, auto50)
    assert before - objects_bytes(aged.r) >= 2 * 30 * 1024


def test_thinned_version_keeps_its_record_in_the_history(aged):
    branches = ("main", "Option B")
    view = history_view(aged.r, branches)
    pairs = [("w1", "w2"), ("w1", "d2"), ("d2", "auto50"), ("w2", "b1"), ("d2", "tip")]
    diffs = [project.diff(aged.r, aged.id(a), aged.id(b)) for a, b in pairs]
    storage_thin.apply_thin(aged.r, storage_thin.plan_thin(aged.r)["token"])
    after = history_view(aged.r, branches)
    assert after["log"] == view["log"]          # same ids, messages, dates, authors, changed files
    assert after["branches"] == view["branches"] and after["tags"] == view["tags"]
    assert after["stash"] == view["stash"]
    assert [project.diff(aged.r, aged.id(a), aged.id(b)) for a, b in pairs] == diffs
    assert project.log(aged.r, limit=1, ref=aged.id("d2"))[0]["message"] == "d2"


@pytest.mark.parametrize("name", sorted(THINNED))
def test_restoring_a_thinned_version_is_refused_and_changes_nothing(aged, name):
    storage_thin.apply_thin(aged.r, storage_thin.plan_thin(aged.r)["token"])
    before = disk_state(aged.root)
    with pytest.raises(project.ProjectError) as e:
        project.restore(aged.r, aged.id(name))
    assert project.CONTENT_THINNED in str(e.value)
    assert disk_state(aged.root) == before
    assert project.status(aged.r)["clean"]
    assert project.stash_list(aged.r) and len(project.stash_list(aged.r)) == 1


def test_file_content_shared_with_a_kept_version_is_never_deleted(aged):
    head = aged.head_files()
    storage_thin.apply_thin(aged.r, storage_thin.plan_thin(aged.r)["token"])
    # w2 (thinned) and b1 (Option B's newest, kept) have the same notes.txt
    project.restore(aged.r, aged.id("w2"), files=["notes.txt"])
    assert (aged.root / "notes.txt").read_bytes() == b"w2\n"
    put_disk(aged.root, head)
    # the drawing that never changed is used by every version
    project.restore(aged.r, aged.id("w1"), files=["details/door.dwg"])
    assert disk_files(aged.root) == head
    # d2's sheet (thinned version) lives on in tip under another name
    project.restore(aged.r, aged.id("d2"), files=["sheets/a1.pdf"])
    assert (aged.root / "sheets/a1.pdf").read_bytes() == head["sheets/a1_final.pdf"]
    put_disk(aged.root, head)
    assert_restores(aged, ["tip", "b1"], head)


def test_put_aside_change_still_pops_byte_exact_after_thinning(aged):
    storage_thin.apply_thin(aged.r, storage_thin.plan_thin(aged.r)["token"])
    out = project.stash_pop(aged.r, 0)
    assert out == {"restored": ["notes/aside.txt"], "conflicts": []}
    assert (aged.root / "notes/aside.txt").read_bytes() == b"aside v2 (draft)\n"


def test_options_still_switch_byte_exact_after_thinning(aged):
    head = aged.head_files()
    storage_thin.apply_thin(aged.r, storage_thin.plan_thin(aged.r)["token"])
    project.switch(aged.r, "Option B")
    assert disk_files(aged.root) == aged.v["b1"][1]
    project.switch(aged.r, "main")
    assert disk_files(aged.root) == head


def test_thinning_is_in_the_operation_log_and_cant_be_undone(aged):
    head = aged.head_files()
    storage_thin.apply_thin(aged.r, storage_thin.plan_thin(aged.r)["token"])
    assert project.operations(aged.r, 1)[0]["op"] == "thin"
    with pytest.raises(project.ProjectError, match="too old to undo"):
        project.undo_last_operation(aged.r)
    assert disk_files(aged.root) == head
    assert thinned_names(aged, storage_thin.thinned(aged.r)) == THINNED


def test_old_undo_steps_expire_and_recent_ones_stay(aged):
    now = real_dt.datetime.now().astimezone()
    days = storage_thin.DEFAULT_POLICY["snapshot_days"]
    ops = [o for o in oplog(aged.r) if o.get("snapshot")]
    old = [o["n"] for o in ops if now - real_dt.datetime.fromisoformat(o["date"]) > real_dt.timedelta(days=days)]
    recent = [o["n"] for o in ops if o["n"] not in old]
    assert old and recent
    plan = storage_thin.plan_thin(aged.r)
    assert plan["snapshots_removed"] == len(old)
    out = storage_thin.apply_thin(aged.r, plan["token"])
    assert out["snapshots_removed"] == len(old)
    by_n = {o["n"]: o for o in oplog(aged.r)}
    for n in old:
        assert by_n[n].get("expired") is True, n
        assert not op_ref(aged.r, n), n
    for n in recent:
        assert not by_n[n].get("expired"), n
        assert op_ref(aged.r, n), n


def test_undo_after_thinning_works_for_new_steps_and_refuses_the_thin(aged):
    storage_thin.apply_thin(aged.r, storage_thin.plan_thin(aged.r)["token"])
    head = aged.head_files()
    (aged.root / "notes.txt").write_bytes(b"after thinning\n")
    project.commit(aged.r, "after thinning")
    out = project.undo_last_operation(aged.r)
    assert out["undone"]["op"] == "commit"
    assert (aged.root / "notes.txt").read_bytes() == b"after thinning\n"  # back to unsaved change
    assert project.log(aged.r, limit=1)[0]["id"] == aged.id("tip")
    with pytest.raises(project.ProjectError, match="too old to undo"):
        project.undo_last_operation(aged.r)
    put_disk(aged.root, head)
    assert project.status(aged.r)["clean"]


@pytest.mark.parametrize("change", ["new version", "new approval", "put aside", "new option"])
def test_token_is_refused_after_the_history_changed(aged, change):
    plan = storage_thin.plan_thin(aged.r)
    if change == "new version":
        (aged.root / "notes.txt").write_bytes(b"one more\n")
        project.commit(aged.r, "one more")
    elif change == "new approval":
        project.tag(aged.r, "permit set")
    elif change == "put aside":
        (aged.root / "notes.txt").write_bytes(b"half done\n")
        project.stash_save(aged.r, "half done")
    else:
        project.create_branch(aged.r, "Option C", switch=False)
    before = objects_bytes(aged.r)
    with pytest.raises(project.ProjectError):
        storage_thin.apply_thin(aged.r, plan["token"])
    assert storage_thin.thinned(aged.r) == []
    assert objects_bytes(aged.r) == before
    plan_d2 = aged.v["d2"][1]["plan.dwg"]
    project.restore(aged.r, aged.id("d2"), files=["plan.dwg"])
    assert (aged.root / "plan.dwg").read_bytes() == plan_d2


def test_token_cant_be_used_twice_or_made_up(aged):
    with pytest.raises(project.ProjectError):
        storage_thin.apply_thin(aged.r, "not-a-real-token")
    assert storage_thin.thinned(aged.r) == []
    token = storage_thin.plan_thin(aged.r)["token"]
    storage_thin.apply_thin(aged.r, token)
    with pytest.raises(project.ProjectError):
        storage_thin.apply_thin(aged.r, token)
    assert thinned_names(aged, storage_thin.thinned(aged.r)) == THINNED


def test_plan_thin_with_a_custom_policy(tmp_path, clock):
    h = build_aged_history(tmp_path, clock)
    policy = {"keep_all_days": 60, "daily_until_days": 90, "snapshot_days": 30}
    plan = storage_thin.plan_thin(h.r, policy)
    assert plan["policy"] == policy
    # d2 (40 d) and the automatic version (50 d) are now inside "keep everything"
    assert thinned_names(h, [t["id"] for t in plan["thin"]]) == {"w1"}  # w2: Option B's week
    storage_thin.apply_thin(h.r, plan["token"])
    assert thinned_names(h, storage_thin.thinned(h.r)) == {"w1"}
    assert_restores(h, ["d2", "auto50", "w3", "first"], h.head_files())


def test_plan_thin_with_a_weekly_only_policy_thins_more(tmp_path, clock):
    h = build_aged_history(tmp_path, clock)
    # nothing kept "all" or daily beyond 2 days: day 40 and day 45 fall under the weekly rule
    policy = {"keep_all_days": 2, "daily_until_days": 2, "snapshot_days": 30}
    plan = storage_thin.plan_thin(h.r, policy)
    thin = thinned_names(h, [t["id"] for t in plan["thin"]])
    # (auto3 is 3 days old: a recent undo step still holds its contents, so it stays complete;
    # w2 is the newest of its week on Option B)
    assert {"w1", "d2", "auto50"} <= thin
    assert not thin & {"first", "b1", "d1", "s1", "tip", "w3"}  # always-rules still hold
    storage_thin.apply_thin(h.r, plan["token"])
    assert_restores(h, ["first", "b1", "d1", "s1", "tip", "w3"], h.head_files())
    assert project.stash_pop(h.r, 0)["conflicts"] == []


def test_recent_project_has_nothing_to_thin(tmp_path):
    root = new_project(tmp_path)
    h = Hist(root)
    for i in range(3):
        h.write("plan.dwg", f"plan {i}".encode())
        h.commit(f"v{i}")
    plan = storage_thin.plan_thin(h.r)
    assert plan["thin"] == [] and plan["keep"] == 3
    storage_thin.apply_thin(h.r, plan["token"])
    assert storage_thin.thinned(h.r) == []
    assert_restores(h, ["v0", "v1", "v2"], h.head_files())


def test_thin_outside_a_project_is_a_plain_error(tmp_path):
    with pytest.raises(project.ProjectError):
        storage_thin.plan_thin(str(tmp_path))
    with pytest.raises(project.ProjectError):
        storage_thin.apply_thin(str(tmp_path), "x")


def test_compact_after_thinning_keeps_every_kept_version(tmp_path, clock):
    h = build_aged_history(tmp_path, clock)
    head = h.head_files()
    storage_thin.apply_thin(h.r, storage_thin.plan_thin(h.r)["token"])
    storage_pack.compact(h.r)
    assert_restores(h, sorted(KEPT), head)
    with pytest.raises(project.ProjectError) as e:
        project.restore(h.r, h.id("d2"))
    assert project.CONTENT_THINNED in str(e.value)
    assert project.stash_pop(h.r, 0)["conflicts"] == []


# ================================================================== the tools (storage faked)

@pytest.fixture
def wiring(tmp_path, monkeypatch):
    """storage functions replaced by recorders; apps and pictures never touched."""
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_READ_ONLY", raising=False)
    calls: list[tuple] = []

    def rec(name, result):
        def f(*a, **kw):
            calls.append((name, a, kw))
            return result
        return f

    monkeypatch.setattr(storage_thin, "plan_thin", rec("plan_thin", {"token": "T1", "thin": []}))
    monkeypatch.setattr(storage_thin, "apply_thin", rec("apply_thin", {"thinned": 2, "freed_bytes": 9,
                                                                       "snapshots_removed": 1}))
    monkeypatch.setattr(storage_pack, "compact", rec("compact", {"before": 10, "after": 5, "packed": 3,
                                                                 "kept_loose": [], "seconds": 0.1}))
    monkeypatch.setattr(storage_pack, "maybe_compact", rec("maybe_compact", None))
    monkeypatch.setattr(storage, "usage", rec("usage", {"history_bytes": 123}))
    monkeypatch.setattr(sync, "save_documents", lambda root, files=None: {"saved": [], "failed": [], "skipped": []})
    monkeypatch.setattr(sync, "unsaved_documents", lambda root, files=None: [])
    monkeypatch.setattr(sync, "reload_documents", lambda root, files: {"reloaded": [], "closed": [], "failed": [], "skipped": []})
    monkeypatch.setattr(pictures, "capture_for_version", lambda root, cid, files: {"pictures": [], "skipped": []})
    return calls


def test_tool_tidy_needs_the_token(wiring, tmp_path):
    for token in ("", "  "):
        with pytest.raises(BridgeError, match="tidy needs version"):
            project_tools.project_versions(str(tmp_path), "tidy", version=token)
    assert wiring == []


def test_tool_plan_tidy_only_plans(wiring, tmp_path):
    out = project_tools.project_versions(str(tmp_path), "plan_tidy")
    assert out == {"token": "T1", "thin": []}
    assert wiring == [("plan_thin", (str(tmp_path),), {})]


def test_tool_tidy_thins_with_the_token_then_compacts(wiring, tmp_path):
    out = project_tools.project_versions(str(tmp_path), "tidy", version="T1")
    assert [c[0] for c in wiring] == ["apply_thin", "compact"]
    assert wiring[0][1] == (str(tmp_path), "T1")
    assert wiring[1][1][0] == str(tmp_path)
    assert out["thinned"] == 2 and out["freed_bytes"] == 9
    assert out["compacted"]["packed"] == 3


def test_tool_tidy_does_not_compact_when_thinning_fails(wiring, tmp_path, monkeypatch):
    def stale(*a, **kw):
        raise project.ProjectError("The history changed since the plan: plan again.")

    monkeypatch.setattr(storage_thin, "apply_thin", stale)
    with pytest.raises(project.ProjectError, match="plan again"):
        project_tools.project_versions(str(tmp_path), "tidy", version="old")
    assert [c[0] for c in wiring] == []


@pytest.mark.parametrize("action, version", [("plan_tidy", ""), ("tidy", "T1")])
def test_tool_tidy_and_plan_tidy_blocked_in_read_only_mode(wiring, tmp_path, monkeypatch, action, version):
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError, match="read-only"):
        project_tools.project_versions(str(tmp_path), action, version=version)
    assert wiring == []


def test_tool_history_storage_returns_the_overview(wiring, tmp_path):
    assert project_tools.project_history(str(tmp_path), show="storage") == {"storage": {"history_bytes": 123}}
    assert wiring == [("usage", (str(tmp_path),), {})]


def test_tool_history_storage_on_a_real_project(tmp_path, monkeypatch):
    """The overview must not fail even when the storage parts can't answer (falls back)."""
    root = new_project(tmp_path)
    h = Hist(root)
    h.write("plan.dwg", b"x" * 5000)
    h.commit("one")
    h.write("plan.dwg", b"y" * 6000)
    h.commit("two")
    out = project_tools.project_history(str(root), show="storage")["storage"]
    assert set(out) >= {"project", "history_bytes", "loose_bytes", "packed_bytes", "pictures_bytes",
                        "files_bytes", "versions", "thinned_versions", "tip"}
    assert out["project"] == "Test House" and out["versions"] == 2
    assert out["files_bytes"] == 6000 and out["history_bytes"] > 0
    assert out["packed_bytes"] == 0 and out["thinned_versions"] == 0
    json.dumps(out)


def test_tool_save_never_fails_because_of_maybe_compact(wiring, tmp_path, monkeypatch):
    root = new_project(tmp_path)
    (root / "plan.dwg").write_bytes(b"plan")

    def boom(*a, **kw):
        raise RuntimeError("disk full while packing")

    monkeypatch.setattr(storage_pack, "maybe_compact", boom)
    out = project_tools.project_save(str(root), "first plan")
    assert out["message"] == "first plan" and "compacted" not in out
    assert project.log(str(root), limit=5)[0]["message"] == "first plan"
    assert project.status(str(root))["clean"]


def test_tool_save_calls_maybe_compact_after_saving_and_reports_it(wiring, tmp_path, monkeypatch):
    root = new_project(tmp_path)
    (root / "plan.dwg").write_bytes(b"plan")
    seen = {}

    def compacted(path, *a, **kw):
        seen["path"] = path
        seen["saved"] = project.log(str(root), limit=1)[0]["message"]  # version already saved
        return {"before": 10, "after": 5, "packed": 3, "kept_loose": [], "seconds": 0.0}

    monkeypatch.setattr(storage_pack, "maybe_compact", compacted)
    out = project_tools.project_save(str(root), "first plan")
    assert seen == {"path": str(root), "saved": "first plan"}
    assert out["compacted"]["packed"] == 3


def test_tool_save_without_compaction_has_no_compacted_key(wiring, tmp_path):
    root = new_project(tmp_path)
    (root / "plan.dwg").write_bytes(b"plan")
    out = project_tools.project_save(str(root), "first plan")
    assert "compacted" not in out
    assert [c[0] for c in wiring] == ["maybe_compact"]


def test_tool_save_with_the_real_maybe_compact_never_fails(tmp_path, monkeypatch):
    """Whatever state storage_pack is in (even unfinished), saving a version works."""
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.delenv("ARCH_APPS_READ_ONLY", raising=False)
    monkeypatch.setattr(sync, "save_documents", lambda root, files=None: {"saved": [], "failed": [], "skipped": []})
    monkeypatch.setattr(pictures, "capture_for_version", lambda root, cid, files: {"pictures": [], "skipped": []})
    root = new_project(tmp_path)
    (root / "plan.dwg").write_bytes(b"plan")
    out = project_tools.project_save(str(root), "first plan")
    assert out["message"] == "first plan"
    assert project.status(str(root))["clean"]
