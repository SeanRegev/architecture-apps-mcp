# Storage benchmark results

Run 2026-11-19T22:33+02:00 on Linux x86_64, 2 CPUs, 8 GB RAM, Python 3.13.18, dulwich 1.2.21; code at commit eb93b8c (branch st-fix). storage_pack: **implemented**, storage_thin: **implemented**. Script: `tools/storage_benchmark.py`.

## Size of the history (.archgit)

| Scenario | Versions (auto / options / approvals) | All versions, raw | Files now | (a) Engine today | (b) After compact | (c) After thin + compact | Versions kept after thin |
|---|---|---|---|---|---|---|---|
| Rhino (3 real .3dm, 120 versions, 6 months) | 120 (33 / 2 / 3) | 1,562.4 MB | 30.3 MB | 912.7 MB | 37.9 MB (4%) | 28.1 MB (3%) | 69 kept, 51 thinned |
| DWG (real AutoCAD 2018 files, modelled saves - approximation) | 60 (19 / 1 / 2) | 14.2 MB | 1.7 MB | 7.6 MB | 1.6 MB (21%) | 1.6 MB (20%) | 46 kept, 14 thinned |
| Big file (synthetic 300 MB, 20 versions) | 20 (4 / 0 / 1) | 6,293.0 MB | 314.7 MB | 4,054.9 MB | 4,054.9 MB (100%) | 2,839.6 MB (70%) | 14 kept, 6 thinned |

## Time and peak memory (each step in its own process; peak RSS includes the Python + engine baseline of 72 MB)

| Scenario | Commit (mean / max per version) | Compact | Thin (plan + apply) | Compact after thin | Restore oldest kept: today | after compact | after thin + compact |
|---|---|---|---|---|---|---|---|
| rhino | 0.21 s / 0.41 s, 75 MB | 19.26 s, 151 MB | 31.01 s, 151 MB | 0.04 s, 71 MB | 0.19 s, 78 MB | 0.43 s, 104 MB | 0.57 s, 104 MB |
| dwg | 0.02 s / 0.03 s, 72 MB | 1.07 s, 76 MB | 1.91 s, 78 MB | 0.03 s, 71 MB | 0.02 s, 72 MB | 0.04 s, 74 MB | 0.03 s, 74 MB |
| big | 4.14 s / 4.38 s, 75 MB | 0.05 s, 71 MB | 0.87 s, 73 MB | 0.01 s, 71 MB | 1.23 s, 77 MB | 1.31 s, 77 MB | 0.93 s, 77 MB |

## Correctness (every recorded version read back through the engine)

| Scenario | Stage | Byte-exact | Thinned (refused with the plain message) | Oldest kept version restored | Verify time | Failures |
|---|---|---|---|---|---|---|
| rhino | engine today | 120 / 120 | 0 | 2bea8fd1 (2026-05-21) OK | 13.55 s | 0 |
| rhino | after compact | 120 / 120 | 0 | 2bea8fd1 (2026-05-21) OK | 43.04 s | 0 |
| rhino | after thin + compact | 69 / 120 | 51 | 2bea8fd1 (2026-05-21) OK | 29.77 s | 0 |
| dwg | engine today | 60 / 60 | 0 | 40ec03ac (2026-05-21) OK | 0.34 s | 0 |
| dwg | after compact | 60 / 60 | 0 | 40ec03ac (2026-05-21) OK | 1.15 s | 0 |
| dwg | after thin + compact | 46 / 60 | 14 | 40ec03ac (2026-05-21) OK | 1.06 s | 0 |
| big | engine today | 20 / 20 | 0 | fd9ba729 (2026-05-26) OK | 12.56 s | 0 |
| big | after compact | 20 / 20 | 0 | fd9ba729 (2026-05-26) OK | 12.04 s | 0 |
| big | after thin + compact | 14 / 20 | 6 | fd9ba729 (2026-05-26) OK | 8.71 s | 0 |

No correctness failures.

## Things to look at (computed from the numbers above)

- **big**: compact left 20 big blobs loose (4,054.9 MB), as designed for blobs over memory_mb/4; only thinning reduces them.

## Details

- **rhino**: 
  - compact: `{"before": 912662380, "after": 37795179, "packed": 647, "kept_loose": [], "seconds": 19.25}`
  - thin: `{"plan": {"token": "1795120791-14-90-30-d5a5ef8596106dd5699924feaba87b78", "policy": {"keep_all_days": 14, "daily_until_days": 90, "snapshot_days": 30}, "keep": 69, "frees_bytes": 8605784, "snapshots_removed": 106, "summary": "Thin 51 old in-between versions (frees about 8.2 MB). Approvals, the latest version of each option and everything from the last 14 days stay complete. Also clears 106 undo steps older than 30 days.", "thin_count": 51}, "applied": {"thinned": 51, "freed_bytes": 9746328, "snapshots_removed": 106}, "plan_seconds": 0.08, "apply_seconds": 30.93}`
  - compact2: `{"before": 28049653, "after": 28049475, "packed": 2, "kept_loose": [], "seconds": 0.04}`
  - engine today: 646 loose objects, 0 packs
  - after compact: 0 loose objects, 1 packs
  - after thin + compact: 0 loose objects, 1 packs
- **dwg**: 
  - compact: `{"before": 7609297, "after": 1570736, "packed": 339, "kept_loose": [], "seconds": 1.06}`
  - thin: `{"plan": {"token": "1795120918-14-90-30-88f8b6b1fb84b0700002abf301e08099", "policy": {"keep_all_days": 14, "daily_until_days": 90, "snapshot_days": 30}, "keep": 46, "frees_bytes": 165428, "snapshots_removed": 52, "summary": "Thin 14 old in-between versions (frees about 161.6 KB). Approvals, the latest version of each option and everything from the last 14 days stay complete. Also clears 52 undo steps older than 30 days.", "thin_count": 14}, "applied": {"thinned": 14, "freed_bytes": 42991, "snapshots_removed": 52}, "plan_seconds": 0.04, "apply_seconds": 1.88}`
  - compact2: `{"before": 1529452, "after": 1528881, "packed": 3, "kept_loose": [], "seconds": 0.03}`
  - engine today: 338 loose objects, 0 packs
  - after compact: 0 loose objects, 1 packs
  - after thin + compact: 0 loose objects, 1 packs
- **big**: 
  - compact: `{"before": 4054913557, "after": 4054916081, "packed": 64, "kept_loose": [{"file": "campus_model.rvt", "bytes": 203233781}, {"file": "campus_model.rvt", "bytes": 203226890}, {"file": "campus_model.rvt", "bytes": 203215692}, {"file": "campus_model.rvt", "bytes": 203209567}, {"file": "campus_model.rvt", "bytes": 203083232}, {"file": "campus_model.rvt", "bytes": 203066005}, {"file": "campus_model.rvt", "bytes": 203008580}, {"file": "campus_model.rvt", "bytes": 202990186}, {"file": "campus_model.rvt", "bytes": 202822959}, {"file": "campus_model.rvt", "bytes": 202773354}, {"file": "campus_model.rvt"`
  - thin: `{"plan": {"token": "1795121072-14-90-30-b55ea7c0c1c2b7fcefe0955de4acfe82", "policy": {"keep_all_days": 14, "daily_until_days": 90, "snapshot_days": 30}, "keep": 14, "frees_bytes": 1215304262, "snapshots_removed": 18, "summary": "Thin 6 old in-between versions (frees about 1.1 GB). Approvals, the latest version of each option and everything from the last 14 days stay complete. Also clears 18 undo steps older than 30 days.", "thin_count": 6}, "applied": {"thinned": 6, "freed_bytes": 1215304262, "snapshots_removed": 18}, "plan_seconds": 0.29, "apply_seconds": 0.58}`
  - compact2: `{"before": 2839612274, "after": 2839613235, "packed": 4, "kept_loose": [{"file": "campus_model.rvt", "bytes": 203233781}, {"file": "campus_model.rvt", "bytes": 203226890}, {"file": "campus_model.rvt", "bytes": 203215692}, {"file": "campus_model.rvt", "bytes": 203209567}, {"file": "campus_model.rvt", "bytes": 203083232}, {"file": "campus_model.rvt", "bytes": 203008580}, {"file": "campus_model.rvt", "bytes": 202990186}, {"file": "campus_model.rvt", "bytes": 202822959}, {"file": "campus_model.rvt", "bytes": 202773354}, {"file": "campus_model.rvt", "bytes": 202679880}, {"file": "campus_model.rvt",`
  - engine today: 83 loose objects, 0 packs
  - after compact: 20 loose objects, 1 packs
  - after thin + compact: 14 loose objects, 2 packs

## How it was measured

- Every version is made by real engine calls (`project.init`, `commit`, `create_branch`, `switch`, `tag`); automatic versions are `commit(message="Before Claude's changes", author="Claude (automatic)")`. Commit dates are spread over working hours of the last 6 months (the engine's clock, `project.time.time` and `project._now_iso`, is replaced in the commit's process), so thinning sees a realistic age profile.
- Sizes are the apparent size of all files in `.archgit` (objects, packs, refs, logs). 'All versions, raw' = sum of the sizes of every distinct file content saved.
- Each step (every commit, compact, plan+apply thin, restore, verify) runs in a fresh Python process; peak RSS = `VmHWM` of that process (`ru_maxrss` is not used: on Linux it carries the parent's peak across fork+exec).
- Correctness: the SHA-1 of every file was recorded from disk at save time (independently of the engine). After each stage every version's files are read back through the engine's own reader and compared; thinned versions must raise the engine's 'thinned out' message, must be listed by `storage_thin.thinned()`, and must not be protected (first version, option tips, approvals, versions from the last 14 days). The oldest kept version is also restored with `project.restore` and the files on disk compared, then the restore is undone.
- **Rhino**: 3 largest V4/V5 samples; each version opens the saved .3dm with rhino3dm, makes 1-3 edits (move / add box or curve / delete / rename / change layer / add or rename layer) and saves as Rhino 7 (so version 1 is also a format upgrade of the V4/V5 original).
- **DWG numbers are an approximation.** No DWG writer is available, so a save is modelled either as the next related real drawing of the same family (major revision) or as byte-level small edits of the current file (1-3 rewritten 256 B-8 KB regions, a header change, sometimes 1-16 KB of growth). Real AutoCAD saves rewrite compressed sections and handle maps, so real histories delta less well than this.
- **Big file**: synthetic, deterministic 300 MB (half random bytes, half text-like records); each version overwrites 3-8 regions of 1-64 KB, every 4th version also inserts 4-64 KB (shifting the rest of the file).
