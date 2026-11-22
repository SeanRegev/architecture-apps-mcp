"""Combine design options (Phase 5): bring the work of another option, or of one version, into
the current option. Users never hear "merge", "cherry-pick" or "rebase":
  combine an option   (git merge)        "take the facade from option B into this option"
  take one version     (git cherry-pick)  "from option B, take only the stair change"
  bring up to date     = combine the option this one started from ("update option B with what
                         was done on the main design since") - the same call, mode "option".

CONTRACT. `path` = any file/folder inside the project (as project.py). Uses project.py's
internals (_open, _Proj, _risky, _refuse, _changes, _short...) like storage_thin.py does, and
drawing_merge.merge3 for drawings both sides changed. Plain-language ProjectError for user
problems. Two steps, like tidying: plan (changes nothing but the plan file), then apply with the
plan's token, only after the user said yes and decided every conflict.

plan(path, source, mode="option") -> dict
  mode "option": source = an option name (or any version name); ours = the current option's last
    version (HEAD); theirs = source's version; base = their common version (dulwich
    find_merge_base on the first common ancestor).
    If theirs is already part of ours (base == theirs): "already_included": True, nothing to do.
    If ours is part of theirs (base == ours): every change is simply taken from theirs.
  mode "version": source = one version; theirs = it; base = its first parent (error for the
    first version of the project: "That is the first version, so there is no change to take
    from it."); ours = HEAD. Only what that version itself changed is brought in.
  Per file (relative path; ignored files never count), with b/o/t the file's content id on each
  side (None = absent):
    o == t                 -> nothing to do
    o == b                 -> "take": theirs' file (or its removal) comes in
    t == b                 -> keep ours, nothing to do
    both changed           -> kind = drawing_compare.KINDS (".3dm" rhino, ".dxf" dxf):
                                drawing_merge.merge3(kind, b, o, t) (bytes from project.read_file)
                                "merged" -> listed under "merged" (with merge3's applied/layers)
                                "conflicts" -> object conflicts, key "<file>#<conflict id>"
                                "file_only" -> a FILE conflict with merge3's note
                              any other file (DWG, PDF, Revit...) -> a FILE conflict, key "<file>"
  -> {"token", "mode", "into": current option name, "from": {"name": option name or None,
      "version": short id, "message": that version's message}, "base": short id,
      "already_included": bool,
      "take": [files theirs changed and ours didn't],
      "merged": [{"file", "applied", "layers"}],
      "conflicts": [{"key", "file", "level": "file" | "object", "description",
                     "options": ["ours", "theirs", "both"] for file level (both = keep ours and
                                 also save theirs next to it as "<name> (<option or short id>)<ext>"),
                                ["ours", "theirs"] for object level,
                     "note": merge3's note for file level after an object merge was tried, or None,
                     **object level: merge3's conflict fields (what, type, layer, name, ours,
                       theirs)}],
      "summary": [plain English lines, at most 8: "Combining option 'B' into 'Main': 3 files come
                  in, 1 drawing combined object by object, 2 things to decide." then one line per
                  conflict (description), then "and N more to decide." if cut]}
  The plan is stored in <root>/.archgit/combine.json (one plan at a time; a new plan replaces it).
  token = first 12 hex of sha1 over (mode, ours id, theirs id, base id).
  Errors: not a project; no versions; unknown source; source is the current option itself
  ("That is the option you're on already.").

apply(path, token, choices=None, message="", put_aside=False) -> dict
  Refuses (ProjectError, plain) when: no plan / token differs from the stored plan ("make a new
  plan"); the current option's last version or theirs changed since the plan ("Something changed
  since the plan: make a new one."); any conflict key has no valid choice (lists what's missing,
  using the conflicts' descriptions); a file to be written or deleted has unsaved changes on disk
  and put_aside is False (project.py's safety rule: _risky/_refuse; with put_aside those changes
  are put aside first and the result says so).
  Then: write every "take" file (or delete it), every merged drawing (merge3 run again with the
  object choices, must return "merged"), file conflicts as chosen ("both": ours stays, theirs is
  written as the copy name, never overwriting an existing file: add " 2", " 3"...).
  Merged bytes are written atomically into the project folder, then stored as contents.
  A new version is saved on the current option: mode "option" -> parents [ours, theirs] (a
  combined version), mode "version" -> parents [ours]. message default:
    option : 'Combined option "<from name>" into "<into>"'   (version source: 'Combined version <short> into "<into>"')
    version: 'Took "<that version's message>" from option "<name>"' (no option -> 'from version <short>')
  The operation is recorded in the operation log (op "combine") with a snapshot first, so
  project.undo_last_operation() undoes it completely (files and refs). The plan file is removed.
  -> {"commit": {**describe, "branch", "added", "changed", "deleted"},
      "written": [files], "deleted": [files], "copies": [files saved as "both" copies],
      "merged": [{"file", "applied", "layers", "renumbered"}],
      "put_aside": stash info or None}
"""
from __future__ import annotations

PLAN_FILE = "combine.json"


def plan(path: str, source: str, mode: str = "option") -> dict:
    """See the module docstring."""
    raise NotImplementedError


def apply(path: str, token: str, choices: dict[str, str] | None = None, message: str = "",
          put_aside: bool = False) -> dict:
    """See the module docstring."""
    raise NotImplementedError
