"""The data behind the timeline screen (Phase 3): a project's history as cards and lanes.

One call gathers what the screen shows, read-only: every version on every option (newest first),
which option ("lane") each one belongs to, approvals, automatic versions, thinned versions, the
files each version changed, and which versions have pictures (version_pictures). Pictures
themselves are NOT included (they're fetched one at a time by the screen through the
project_picture tool), so the result stays small.

CONTRACT. `path` = any file/folder inside the project. JSON-safe. Errors: project.ProjectError.

How it stays fast: the repo is opened once and every version reachable from an option or an
approval is read once (commit objects only); the files a version changed come from comparing
trees (never file contents), and only for the versions returned. Pictures come from the small
JSON index next to each version's pictures (PNG files are never read). Versions only an approval
still reaches (their option was deleted) sit on one extra lane after the options' lanes. Lanes
follow first parents: a combined version (two parents, project_combine) stays on its option's lane
and the versions it brought in stay on the other option's lane.
"""
from __future__ import annotations

import os
from pathlib import Path

from dulwich.diff_tree import tree_changes
from dulwich.objects import Commit, Tag

from . import apps_sync, merge_requests, project, storage_thin, version_pictures

MAX_VERSIONS = 200


def _dir_bytes(d: str) -> int:
    """Total size of the files under `d` (a quick scandir walk, no symlinks followed)."""
    total = 0
    stack = [d]
    while stack:
        try:
            it = os.scandir(stack.pop())
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                    elif e.is_file(follow_symlinks=False):
                        total += e.stat(follow_symlinks=False).st_size
                except OSError:  # pragma: no cover - a file vanished mid-walk
                    continue
    return total


def _is_auto(c: Commit) -> bool:
    return (project._s(c.message).strip() == apps_sync.AUTO_MESSAGE
            or project._person(c.author) == apps_sync.AUTO_AUTHOR)


def _changes(p, c: Commit) -> dict:
    """Files `c` added/changed/deleted vs its first parent (trees only)."""
    parent_tree = p.obj(c.parents[0]).tree if c.parents else None
    ch: dict[str, list[str]] = {"added": [], "changed": [], "deleted": []}
    for tc in tree_changes(p.repo.object_store, parent_tree, c.tree):
        if tc.type == "add":
            ch["added"].append(project._s(tc.new.path))
        elif tc.type == "delete":
            ch["deleted"].append(project._s(tc.old.path))
        else:
            ch["changed"].append(project._s(tc.new.path))
    return {k: sorted(v) for k, v in ch.items()}


def _pictures(root: str, commit_id: str) -> list[dict]:
    """version_pictures.stored without the PNG path (the screen fetches pictures by version)."""
    return [{"file": e.get("file"), "app": e.get("app"), "width": e.get("width"),
             "height": e.get("height")} for e in version_pictures.stored(root, commit_id)]


def _approvals(p) -> tuple[list[dict], dict[bytes, list[str]]]:
    """([{"name", "version", "message", "_id"}] newest first like project.tags, {commit: names})."""
    order = project._read_json(p.gd / project._TAG_ORDER, {})
    order = order if isinstance(order, dict) else {}
    items = []
    for name, (ref, sha) in p.tags_map().items():
        try:
            o = p.obj(sha)
            cid = p.peel(sha)
            c = p.obj(cid)
        except KeyError:  # pragma: no cover - a broken approval made by another git tool
            continue
        if not isinstance(c, Commit):  # pragma: no cover - a tag on something else
            continue
        if isinstance(o, Tag):
            msg, ts = project._s(o.message).strip(), o.tag_time
        else:  # a plain (lightweight) tag made by another git tool
            msg, ts = "", c.commit_time
        items.append(((ts, order.get(project._s(ref), 0)),
                      {"name": name, "version": project._short(cid), "message": msg, "_id": cid}))
    items.sort(key=lambda x: (-x[0][0], -x[0][1], project._key(x[1]["name"])))
    by_commit: dict[bytes, list[str]] = {}
    for _, a in items:
        by_commit.setdefault(a["_id"], []).append(a["name"])
    return [a for _, a in items], by_commit


def timeline(path: str, limit: int = 60) -> dict:
    """-> {
      "project": name, "root": abs path, "option": current option name,
      "uncommitted": {"added": [...], "changed": [...], "deleted": [...]}  (like status),
      "options": [{"name", "head": short id or None, "current": bool, "lane": int,
                   "included": bool (its newest version is already part of the current option's
                   history, so there is nothing to combine; True for the current option itself
                   once it has a version)}]
          lane 0 = the current option, then the others by name,
      "approvals": [{"name", "version": short id, "message"}]  newest first,
      "versions": [{
          "id", "short", "message", "date" (ISO 8601 with offset), "author",
          "lane": int (the option it was made on: the lowest lane whose first-parent line
            contains it; versions only an approval, or a combined version whose other option
            was deleted, still reaches sit on one extra lane after the options' lanes),
          "parents": [short ids]  (two for a combined version: [this option's, the other's]),
          "heads": [option names whose newest version this is],
          "combined_from": None, or for a combined version (2+ parents) {"option": name of the
            second parent's option (its lane), None when that option was deleted,
            "lane": that lane, "version": the second parent's short id}  (known even when the
            second parent is older than the versions returned),
          "included": bool (part of the current option's history),
          "approvals": [names], "automatic": bool (message "Before Claude's changes" or author
          "Claude (automatic)"), "thinned": bool (storage_thin.thinned),
          "added", "changed", "deleted" (vs first parent),
          "pictures": [{"file", "app", "width", "height"}]  (version_pictures.pictures, no png path)
        }]  newest first (by date, ties: children before parents), at most min(limit, MAX_VERSIONS),
      "more": bool (older versions exist beyond the limit),
      "storage": {"history_bytes", "versions"}  (cheap: no full storage.usage scan needed)
    }
    PHASE 6a additions (git-like options):
      each option (in "options") also has: "ahead": versions it has that main doesn't (0 for main),
        "behind": versions main has that it doesn't (0 for main), "merged_into": name of another
        option that contains all of it (or None; main is never merged_into), "archived": bool
        (project.archived_options), "requests": [ids of OPEN merge requests from this option].
        Archived options are still returned (the screen hides them unless asked).
      top level "requests": merge_requests.list_requests(path, "all") (newest first, <= 50).
      each version also has "request": id of the merge request whose merged_version it is, or None.
      Details decided while implementing: ahead/behind are counted against the option called
        main (by name, any case); without a main option both are 0. merged_into needs more than
        containment: the option's last version must be in the other option's history but NOT on
        that option's own first-parent line, i.e. it came in through a combined version (so an
        option just started from main, with no work of its own, is never "merged"). Main is
        tried first, then the others by name. The current option can be merged_into too.
    """
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 60
    limit = max(0, min(limit, MAX_VERSIONS))
    gone = set(storage_thin.thinned(path))  # once per call (raises ProjectError outside a project)
    with project._open(path) as p:
        current = p.branch()
        head = p.head()
        uncommitted = project._changes(p.tracked(p.commit_files(head)), p.disk())

        # ---- options and their lanes
        bmap = p.branches_map()
        names = [n for n in bmap if n != current]
        names.sort(key=project._key)
        tips: list[tuple[str, bytes | None]] = [(current, bmap[current][1] if current in bmap
                                                 else None)]
        tips += [(n, bmap[n][1]) for n in names]
        heads: dict[bytes, list[str]] = {}
        for n, t in tips:
            if t is not None:
                heads.setdefault(t, []).append(n)

        approvals, approved = _approvals(p)

        # ---- one walk: every version reachable from an option (lane order) or an approval
        commits: dict[bytes, Commit] = {}
        starts = [(i, t) for i, (_, t) in enumerate(tips) if t is not None]
        orphan_lane = len(tips)  # versions only an approval (or a deleted option) still reaches
        starts += [(orphan_lane, a["_id"]) for a in approvals]
        included: set[bytes] = set()  # the current option's history
        for k, (ln, start) in enumerate(starts):
            stack = [start]
            while stack:
                cid = stack.pop()
                if cid in commits:  # already read, and so is everything before it
                    continue
                c = p.obj(cid)
                commits[cid] = c
                stack.extend(c.parents)
            if k == 0 and ln == 0:
                included = set(commits)

        # generation numbers (parents first) so children sort before parents on equal dates
        gen: dict[bytes, int] = {}
        for root_id in commits:
            if root_id in gen:
                continue
            stack = [root_id]
            while stack:
                cid = stack[-1]
                if cid in gen:
                    stack.pop()
                    continue
                todo = [q for q in commits[cid].parents if q not in gen and q in commits]
                if todo:
                    stack.extend(todo)
                else:
                    gen[cid] = 1 + max((gen.get(q, 0) for q in commits[cid].parents), default=0)
                    stack.pop()

        # ---- lanes follow each option's first-parent line, so the work an option brought in by
        # combining another option stays on that other option's lane
        lane: dict[bytes, int] = {}

        def follow(cid: bytes | None, ln: int) -> None:
            while cid is not None and cid not in lane and cid in commits:
                lane[cid] = ln
                ps = commits[cid].parents
                cid = ps[0] if ps else None

        for ln, start in starts:
            follow(start, ln)
        # left: versions reached only through a combined version's second parent whose option was
        # deleted. Children first, so each one found here starts such a line.
        for cid in sorted(commits, key=lambda k: -gen[k]):
            if cid not in lane:
                follow(cid, orphan_lane)

        def combined_from(c: Commit) -> dict | None:
            if len(c.parents) < 2:
                return None
            q = c.parents[1]
            ln = lane.get(q, orphan_lane)
            return {"option": tips[ln][0] if ln < len(tips) else None, "lane": ln,
                    "version": project._short(q)}

        order = sorted(commits, key=lambda k: (-commits[k].commit_time, -gen[k], lane[k], k))
        shown = order[:limit]

        pic_root = Path(p.gd) / version_pictures._DIR
        try:
            with os.scandir(pic_root) as it:
                pic_dirs = {e.name for e in it if e.is_dir(follow_symlinks=False)}
        except OSError:
            pic_dirs = set()

        versions = []
        for cid in shown:
            c = commits[cid]
            full = cid.decode()
            versions.append({
                **p.describe(c),
                "lane": lane[cid],
                "parents": [project._short(q) for q in c.parents],
                "heads": heads.get(cid, []),
                "combined_from": combined_from(c),
                "included": cid in included,
                "approvals": approved.get(cid, []),
                "automatic": _is_auto(c),
                "thinned": full in gone,
                **_changes(p, c),
                "pictures": _pictures(str(p.root), full) if full in pic_dirs else [],
            })

        # ---- Phase 6a: git-like options (ahead/behind main, merged into, archived, requests)
        def ancestors(t: bytes | None) -> set[bytes]:
            seen: set[bytes] = set()
            stack = [t] if t is not None else []
            while stack:
                cid = stack.pop()
                if cid in seen or cid not in commits:
                    continue
                seen.add(cid)
                stack.extend(commits[cid].parents)
            return seen

        def first_line(t: bytes | None) -> set[bytes]:
            seen: set[bytes] = set()
            while t is not None and t in commits and t not in seen:
                seen.add(t)
                ps = commits[t].parents
                t = ps[0] if ps else None
            return seen

        anc = {n: ancestors(t) for n, t in tips}
        line = {n: first_line(t) for n, t in tips}
        main = next((n for n, _ in tips if project._key(n) == project._key(project.MAIN_BRANCH)),
                    None)
        order_names = sorted((n for n, _ in tips),
                             key=lambda n: (n != main, project._key(n)))
        archived = {project._key(n) for n in project._archived(p)}
        reqs = merge_requests._requests(p)
        open_from: dict[str, list[str]] = {}
        merged_by: dict[str, str] = {}
        for r in reqs:
            if r.get("state") == "open":
                open_from.setdefault(project._key(r.get("from", "")), []).append(r["id"])
            if r.get("state") == "merged" and r.get("_merged_id"):
                merged_by.setdefault(r["_merged_id"], r["id"])
        for v in versions:
            v["request"] = merged_by.get(v["id"])

        def merged_into(n: str, t: bytes | None) -> str | None:
            if t is None or n == main:
                return None
            for m in order_names:
                if m != n and t in anc[m] and t not in line[m]:
                    return m
            return None

        options = []
        for i, (n, t) in enumerate(tips):
            is_main = n == main or main is None
            options.append({
                "name": n, "head": project._short(t), "current": i == 0, "lane": i,
                "included": t is not None and t in included,
                "ahead": 0 if is_main else len(anc[n] - anc[main]),
                "behind": 0 if is_main else len(anc[main] - anc[n]),
                "merged_into": merged_into(n, t),
                "archived": project._key(n) in archived,
                "requests": sorted(open_from.get(project._key(n), []),
                                   key=lambda x: int(x[1:])),
            })
        requests = [{k: r.get(k) for k in ("id", "title", "from", "into", "state", "created",
                                           "merged_version")} for r in reqs][:50]

        return {
            "project": p.name, "root": str(p.root), "option": current,
            "uncommitted": uncommitted,
            "options": options,
            "approvals": [{k: a[k] for k in ("name", "version", "message")} for a in approvals],
            "versions": versions,
            "more": len(order) > len(shown),
            "storage": {"history_bytes": _dir_bytes(str(p.gd)), "versions": len(commits)},
            "requests": requests,
        }
