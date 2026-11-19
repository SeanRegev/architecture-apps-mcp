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
"""
from __future__ import annotations

DEFAULT_MEMORY_MB = 512
AUTO_THRESHOLD_MB = 300   # maybe_compact runs when loose objects exceed this


def loose_bytes(path: str) -> int:
    """Bytes in loose objects (not yet compacted)."""
    raise NotImplementedError


def compact(path: str, memory_mb: int = DEFAULT_MEMORY_MB) -> dict:
    """Pack loose objects with deltas.
    -> {"before": bytes of .archgit/objects, "after": bytes, "packed": n objects,
        "kept_loose": [{"file": a project file name it belongs to (or ""), "bytes": n}],
        "seconds": float}
    Errors: ProjectError (not a project, another operation is running)."""
    raise NotImplementedError


def maybe_compact(path: str, threshold_mb: int = AUTO_THRESHOLD_MB,
                  memory_mb: int = DEFAULT_MEMORY_MB) -> dict | None:
    """Called after a version is saved: compact only when loose objects exceed threshold_mb.
    -> None when not needed; else the compact() result. Never raises (problems -> None)."""
    raise NotImplementedError
