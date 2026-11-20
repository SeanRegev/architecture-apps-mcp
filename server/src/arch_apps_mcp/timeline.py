"""The data behind the timeline screen (Phase 3): a project's history as cards and lanes.

One call gathers what the screen shows, read-only: every version on every option (newest first),
which option ("lane") each one belongs to, approvals, automatic versions, thinned versions, the
files each version changed, and which versions have pictures (version_pictures). Pictures
themselves are NOT included (they're fetched one at a time by the screen through the
project_picture tool), so the result stays small.

CONTRACT. `path` = any file/folder inside the project. JSON-safe. Errors: project.ProjectError.
"""
from __future__ import annotations

MAX_VERSIONS = 200


def timeline(path: str, limit: int = 60) -> dict:
    """-> {
      "project": name, "root": abs path, "option": current option name,
      "uncommitted": {"added": [...], "changed": [...], "deleted": [...]}  (like status),
      "options": [{"name", "head": short id or None, "current": bool, "lane": int}]
          lane 0 = the current option, then the others by name,
      "approvals": [{"name", "version": short id, "message"}]  newest first,
      "versions": [{
          "id", "short", "message", "date" (ISO 8601 with offset), "author",
          "lane": int (the option it was made on: the lowest lane whose history contains it),
          "parents": [short ids], "heads": [option names whose newest version this is],
          "approvals": [names], "automatic": bool (message "Before Claude's changes" or author
          "Claude (automatic)"), "thinned": bool (storage_thin.thinned),
          "added", "changed", "deleted" (vs first parent),
          "pictures": [{"file", "app", "width", "height"}]  (version_pictures.pictures, no png path)
        }]  newest first (by date, ties: children before parents), at most min(limit, MAX_VERSIONS),
      "more": bool (older versions exist beyond the limit),
      "storage": {"history_bytes", "versions"}  (cheap: no full storage.usage scan needed)
    }"""
    raise NotImplementedError
