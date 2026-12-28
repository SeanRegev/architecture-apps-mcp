"""Storage benchmark for project version control ("git for architects").

How much disk does a long history of real drawings take in a project's hidden .archgit folder,
how long do saving / compacting / thinning / going back take, how much memory do they need, and
does every kept version still come back byte for byte after compacting and thinning?

Three scenarios, each a real project folder driven through the ENGINE API (project.init, commit,
create_branch, switch, tag; automatic versions = commit(message="Before Claude's changes",
author="Claude (automatic)")), with commit dates spread over a simulated 6 months that end now:

  rhino  3 real Rhino models (largest V4/V5 samples), 120 versions of small realistic edits made
         with rhino3dm (move / add / delete / rename objects, change and add layers), 2 options,
         3 approvals, ~30% automatic versions.
  dwg    the real AutoCAD DWGs. There is no DWG writer here, so successive saves are MODELLED:
         a drawing either becomes the next related real file of its family (a big revision) or
         gets byte-level small edits (a few rewritten pages + a header change, sometimes growth).
         Real AutoCAD rewrites more of the file on save (compressed sections, handles), so the
         DWG numbers are an APPROXIMATION, probably optimistic for delta packing.
  big    one synthetic 300 MB file (half random, half record-like, deterministic) with 20
         versions of small edits (overwrites + insertions), to measure memory and time.

For every scenario: .archgit size (a) with the engine today, (b) after storage_pack.compact,
(c) after storage_thin.apply_thin(plan_thin()) + compact; time and peak RSS for commit, compact,
thin and for restoring the oldest kept version (each step runs in its own subprocess, so the RSS
is clean: VmHWM of that process from /proc/self/status); and correctness: every
version is read back through the engine and compared with the bytes that were on disk when it was
saved (hashes recorded independently of the engine). Thinned versions must be refused with the
engine's plain message and must not be protected ones (first version, option tips, approvals,
the last keep_all_days days).

While storage_pack / storage_thin are still stubs (NotImplementedError) their columns say
"pending".

Run (from the repo root):
  /root/.local/bin/uv run --no-cache --no-project --with ./server --with rhino3dm \
      python tools/storage_benchmark.py [--scenarios rhino,dwg,big] [--quick]

Sample files: --rhino-dir (default /tmp/cad/on/example_files), --dwg-dir (/tmp/cad/kb/Matrix).
Output: Markdown table to stdout and to tools/storage_benchmark_results.md (--out).
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import platform
import random
import resource
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
# Always benchmark the engine in this checkout (ARCHBENCH_SRC overrides, to try the script).
SRC = Path(os.environ.get("ARCHBENCH_SRC") or REPO / "server" / "src")
sys.path.insert(0, str(SRC))

AUTO_MSG = "Before Claude's changes"
AUTO_AUTHOR = "Claude (automatic)"
DAY = 86400
MB = 1024 * 1024


# =================================================================== child side (one step)

def _maxrss_kb() -> int:
    """Peak RSS of this process in KiB. On Linux ru_maxrss survives fork+exec (the kernel keeps
    the parent's high-water mark in the signal struct), so a child of a big driver would report
    the driver's peak; VmHWM belongs to the process's own memory map and starts fresh at exec."""
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                return int(line.split()[1])
    except OSError:
        pass
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # KiB on Linux (macOS: bytes)


def _fake_clock(project, at: float) -> None:
    """Make the engine stamp commits, tags and the operation log at `at` (epoch seconds).
    project.py reads the clock through `time.time()` (commit/tag times) and `_now_iso()`
    (operation log, put-aside names); everything else in time (monotonic, sleep, time_ns for
    the racy-file cache and approval order) stays real."""
    import time as real_time

    class _Clock:
        def __getattr__(self, name):
            return getattr(real_time, name)

        @staticmethod
        def time():
            return float(at)

    project.time = _Clock()
    project._now_iso = lambda: _dt.datetime.fromtimestamp(at).astimezone().isoformat(
        timespec="seconds")


def _sha1_file(p: Path) -> str:
    h = hashlib.sha1()
    with open(p, "rb") as f:
        while chunk := f.read(MB):
            h.update(chunk)
    return h.hexdigest()


def _child_main() -> None:
    req = json.loads(sys.stdin.read())
    out: dict = {}
    t0 = time.perf_counter()
    try:
        out = _child_op(req)
    except NotImplementedError:
        out = {"pending": True}
    except Exception as e:  # noqa: BLE001 - reported to the driver
        out = {"error": f"{type(e).__name__}: {e}", "traceback": traceback.format_exc()}
    out.setdefault("seconds", time.perf_counter() - t0)
    out["maxrss_kb"] = _maxrss_kb()
    sys.stdout.write("\n@@RESULT " + json.dumps(out) + "\n")


def _child_op(req: dict) -> dict:
    from arch_apps_mcp.versions import project
    op = req["op"]
    if req.get("at"):
        _fake_clock(project, req["at"])
    if op == "baseline":
        from arch_apps_mcp.versions import storage_pack, storage_thin  # noqa: F401
        return {}
    if op == "call":
        fn = getattr(project, req["fn"])
        t0 = time.perf_counter()
        res = fn(**req["args"])
        return {"result": res, "seconds": time.perf_counter() - t0}
    if op == "compact":
        from arch_apps_mcp.versions import storage_pack
        t0 = time.perf_counter()
        res = storage_pack.compact(req["root"], **req.get("kw", {}))
        return {"result": res, "seconds": time.perf_counter() - t0}
    if op == "thin":
        from arch_apps_mcp.versions import storage_thin
        t0 = time.perf_counter()
        plan = storage_thin.plan_thin(req["root"])
        t1 = time.perf_counter()
        res = storage_thin.apply_thin(req["root"], plan["token"])
        t2 = time.perf_counter()
        small_plan = {k: v for k, v in plan.items() if k != "thin"}
        small_plan["thin_count"] = len(plan.get("thin", []))
        return {"plan": small_plan, "result": res, "seconds": t2 - t0,
                "plan_seconds": t1 - t0, "apply_seconds": t2 - t1}
    if op == "thinned":
        from arch_apps_mcp.versions import storage_thin
        return {"result": storage_thin.thinned(req["root"])}
    if op == "restore":
        root = Path(req["root"])
        t0 = time.perf_counter()
        res = project.restore(str(root), req["ref"])
        secs = time.perf_counter() - t0
        rss = _maxrss_kb()  # before hashing the files for the check
        disk = {}
        for rel in req["expect"]:
            p = root / rel
            disk[rel] = _sha1_file(p) if p.exists() else None
        return {"result": res, "seconds": secs, "restore_rss_kb": rss, "disk": disk}
    if op == "verify":
        return _verify(req)
    if op == "loose":
        from arch_apps_mcp.versions import storage_pack
        return {"result": storage_pack.loose_bytes(req["root"])}
    raise ValueError(f"unknown op {op}")


def _verify(req: dict) -> dict:
    """Read every recorded version back through the engine and compare with the recorded bytes."""
    from arch_apps_mcp.versions import project
    expected: dict = json.loads(Path(req["expected"]).read_text())
    protected = set(req.get("protected", []))
    thinned_list = req.get("thinned")
    failures: list[str] = []
    ok = thinned = 0
    refused: list[str] = []
    t0 = time.perf_counter()
    with project._open(req["root"]) as p:
        for cid, files in expected.items():
            try:
                tree_files = p.commit_files(cid.encode())
            except Exception as e:  # noqa: BLE001
                failures.append(f"{cid[:8]}: version record unreadable ({type(e).__name__}: {e})")
                continue
            if set(tree_files) != set(files):
                failures.append(f"{cid[:8]}: file list differs from what was saved")
                continue
            version_thinned = False
            bad = []
            for rel, want in files.items():
                blob = tree_files[rel]
                h = hashlib.sha1()  # content hash, compared with the one recorded at save time
                n = 0
                try:
                    for data in p._blob_chunks(blob):
                        h.update(data)
                        n += len(data)
                except project.ProjectError as e:
                    if str(e) == project.CONTENT_THINNED:
                        version_thinned = True
                        continue
                    bad.append(f"{rel}: ProjectError {e}")
                    continue
                except Exception as e:  # noqa: BLE001
                    bad.append(f"{rel}: {type(e).__name__}: {e}")
                    continue
                if h.hexdigest() != want:
                    bad.append(f"{rel}: content differs ({n} bytes read)")
            if bad:
                failures.append(f"{cid[:8]}: " + "; ".join(bad))
            elif version_thinned:
                thinned += 1
                refused.append(cid)
                if cid in protected:
                    failures.append(f"{cid[:8]}: PROTECTED version was thinned")
                if thinned_list is not None and cid not in thinned_list:
                    failures.append(f"{cid[:8]}: contents missing but not listed by thinned()")
            else:
                ok += 1
                if thinned_list is not None and cid in thinned_list and cid in protected:
                    failures.append(f"{cid[:8]}: PROTECTED version listed by thinned()")
        # refusal through the public API for one thinned version
        if refused:
            try:
                project.diff(req["root"], refused[0])  # record still there (file level)
            except Exception as e:  # noqa: BLE001
                failures.append(f"{refused[0][:8]}: record of thinned version unreadable: {e}")
        # history still complete
        try:
            n_log = 0
            seen = set()
            for name in p.branches_map():
                for entry in p.repo.get_walker(include=[p.resolve(name)]):
                    seen.add(entry.commit.id.decode())
            n_log = len(seen & set(expected))
            if n_log != len(expected):
                failures.append(f"history lists {n_log} of {len(expected)} versions")
        except Exception as e:  # noqa: BLE001
            failures.append(f"history walk failed: {type(e).__name__}: {e}")
    return {"ok": ok, "thinned": thinned, "failures": failures,
            "seconds": time.perf_counter() - t0}


# =================================================================== driver side

class Runner:
    """Runs one engine step in a fresh subprocess; collects time and peak RSS."""

    def __init__(self, log):
        self.log = log

    def run(self, req: dict, timeout: int = 7200) -> dict:
        proc = subprocess.run([sys.executable, str(Path(__file__).resolve()), "_child"],
                              input=json.dumps(req), capture_output=True, text=True,
                              timeout=timeout)
        line = [x for x in proc.stdout.splitlines() if x.startswith("@@RESULT ")]
        if not line:
            raise RuntimeError(f"child failed ({req['op']}): rc={proc.returncode}\n"
                               f"{proc.stdout[-2000:]}\n{proc.stderr[-4000:]}")
        res = json.loads(line[-1][len("@@RESULT "):])
        if "error" in res and req["op"] not in ("verify",):
            self.log(f"   ! {req['op']} {req.get('fn', '')}: {res['error']}")
        return res

    def call(self, fn: str, at: float | None = None, **args) -> dict:
        res = self.run({"op": "call", "fn": fn, "args": args, "at": at})
        if "error" in res:
            raise RuntimeError(f"{fn} failed: {res['error']}\n{res.get('traceback', '')}")
        return res


def dir_size(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.is_dir() else 0


def obj_counts(gd: Path) -> tuple[int, int]:
    objs = gd / "objects"
    loose = sum(1 for d in objs.iterdir() if len(d.name) == 2 for _ in d.iterdir()) \
        if objs.is_dir() else 0
    packs = len(list((objs / "pack").glob("*.pack"))) if (objs / "pack").is_dir() else 0
    return loose, packs


def fmt_mb(n: float | None) -> str:
    if n is None:
        return "-"
    return f"{n / 1e6:,.1f} MB" if n < 1e10 else f"{n / 1e9:,.2f} GB"


def fmt_s(s: float | None) -> str:
    if s is None:
        return "-"
    return f"{s:.2f} s" if s < 100 else f"{s / 60:.1f} min"


def fmt_rss(kb: int | None) -> str:
    return "-" if kb is None else f"{kb / 1024:,.0f} MB"


def timeline(n: int, seed: int, days: int = 182, end: float | None = None) -> list[float]:
    """n increasing working-hour timestamps over the last `days` days (busier near the end)."""
    rnd = random.Random(seed)
    end = end or (time.time() - 2 * 3600)
    start = end - days * DAY
    weekdays = []
    d = _dt.datetime.fromtimestamp(start).replace(hour=0, minute=0, second=0, microsecond=0)
    while d.timestamp() < end:
        if d.weekday() < 5:
            weekdays.append(d)
        d += _dt.timedelta(days=1)
    weights = [1.0 + 1.5 * i / len(weekdays) for i in range(len(weekdays))]
    picks = sorted(rnd.choices(range(len(weekdays)), weights=weights, k=n))
    out = []
    for i in picks:
        t = weekdays[i].timestamp() + rnd.uniform(9 * 3600, 19 * 3600)
        out.append(min(t, end))
    out.sort()
    for i in range(1, n):  # strictly increasing, at least 2 minutes apart
        out[i] = max(out[i], out[i - 1] + 120)
    shift = max(0.0, out[-1] - end)
    return [t - shift for t in out]


class Scenario:
    """Shared driving logic: commits through the engine, records the expected bytes."""

    name = ""
    title = ""

    def __init__(self, work: Path, runner: Runner, log, args):
        self.work = work
        self.root = work / self.name
        self.runner = runner
        self.log = log
        self.args = args
        self.expected: dict[str, dict[str, str]] = {}  # commit id -> {file: sha1 of content}
        self.dates: dict[str, float] = {}
        self.commit_stats: list[dict] = []
        self.first: str | None = None
        self.tags: list[str] = []
        self.branch_tips: dict[str, str] = {}
        self.raw_distinct: dict[str, int] = {}  # content sha -> size (all distinct contents)
        self.n_auto = 0
        self.other_ops: list[dict] = []

    # ---- helpers
    def files_now(self) -> dict[str, str]:
        out = {}
        for p in sorted(self.root.rglob("*")):
            if p.is_file() and ".archgit" not in p.relative_to(self.root).parts:
                rel = p.relative_to(self.root).as_posix()
                sha = _sha1_file(p)
                out[rel] = sha
                self.raw_distinct.setdefault(sha, p.stat().st_size)
        return out

    def commit(self, at: float, message: str, auto: bool = False) -> str:
        args = {"path": str(self.root), "message": AUTO_MSG if auto else message}
        if auto:
            args["author"] = AUTO_AUTHOR
            self.n_auto += 1
        res = self.runner.call("commit", at=at, **args)
        cid = res["result"]["id"]
        self.expected[cid] = self.files_now()
        self.dates[cid] = at
        if self.first is None:
            self.first = cid
        self.branch_tips[res["result"]["branch"]] = cid
        self.commit_stats.append({"seconds": res["seconds"], "rss": res["maxrss_kb"]})
        return cid

    def op(self, fn: str, at: float, **args) -> dict:
        res = self.runner.call(fn, at=at, path=str(self.root), **args)
        self.other_ops.append({"fn": fn, "seconds": res["seconds"], "rss": res["maxrss_kb"]})
        return res["result"]

    def tag(self, at: float, name: str) -> None:
        res = self.op("tag", at, name=name)
        self.tags.append(res["id"])

    def setup_dir(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True)

    def build(self) -> None:
        raise NotImplementedError

    def protected(self, keep_all_days: int = 14) -> list[str]:
        now = time.time()
        out = set(self.tags) | set(self.branch_tips.values())
        if self.first:
            out.add(self.first)
        out |= {c for c, t in self.dates.items() if now - t < keep_all_days * DAY - 3600}
        return sorted(out)


# ------------------------------------------------------------------ scenario a: Rhino

LAYER_NAMES = ["A-WALL", "A-GLAZ", "S-COLS", "A-FURN", "L-PLNT", "A-ROOF", "A-STRS", "A-DOOR"]
THINGS = ["column", "wall segment", "stair landing", "window opening", "roof beam", "bench",
          "planter", "door frame", "facade fin", "skylight"]
DIRS = [("east", (1, 0, 0)), ("west", (-1, 0, 0)), ("north", (0, 1, 0)), ("south", (0, -1, 0)),
        ("up", (0, 0, 1))]


class RhinoScenario(Scenario):
    name = "rhino"
    title = "Rhino (3 real .3dm, 120 versions, 6 months)"

    def pick_models(self) -> list[Path]:
        base = Path(self.args.rhino_dir)
        cands = sorted([p for v in ("V4", "V5") for p in (base / v).glob("*.3dm")],
                       key=lambda p: -p.stat().st_size)
        return cands[:3]

    def edit(self, rel: str, rnd: random.Random, i: int) -> str:
        import rhino3dm as r3
        path = self.root / rel
        model = r3.File3dm.Read(str(path))
        if model is None:
            raise RuntimeError(f"rhino3dm can't read {path}")
        descs = []
        for _ in range(rnd.choice([1, 1, 2, 3])):
            objs = list(model.Objects)
            ours = [o for o in objs if (o.Attributes.Name or "").startswith("bench-")]
            kind = rnd.choices(["move", "add", "delete", "rename", "layer", "newlayer"],
                               weights=[35, 25, 10, 10, 10, 10])[0]
            if kind == "delete" and not ours:
                kind = "move"
            if kind in ("move", "rename", "layer") and not objs:
                kind = "add"
            nlayers = len(model.Layers)
            if kind == "move":
                o = rnd.choice(objs)
                dname, v = rnd.choice(DIRS)
                d = rnd.choice([10, 25, 50, 100, 150, 300, 600])
                o.Geometry.Translate(r3.Vector3d(v[0] * d, v[1] * d, v[2] * d))
                lname = model.Layers[o.Attributes.LayerIndex].Name if \
                    0 <= o.Attributes.LayerIndex < nlayers else "geometry"
                descs.append(f"moved {o.Attributes.Name or lname} {d} mm {dname}")
            elif kind == "add":
                x, y = rnd.uniform(-5000, 5000), rnd.uniform(-5000, 5000)
                w, h = rnd.uniform(100, 600), rnd.uniform(500, 3000)
                thing = rnd.choice(THINGS)
                if rnd.random() < 0.7:
                    bb = r3.BoundingBox(r3.Point3d(x, y, 0), r3.Point3d(x + w, y + w, h))
                    gid = model.Objects.AddBrep(r3.Brep.CreateFromBox(r3.Box(bb)))
                else:
                    gid = model.Objects.AddCurve(r3.Circle(r3.Point3d(x, y, 0), w).ToNurbsCurve())
                o = model.Objects.FindId(gid) if hasattr(model.Objects, "FindId") else None
                if o is not None:
                    o.Attributes.Name = f"bench-{i}-{thing}"
                    if nlayers:
                        o.Attributes.LayerIndex = rnd.randrange(nlayers)
                descs.append(f"added {thing}")
            elif kind == "delete":
                o = rnd.choice(ours)
                model.Objects.Delete(o.Attributes.Id)
                descs.append(f"removed {o.Attributes.Name.split('-', 2)[-1]}")
            elif kind == "rename":
                o = rnd.choice(objs)
                o.Attributes.Name = f"{rnd.choice(THINGS).upper().replace(' ', '_')}-{i:03d}"
                descs.append("renamed objects for the schedule")
            elif kind == "layer" and nlayers > 1:
                k = rnd.randint(1, min(3, len(objs)))
                tgt = rnd.randrange(nlayers)
                for o in rnd.sample(objs, k):
                    o.Attributes.LayerIndex = tgt
                descs.append(f"moved {k} object(s) to layer {model.Layers[tgt].Name}")
            else:
                if rnd.random() < 0.5 or not nlayers:
                    lay = r3.Layer()
                    lay.Name = f"{rnd.choice(LAYER_NAMES)}-{i:03d}"
                    model.Layers.Add(lay)
                    descs.append(f"new layer {lay.Name}")
                else:
                    j = rnd.randrange(nlayers)
                    model.Layers[j].Name = f"{rnd.choice(LAYER_NAMES)}-{i:03d}"
                    descs.append(f"renamed layer to {model.Layers[j].Name}")
        if not model.Write(str(path), 7):
            raise RuntimeError(f"rhino3dm couldn't write {path}")
        return f"{Path(rel).stem}: " + "; ".join(descs)

    def build(self) -> None:
        self.setup_dir()
        n = self.args.rhino_versions
        rnd = random.Random(2026)
        models = self.pick_models()
        (self.root / "Models").mkdir()
        for m in models:
            shutil.copy(m, self.root / "Models" / m.name)
        rels = [f"Models/{m.name}" for m in models]
        self.log(f"   models: {', '.join(f'{m.name} ({fmt_mb(m.stat().st_size)})' for m in models)}")
        times = timeline(n + 10, seed=7)
        ti = iter(times)
        self.runner.call("init", folder=str(self.root), name="Rhino benchmark house")
        self.commit(next(ti), "First version: models from the client brief")
        # where the options and approvals happen (scaled to n)
        b1, b1_end = int(n * 0.33), int(n * 0.43)
        b2, b2_end = int(n * 0.58), int(n * 0.66)
        tags = {int(n * 0.25): "Concept approved by client",
                int(n * 0.75): "Planning submission",
                int(n * 0.95): "Client sign-off design development"}
        branch = "main"
        for i in range(1, n):
            if i == b1:
                self.op("create_branch", next(ti), name="Option B curved roof")
                branch = "Option B curved roof"
            elif i == b2:
                self.op("create_branch", next(ti), name="Option C timber frame")
                branch = "Option C timber frame"
            elif i in (b1_end, b2_end) and branch != "main":
                self.op("switch", next(ti), name="main")
                branch = "main"
            k = 2 if rnd.random() < 0.3 else 1
            msgs = [self.edit(rel, rnd, i) for rel in rnd.sample(rels, k)]
            auto = rnd.random() < 0.30
            self.commit(next(ti), " / ".join(msgs)[:200], auto=auto)
            if i in tags:
                self.tag(next(ti), tags[i])
            if i % 20 == 0:
                self.log(f"   {i}/{n} versions")
        if branch != "main":
            self.op("switch", next(ti), name="main")


# ------------------------------------------------------------------ scenario b: DWG

class DwgScenario(Scenario):
    name = "dwg"
    title = "DWG (real AutoCAD 2018 files, modelled saves - approximation)"

    def families(self) -> dict[str, list[Path]]:
        base = Path(self.args.dwg_dir)
        fams: dict[str, list[Path]] = {}
        for p in sorted(base.rglob("*")):
            if p.is_file() and p.suffix.lower() == ".dwg":
                fams.setdefault(p.parent.name, []).append(p)
        for k in fams:
            fams[k].sort(key=lambda p: p.stat().st_size)  # a drawing grows over time
        return fams

    @staticmethod
    def small_edit(data: bytes, rnd: random.Random) -> bytes:
        """Model an AutoCAD save after a small edit: 1-3 rewritten ~page-sized regions, a header
        change (save time / counters), sometimes the drawing grows a little."""
        b = bytearray(data)
        n = len(b)
        for _ in range(rnd.randint(1, 3)):
            size = min(rnd.choice([256, 512, 1024, 2048, 4096, 8192]), max(16, n // 8))
            off = rnd.randrange(0x100, max(0x101, n - size))
            b[off:off + size] = rnd.randbytes(size)
        hoff = 0x20 + rnd.randrange(0, 0x40)
        b[hoff:hoff + 8] = rnd.randbytes(8)
        if rnd.random() < 0.3:
            grow = rnd.randint(1024, 16384)
            off = rnd.randrange(0x100, n)
            b[off:off] = rnd.randbytes(grow)
        return bytes(b)

    def build(self) -> None:
        self.setup_dir()
        n = self.args.dwg_versions
        rnd = random.Random(1918)
        fams = self.families()
        multi = [k for k, v in fams.items() if len(v) > 1]
        single = [k for k, v in fams.items() if len(v) == 1]
        # live drawings: one per family with several related files; the rest are reference
        # drawings (xrefs) saved once and never changed
        live = {}
        for k in multi:
            rel = f"Drawings/{k.replace('[Matrix] ', '').replace(' ', '_')}.dwg"
            live[rel] = {"files": fams[k], "pos": 0}
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(fams[k][0], self.root / rel)
        for k in single:
            dst = self.root / "Xref" / fams[k][0].name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(fams[k][0], dst)
        self.log(f"   {len(live)} live drawings (families: {', '.join(multi)}), "
                 f"{len(single)} reference drawings")
        times = timeline(n + 8, seed=11)
        ti = iter(times)
        self.runner.call("init", folder=str(self.root), name="DWG benchmark")
        self.commit(next(ti), "First version: survey and base drawings")
        b1, b1_end = int(n * 0.45), int(n * 0.6)
        tags = {int(n * 0.3): "Concept approved", int(n * 0.85): "Tender set issued"}
        branch = "main"
        rels = sorted(live)
        for i in range(1, n):
            if i == b1:
                self.op("create_branch", next(ti), name="Option B open plan")
                branch = "Option B open plan"
            elif i == b1_end and branch != "main":
                self.op("switch", next(ti), name="main")
                branch = "main"
            descs = []
            for rel in rnd.sample(rels, 2 if rnd.random() < 0.25 else 1):
                st = live[rel]
                p = self.root / rel
                if rnd.random() < 0.12 and st["pos"] + 1 < len(st["files"]):
                    st["pos"] += 1
                    shutil.copy(st["files"][st["pos"]], p)
                    descs.append(f"{Path(rel).stem}: major revision")
                else:
                    p.write_bytes(self.small_edit(p.read_bytes(), rnd))
                    descs.append(f"{Path(rel).stem}: " + rnd.choice([
                        "moved door", "dimension fix", "updated room tags", "new partition",
                        "hatch change", "revision cloud", "title block date"]))
            self.commit(next(ti), "; ".join(descs), auto=rnd.random() < 0.30)
            if i in tags:
                self.tag(next(ti), tags[i])
        if branch != "main":
            self.op("switch", next(ti), name="main")


# ------------------------------------------------------------------ scenario c: big file

class BigScenario(Scenario):
    name = "big"
    title = "Big file (synthetic 300 MB, 20 versions)"

    def generate(self, path: Path, size: int) -> None:
        """Deterministic, half random (like compressed sections) and half record-like."""
        block = MB
        with open(path, "wb") as f:
            for i in range(size // block):
                r = random.Random(1_000_003 * i + 17)
                rand = r.randbytes(block // 2)
                recs = []
                n = 0
                j = 0
                while n < block // 2:
                    s = b"WALL%08d X=%10.3f Y=%10.3f Z=%8.1f LAYER=A-WALL-%02d\n" % (
                        i * 100000 + j, r.uniform(0, 1e5), r.uniform(0, 1e5),
                        r.choice((0.0, 3000.0, 6000.0)), j % 17)
                    recs.append(s)
                    n += len(s)
                    j += 1
                f.write(rand + b"".join(recs)[:block // 2])

    @staticmethod
    def edit(path: Path, rnd: random.Random, insert: bool) -> str:
        size = path.stat().st_size
        with open(path, "r+b") as f:
            for _ in range(rnd.randint(3, 8)):
                n = rnd.choice([1024, 4096, 16384, 65536])
                f.seek(rnd.randrange(0, size - n))
                f.write(rnd.randbytes(n))
        if insert:  # an insertion shifts everything after it (streamed rewrite)
            off = rnd.randrange(0, size)
            add = rnd.randbytes(rnd.randint(4096, 65536))
            tmp = path.with_suffix(".rewrite")
            with open(path, "rb") as src, open(tmp, "wb") as dst:
                left = off
                while left:
                    chunk = src.read(min(MB, left))
                    dst.write(chunk)
                    left -= len(chunk)
                dst.write(add)
                shutil.copyfileobj(src, dst, MB)
            os.replace(tmp, path)
            return "edited and inserted a block"
        return "edited a few regions"

    def build(self) -> None:
        self.setup_dir()
        n = self.args.big_versions
        rel = "campus_model.rvt"
        p = self.root / rel
        t0 = time.perf_counter()
        self.generate(p, self.args.big_mb * MB)
        self.log(f"   generated {fmt_mb(p.stat().st_size)} in {fmt_s(time.perf_counter() - t0)}")
        (self.root / "notes.txt").write_text("Campus project\n")
        rnd = random.Random(300)
        times = timeline(n + 4, seed=13)
        ti = iter(times)
        self.runner.call("init", folder=str(self.root), name="Big file benchmark")
        self.commit(next(ti), "First version of the campus model")
        for i in range(1, n):
            what = self.edit(p, rnd, insert=(i % 4 == 0))
            self.commit(next(ti), f"Campus model: {what} ({i})", auto=rnd.random() < 0.3)
            if i == int(n * 0.5):
                self.tag(next(ti), "Masterplan approved")
            self.log(f"   {i + 1}/{n} versions, last commit "
                     f"{fmt_s(self.commit_stats[-1]['seconds'])}, "
                     f"{fmt_rss(self.commit_stats[-1]['rss'])}")


SCENARIOS = {"rhino": RhinoScenario, "dwg": DwgScenario, "big": BigScenario}


# ------------------------------------------------------------------ measuring one scenario

def measure(sc: Scenario, runner: Runner, log) -> dict:
    gd = sc.root / ".archgit"
    exp_file = sc.work / f"{sc.name}_expected.json"
    exp_file.write_text(json.dumps(sc.expected))
    R: dict = {"name": sc.name, "title": sc.title, "versions": len(sc.expected),
               "auto": sc.n_auto, "tags": len(sc.tags), "options": len(sc.branch_tips) - 1,
               "raw_versions_bytes": sum(sc.raw_distinct.values()),
               "largest_file_bytes": max(sc.raw_distinct.values(), default=0),
               "files_now_bytes": sum(f.stat().st_size for f in sc.root.rglob("*")
                                      if f.is_file() and ".archgit" not in f.parts),
               "commit": {"mean": sum(c["seconds"] for c in sc.commit_stats) / len(sc.commit_stats),
                          "max": max(c["seconds"] for c in sc.commit_stats),
                          "rss": max(c["rss"] for c in sc.commit_stats)},
               "stages": {}, "failures": []}
    protected = sc.protected()

    def oldest_kept(thinned: set[str]) -> str:
        return min((c for c in sc.expected if c not in thinned), key=lambda c: sc.dates[c])

    def stage(label: str, thinned_list: list[str] | None) -> dict:
        size = dir_size(gd)
        loose, packs = obj_counts(gd)
        st = {"size": size, "loose_objects": loose, "packs": packs}
        log(f"   [{label}] .archgit {fmt_mb(size)} ({loose} loose objects, {packs} packs)")
        thinned = set(thinned_list or [])
        ref = oldest_kept(thinned)
        r = runner.run({"op": "restore", "root": str(sc.root), "ref": ref,
                        "expect": sorted(sc.expected[ref])})
        if "error" in r:
            st["restore"] = {"error": r["error"]}
            R["failures"].append(f"{label}: restoring oldest kept version {ref[:8]} failed: "
                                 f"{r['error']}")
        else:
            bad = [f for f, h in r["disk"].items() if h != sc.expected[ref][f]]
            st["restore"] = {"seconds": r["seconds"], "rss": r["restore_rss_kb"], "ref": ref[:8],
                             "date": _dt.datetime.fromtimestamp(sc.dates[ref]).date().isoformat(),
                             "bad": bad}
            if bad:
                R["failures"].append(f"{label}: restored oldest kept version {ref[:8]} is not "
                                     f"byte-exact: {bad}")
            u = runner.call("undo_last_operation", path=str(sc.root))  # back to the newest
            if u["result"]["undone"]["op"] != "restore":
                R["failures"].append(f"{label}: undo after restore undid {u['result']['undone']}")
        v = runner.run({"op": "verify", "root": str(sc.root), "expected": str(exp_file),
                        "protected": protected, "thinned": thinned_list})
        if "error" in v:
            v = {"ok": 0, "thinned": 0, "failures": [f"verify crashed: {v['error']}"],
                 "seconds": v.get("seconds", 0), "maxrss_kb": v.get("maxrss_kb")}
        st["verify"] = {"ok": v["ok"], "thinned": v["thinned"], "seconds": v["seconds"],
                        "rss": v.get("maxrss_kb"), "failures": v["failures"]}
        R["failures"] += [f"{label}: {f}" for f in v["failures"]]
        log(f"   [{label}] verify: {v['ok']} byte-exact, {v['thinned']} thinned, "
            f"{len(v['failures'])} failures ({fmt_s(v['seconds'])})")
        return st

    R["stages"]["today"] = stage("engine today", None)

    log("   compact ...")
    c = runner.run({"op": "compact", "root": str(sc.root)})
    if c.get("pending"):
        R["compact"] = {"pending": True}
        R["stages"]["compact"] = None
    elif "error" in c:
        R["compact"] = {"error": c["error"]}
        R["failures"].append(f"compact raised: {c['error']}")
        R["stages"]["compact"] = None
    else:
        R["compact"] = {"seconds": c["seconds"], "rss": c["maxrss_kb"], "result": c["result"]}
        R["stages"]["compact"] = stage("after compact", None)

    log("   thin ...")
    t = runner.run({"op": "thin", "root": str(sc.root)})
    if t.get("pending"):
        R["thin"] = {"pending": True}
        R["stages"]["thin"] = None
    elif "error" in t:
        R["thin"] = {"error": t["error"]}
        R["failures"].append(f"thin raised: {t['error']}")
        R["stages"]["thin"] = None
    else:
        R["thin"] = {"seconds": t["seconds"], "rss": t["maxrss_kb"], "plan": t["plan"],
                     "result": t["result"], "plan_seconds": t["plan_seconds"],
                     "apply_seconds": t["apply_seconds"]}
        log(f"   thin: {t['plan'].get('summary', '')}")
        if R["compact"].get("pending") or "error" in R["compact"]:
            R["compact2"] = {"pending": True}
        else:
            c2 = runner.run({"op": "compact", "root": str(sc.root)})
            if "error" in c2:
                R["compact2"] = {"error": c2["error"]}
                R["failures"].append(f"compact after thin raised: {c2['error']}")
            else:
                R["compact2"] = {"seconds": c2["seconds"], "rss": c2["maxrss_kb"],
                                 "result": c2["result"]}
        th = runner.run({"op": "thinned", "root": str(sc.root)})
        thinned_list = th.get("result") if "result" in th else None
        if thinned_list is None:
            R["failures"].append(f"thinned() failed: {th.get('error')}")
        R["thinned_listed"] = len(thinned_list or [])
        R["stages"]["thin"] = stage("after thin + compact", thinned_list)
    return R


# ------------------------------------------------------------------ report

def report(results: list[dict], meta: dict) -> str:
    L = []
    L.append("# Storage benchmark results\n")
    L.append(f"Run {meta['date']} on {meta['machine']}; code at commit {meta['commit']} "
             f"(branch {meta['branch']}). storage_pack: **{meta['pack']}**, "
             f"storage_thin: **{meta['thin']}**. Script: `tools/storage_benchmark.py`"
             f"{' (--quick)' if meta['quick'] else ''}.\n")
    L.append("## Size of the history (.archgit)\n")
    L.append("| Scenario | Versions (auto / options / approvals) | All versions, raw | "
             "Files now | (a) Engine today | (b) After compact | (c) After thin + compact | "
             "Versions kept after thin |")
    L.append("|---|---|---|---|---|---|---|---|")

    def size_of(r, k):
        s = r["stages"].get(k)
        if s:
            return f"{fmt_mb(s['size'])} ({s['size'] / r['stages']['today']['size']:.0%})" \
                if k != "today" else fmt_mb(s["size"])
        part = {"compact": r.get("compact", {}), "thin": r.get("thin", {})}[k]
        return "pending" if part.get("pending") else ("ERROR" if "error" in part else "-")

    for r in results:
        kept = "pending"
        if r["stages"].get("thin"):
            v = r["stages"]["thin"]["verify"]
            kept = f"{v['ok']} kept, {v['thinned']} thinned"
        L.append(f"| {r['title']} | {r['versions']} ({r['auto']} / {r['options']} / {r['tags']}) "
                 f"| {fmt_mb(r['raw_versions_bytes'])} | {fmt_mb(r['files_now_bytes'])} "
                 f"| {size_of(r, 'today')} | {size_of(r, 'compact')} | {size_of(r, 'thin')} "
                 f"| {kept} |")
    L.append("")
    L.append("## Time and peak memory (each step in its own process; peak RSS includes the "
             f"Python + engine baseline of {fmt_rss(meta['baseline_rss'])})\n")
    L.append("| Scenario | Commit (mean / max per version) | Compact | Thin (plan + apply) | "
             "Compact after thin | Restore oldest kept: today | after compact | "
             "after thin + compact |")
    L.append("|---|---|---|---|---|---|---|---|")

    def step(d):
        if not d:
            return "-"
        if d.get("pending"):
            return "pending"
        if "error" in d:
            return "ERROR"
        return f"{fmt_s(d['seconds'])}, {fmt_rss(d['rss'])}"

    def rest(r, k):
        s = r["stages"].get(k)
        if not s:
            return size_of(r, k) if k != "today" else "-"
        x = s.get("restore", {})
        if "error" in x:
            return "ERROR"
        return f"{fmt_s(x['seconds'])}, {fmt_rss(x['rss'])}"

    for r in results:
        c = r["commit"]
        L.append(f"| {r['name']} | {fmt_s(c['mean'])} / {fmt_s(c['max'])}, {fmt_rss(c['rss'])} "
                 f"| {step(r.get('compact'))} | {step(r.get('thin'))} "
                 f"| {step(r.get('compact2')) if r.get('thin') and not r['thin'].get('pending') else 'pending' if r.get('thin', {}).get('pending') else '-'} "
                 f"| {rest(r, 'today')} | {rest(r, 'compact')} | {rest(r, 'thin')} |")
    L.append("")
    L.append("## Correctness (every recorded version read back through the engine)\n")
    L.append("| Scenario | Stage | Byte-exact | Thinned (refused with the plain message) | "
             "Oldest kept version restored | Verify time | Failures |")
    L.append("|---|---|---|---|---|---|---|")
    names = {"today": "engine today", "compact": "after compact", "thin": "after thin + compact"}
    for r in results:
        for k in ("today", "compact", "thin"):
            s = r["stages"].get(k)
            if not s:
                L.append(f"| {r['name']} | {names[k]} | {size_of(r, k)} | | | | |")
                continue
            v, x = s["verify"], s.get("restore", {})
            rs = "ERROR" if "error" in x else (
                f"{x['ref']} ({x['date']}) {'OK' if not x['bad'] else 'NOT EXACT'}")
            L.append(f"| {r['name']} | {names[k]} | {v['ok']} / {r['versions']} | {v['thinned']} "
                     f"| {rs} | {fmt_s(v['seconds'])} | {len(v['failures'])} |")
    L.append("")
    fails = [(r["name"], f) for r in results for f in r["failures"]]
    if fails:
        L.append("### Failures\n")
        for n, f in fails[:200]:
            L.append(f"- **{n}**: {f}")
        L.append("")
    else:
        L.append("No correctness failures.\n")
    flags = observations(results, meta)
    if flags:
        L.append("## Things to look at (computed from the numbers above)\n")
        L += [f"- {f}" for f in flags]
        L.append("")
    L.append("## Details\n")
    for r in results:
        L.append(f"- **{r['name']}**: ")
        for k in ("compact", "thin", "compact2"):
            d = r.get(k)
            if d and "result" in d:
                res = d["result"]
                if k == "thin":
                    res = {"plan": d["plan"], "applied": res,
                           "plan_seconds": round(d["plan_seconds"], 2),
                           "apply_seconds": round(d["apply_seconds"], 2)}
                L.append(f"  - {k}: `{json.dumps(res, ensure_ascii=False)[:600]}`")
        for k in ("today", "compact", "thin"):
            s = r["stages"].get(k)
            if s:
                L.append(f"  - {names[k]}: {s['loose_objects']} loose objects, {s['packs']} packs")
    L.append("")
    L.append("## How it was measured\n")
    L.append("- Every version is made by real engine calls (`project.init`, `commit`, "
             "`create_branch`, `switch`, `tag`); automatic versions are "
             "`commit(message=\"Before Claude's changes\", author=\"Claude (automatic)\")`. "
             "Commit dates are spread over working hours of the last 6 months (the engine's "
             "clock, `project.time.time` and `project._now_iso`, is replaced in the commit's "
             "process), so thinning sees a realistic age profile.")
    L.append("- Sizes are the apparent size of all files in `.archgit` (objects, packs, refs, "
             "logs). 'All versions, raw' = sum of the sizes of every distinct file content saved.")
    L.append("- Each step (every commit, compact, plan+apply thin, restore, verify) runs in a fresh "
             "Python process; peak RSS = `VmHWM` of that process (`ru_maxrss` is not used: on Linux it carries the parent's peak across fork+exec).")
    L.append("- Correctness: the SHA-1 of every file was recorded from disk at save time "
             "(independently of the engine). After each stage every version's files are read "
             "back through the engine's own reader and compared; thinned versions must raise "
             "the engine's 'thinned out' message, must be listed by `storage_thin.thinned()`, "
             "and must not be protected (first version, option tips, approvals, versions from "
             "the last 14 days). The oldest kept version is also restored with "
             "`project.restore` and the files on disk compared, then the restore is undone.")
    L.append("- **Rhino**: 3 largest V4/V5 samples; each version opens the saved .3dm with "
             "rhino3dm, makes 1-3 edits (move / add box or curve / delete / rename / change "
             "layer / add or rename layer) and saves as Rhino 7 (so version 1 is also a format "
             "upgrade of the V4/V5 original).")
    L.append("- **DWG numbers are an approximation.** No DWG writer is available, so a save is "
             "modelled either as the next related real drawing of the same family (major "
             "revision) or as byte-level small edits of the current file (1-3 rewritten "
             "256 B-8 KB regions, a header change, sometimes 1-16 KB of growth). Real AutoCAD "
             "saves rewrite compressed sections and handle maps, so real histories delta less "
             "well than this.")
    L.append("- **Big file**: synthetic, deterministic 300 MB (half random bytes, half "
             "text-like records); each version overwrites 3-8 regions of 1-64 KB, every 4th "
             "version also inserts 4-64 KB (shifting the rest of the file).")
    L.append("")
    return "\n".join(L)


def observations(results: list[dict], meta: dict) -> list[str]:
    """Automatic flags: things that look wrong or risky in the measured numbers."""
    out = []
    base = meta.get("baseline_rss") or 0
    for r in results:
        n = r["name"]
        st = r["stages"]
        big = r.get("largest_file_bytes") or r["files_now_bytes"]
        if st.get("compact") and st.get("thin") and st["thin"]["size"] > st["compact"]["size"]:
            out.append(f"**{n}**: thinning made the history BIGGER: {fmt_mb(st['compact']['size'])} "
                       f"after compact -> {fmt_mb(st['thin']['size'])} after thin + compact "
                       f"({r['thin']['result'].get('thinned')} versions thinned; the plan "
                       f"estimated {fmt_mb(r['thin']['plan'].get('frees_bytes'))} freed).")
        th = r.get("thin") or {}
        if "result" in th:
            freed = th["result"].get("freed_bytes")
            before = (st.get("compact") or st["today"])["size"]
            actual = before - st["thin"]["size"] if st.get("thin") else None
            if th["result"].get("thinned") and not freed:
                out.append(f"**{n}**: apply_thin reported freed_bytes={freed} although it thinned "
                           f"{th['result']['thinned']} versions (measured change: "
                           f"{fmt_mb(actual) if actual is not None else '?'}; a history that "
                           "grew is reported as 0).")
        for label, d in (("compact", r.get("compact")), ("thin", r.get("thin")),
                         ("compact after thin", r.get("compact2"))):
            if d and d.get("rss") and big and (d["rss"] - base) * 1024 > max(8 * big, 50 * MB):
                out.append(f"**{n}**: {label} peaked at {fmt_rss(d['rss'])} RSS, "
                           f"{(d['rss'] - base) * 1024 / big:.0f}x the largest file version "
                           f"({fmt_mb(big)}) above the baseline.")
            if d and d.get("seconds", 0) > 60:
                out.append(f"**{n}**: {label} took {fmt_s(d['seconds'])}.")
        for k in ("compact", "thin"):
            s = st.get(k)
            x = (s or {}).get("restore") or {}
            if x.get("rss") and big and (x["rss"] - base) * 1024 > max(4 * big, 50 * MB):
                out.append(f"**{n}**: restoring the oldest kept version ({names_of(k)}) peaked at "
                           f"{fmt_rss(x['rss'])} RSS, {(x['rss'] - base) * 1024 / big:.0f}x the "
                           f"largest file version above the baseline (packed blobs are read whole).")
        kl = (r.get("compact") or {}).get("result", {}).get("kept_loose") or []
        if kl:
            out.append(f"**{n}**: compact left {len(kl)} big blobs loose "
                       f"({fmt_mb(sum(x['bytes'] for x in kl))}), as designed for blobs over "
                       "memory_mb/4; only thinning reduces them.")
    return out


def names_of(k: str) -> str:
    return {"today": "engine today", "compact": "after compact",
            "thin": "after thin + compact"}[k]


# ------------------------------------------------------------------ main

def impl_state(mod: str) -> str:
    src = (SRC / "arch_apps_mcp" / "versions" / f"{mod}.py").read_text()
    return "pending (stub)" if "raise NotImplementedError" in src else "implemented"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--scenarios", default="rhino,dwg,big")
    ap.add_argument("--work", default="/tmp/archbench")
    ap.add_argument("--out", default=str(HERE / "storage_benchmark_results.md"))
    ap.add_argument("--rhino-dir", default="/tmp/cad/on/example_files")
    ap.add_argument("--dwg-dir", default="/tmp/cad/kb/Matrix")
    ap.add_argument("--rhino-versions", type=int, default=120)
    ap.add_argument("--dwg-versions", type=int, default=60)
    ap.add_argument("--big-mb", type=int, default=300)
    ap.add_argument("--big-versions", type=int, default=20)
    ap.add_argument("--quick", action="store_true", help="small run to try the script")
    ap.add_argument("--keep", action="store_true", help="keep the project folders afterwards")
    ap.add_argument("--report-only", action="store_true",
                    help="rewrite the report from the JSON results saved in --work")
    args = ap.parse_args()
    if args.quick:
        args.rhino_versions, args.dwg_versions = 16, 16
        args.big_mb, args.big_versions = 24, 6

    def log(msg: str) -> None:
        print(msg, file=sys.stderr, flush=True)

    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    if args.report_only:
        meta = json.loads((work / "meta.json").read_text())
        results = [json.loads((work / f"{k.strip()}_result.json").read_text())
                   for k in args.scenarios.split(",")]
        text = report(results, meta)
        print(text)
        Path(args.out).write_text(text, encoding="utf-8")
        return
    runner = Runner(log)
    base = runner.run({"op": "baseline"})

    def git(*a):
        try:
            return subprocess.run(["git", "-C", str(REPO), *a], capture_output=True, text=True,
                                  check=True).stdout.strip()
        except Exception:  # noqa: BLE001
            return "?"
    import dulwich
    meta = {"date": _dt.datetime.now().astimezone().isoformat(timespec="minutes"),
            "machine": f"{platform.system()} {platform.machine()}, {os.cpu_count()} CPUs, "
                       f"{os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES') / 2**30:.0f} GB "
                       f"RAM, Python {platform.python_version()}, dulwich "
                       f"{'.'.join(map(str, dulwich.__version__))}",
            "commit": git("rev-parse", "--short", "HEAD"),
            "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
            "pack": impl_state("storage_pack"), "thin": impl_state("storage_thin"),
            "quick": args.quick, "baseline_rss": base["maxrss_kb"]}
    (work / "meta.json").write_text(json.dumps(meta))
    results = []
    for key in args.scenarios.split(","):
        sc = SCENARIOS[key.strip()](work, runner, log, args)
        log(f"== {sc.title}")
        t0 = time.perf_counter()
        sc.build()
        log(f"   built {len(sc.expected)} versions in {fmt_s(time.perf_counter() - t0)}")
        results.append(measure(sc, runner, log))
        (work / f"{sc.name}_result.json").write_text(json.dumps(results[-1], indent=1))
        if not args.keep:
            shutil.rmtree(sc.root, ignore_errors=True)
    text = report(results, meta)
    print(text)
    Path(args.out).write_text(text, encoding="utf-8")
    log(f"written {args.out}")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "_child":
        _child_main()
    else:
        main()
