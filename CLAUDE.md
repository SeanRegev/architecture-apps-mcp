# Architecture Apps MCP: notes for Claude

An MCP server that lets AI work inside AutoCAD, Rhino, Revit, Illustrator, InDesign and Photoshop
for architects and interior designers (non-programmers; Israeli/Hebrew market first), plus
**"git for architects"**: version control for whole project folders, used by prompts only.
Long-term goal: the main AI platform for architects ("Base44 for architects"): harness first, own app later.

## Rules for working here
- **Branches:** `main` = release (every push publishes the download users get). `dev` = working
  branch. All work branches from `dev`, PRs target `dev`. Never push to `main` without being asked.
- **The owner works alone and reviews one PR at a time.** Keep PRs focused; stack them when one
  builds on another (base = the branch below), and say the merge order in the PR description.
- **Tests:** CI runs on Windows, macOS and Linux and **fails below 90% coverage**. New code comes
  with tests. Run locally (from the repo root):
  `uv run --no-cache --no-project --with ./server --with pytest --with pytest-cov python -m pytest tests -q --cov --cov-report=term`
  (`--no-cache` matters: uv otherwise reuses an old build of the package.)
- **End-to-end checks** through the real MCP protocol (like Claude Desktop): `tools/e2e/*.py`
  (run each with the package installed: `uv run --no-cache --no-project --with ./server python tools/e2e/versions_e2e.py`).
- **Test build:** GitHub → Actions → *test build* → Run workflow → pick a branch → download the
  `.mcpb` from Artifacts (publishes nothing).
- **Users never see programmer words.** In tool descriptions, messages and guides say version
  (commit), option (branch), approval (tag), put aside (stash), go back, undo. Errors are short and
  plain. Hebrew file names and messages must work everywhere.
- **The AI always asks before saving a version, going back, tidying storage, or moving files.**
  Guides for the AI live in `server/src/arch_apps_mcp/guides/` (core.md is sent with every session).
- **How big features were built (worked well):** write a contract first (module stub with exact
  docstrings), then build parts in parallel, with an independent tester who writes black-box tests
  from the contract only. Mismatches between tests and code are usually missing rules in the
  contract: fix the contract, then whichever side is wrong.
- **No real apps on the owner's computer**, and he doesn't want to give personal or payment details
  for trials. App behaviour is tested with fake apps (see tests/test_apps_sync.py,
  tests/test_server_tools.py). No release to `main` until Phase 2 has been tried in a real app once
  (e.g. by a pilot user with Rhino or AutoCAD).

## Where things are
- `server/src/arch_apps_mcp/server.py`: all MCP tools (39), the `@tool` wrapper (read-only hints,
  MCP Apps `ui=`/`visibility=`), app bridges wiring.
- App bridges: `rhino.py`, `autocad.py` (+ `autocad_mac.py`), `revit.py`, `adobe.py`; add-ins in `addons/`.
- Version control: `project.py` (engine: real git via dulwich, bare repo in `<project>/.archgit`,
  own streaming blob code, operation log + undo), `apps_sync.py` (save open documents before a
  version, reload after going back, automatic version before Claude's first change),
  `version_pictures.py`, `project_folder.py` (arrange a proper project folder),
  `storage_pack.py` (compact as deltas, own encoder), `storage_thin.py` (Time Machine thinning),
  `storage.py` (space overview), `timeline.py` + `apps/timeline.html` (timeline screen, MCP Apps),
  `drawing_compare.py` (Phase 4: objects added/removed/changed/moved between versions, Rhino via
  rhino3dm, DXF via ezdxf; DWG file-level only) + `compare_picture.py` (plan-view picture, Pillow),
  `combine.py` (Phase 5: combine options / take one version: plan -> apply, two-parent versions,
  undoable) + `drawing_merge.py` (three-way object merge of one Rhino/DXF drawing, verified),
  `dwg_copies.py` (hidden DXF copies of DWGs, written by AutoCAD when a version is saved),
  `merge_requests.py` (Phase 6a: merge requests / מיזוג with conflict + plan-overlap checks).
- `tools/storage_benchmark.py` (6-month simulated project; results in `tools/storage_benchmark_results.md`),
  `tools/timeline_preview/` (stand-in MCP Apps host, sample data, screenshots, protocol check),
  `tools/compare_preview/` (example compare pictures and the script that makes them).

## State (20 Nov 2026)
- Merged into `dev`: Phase 1, the version control engine (PR #11); Phase 2, versions work with
  the apps (PR #12); storage, compact + thin, Rhino 6-month history 913 MB → 28 MB (PR #13);
  Phase 3, timeline screen in the chat (PR #14). Latest code: branch `dev`.
- `main` is still v0.7.4: none of the version control work is released yet (see the release rule
  above: Phase 2 must be tried in a real app first).
- **#1** (office memory) is parked on purpose: later, take only the office-memory part.
- 936 tests (933 pass, 3 skipped on Windows), 98% coverage, green on all three systems.
- Owner's Windows machine: antivirus/proxy breaks TLS for uv (`invalid peer certificate:
  UnknownIssuer`). Add `--system-certs` to uv commands, or set `UV_SYSTEM_CERTS=true`.

## Phase 4 (drawing compare), Nov 2026
- PR from `claude/youthful-goodall-bkud2x` into `dev`: tools `project_compare` and
  `project_compare_picture`, the timeline screen shows them ("Compare with now", and "What changed
  in the drawings" per version). 1221 tests pass, 97% coverage; e2e `tools/e2e/compare_e2e.py` 32/32.
- Built as before: contract first (commit a581123), then engine, picture, screen and an
  independent tester in parallel.
- rhino3dm is pinned to 8.17.0 (8.35 needs macOS 14) and skipped on macOS < 13 by a marker; the
  compare then says reading Rhino files isn't available. rhino3dm can crash the process while
  CREATING block definitions (tests build such files in a subprocess); reading was checked (600
  loads in one process).
- Limits: model space only (no sheets, no block-definition edits); a redrawn object is
  "removed + added"; a rotated one is "changed"; Rhino hatches/SubDs/dimensions draw as boxes.
- CI on GitHub didn't start any job on Nov 22 (all jobs end in 2-3 s with no log, also for
  unchanged `dev`): most likely Actions minutes or billing. Tests were run locally.

## Phase 5 (combine design options), Nov 2026
- Same branch/PR as Phase 4 (#19). Tool `project_combine` (plan/apply): combine an option into the
  current one (also "bring up to date"), or take one version's change. Rhino/DXF drawings both
  sides changed are merged object by object (by ids) and verified by reading them back; anything
  else both changed is a choice (ours / theirs / both = keep a copy). Timeline shows combined
  versions (second line joining, "Combined from" tag) and chat-only "Combine" buttons.
- Checked on the owner's two real Rhino 8 models (140 KB chair, 15 MB class model): open+save
  keeps every object/layer/view/style/plug-in data; size drops only because rhino3dm packs display
  meshes and the preview picture (verified: the original packs smaller). Real combine with a
  conflict works (~16 s for 15 MB). Not yet tested on real files: blocks, materials, layouts,
  text/dimensions, hatches -> those changes make a drawing combine as a whole file for now.
- 1427 tests pass, 98% coverage; e2e combine 21/21, compare 32/32, versions 41/41, folder 12/12.

## First real test (pilot Mac with AutoCAD, Hebrew macOS, 22 Nov 2026) and the fix round
- The timeline screen WORKS in real Claude Desktop (inline + fullscreen, compare panel, legend).
- Found and fixed (same PR #19): (1) blue frame / "Giving AutoCAD back" stuck after Esc (stale
  busy files) - live mode v3; (2) DWG: hidden DXF copies via AutoCAD (Windows: ObjectDBX DxfOut on a
  temp copy; Mac: DXFOUT in a live-mode job, guarded) -> compare/combine object by object;
  (3) AutoCAD re-saves made everything "changed" -> DXF shape is canonical geometry now;
  (4) picture: halos only for small objects, orange = changed in place; (5) "show me the versions"
  gave text -> timeline is THE tool for it (Hebrew phrases too); (6) "No pictures yet" overlapped
  "Today" (couldn't reproduce in Chromium; note moved into the list); (7) author = full name.
- 1665 tests pass, 98% coverage; e2e: dwg 14/14, combine 21/21, compare 32/32, versions 41/41, folder 12/12.
- Must be checked on the pilot Mac: DXFOUT keeps the open drawing a .dwg with DBMOD 0 (else Mac
  copies switch themselves off), the combine script back to DWG, the frame after Esc, Hebrew button.

## Phase 6a (git-like options, merge requests), 23 Nov 2026 - owner's requests after the pilot
- Options act like git branches: timeline graph with one column per option, merges joining,
  ahead/behind main chips, "merged into" badge, archive options (project_versions archive_option).
- Merge requests (Hebrew word chosen by the owner: מיזוג): project_combine actions open_request /
  request / list_requests / decide / merge / close_request / reopen_request; checks: on_target,
  conflicts, overlaps (new objects of both sides overlapping in the plan, incl. same-handle new
  DXF objects), open documents. The screen's Merge button merges directly after an in-screen
  confirm when every check passes (owner's decision).
- Compare any two versions in the timeline (+ before/after slider). Version pictures are drawn
  from the drawing itself (drawing only, no app window); AutoCAD Mac fallback = PNGOUT job.
- The timeline opens by itself: project_save / project_versions / project_combine are bound to it.
- Everything in Hebrew: the screen builds conflict/overlap lines from fields and translates the
  engine's default messages; Claude passes titles/messages in the user's language.
- Colour for "changed in place" stays orange (owner's decision).
- 1817 tests, 98% coverage; e2e merge_request 21/21 (+ dwg 14, combine 21, compare 32, versions 41, folder 12).

## Next
1. Pilot Mac checklist (dist/pilot-checklist-he.md), then a Rhino model with blocks/layouts.
2. DWG object compare (needs AutoCAD open to save a DXF copy of each version, or a converter);
   paper-space sheets and block definitions.
3. A Rhino model with blocks, materials, layouts, text/dimensions -> test, then allow those in
   drawing_merge. Someone with Rhino should open one combined file once.
4. Phase 6: sharing: a shared copy on an office server / cloud, push/pull, file locks; later the
   paid hub (GitHub model: free local engine, paid team sync/cloud/client approvals).
Open items: files > 128 MB don't compact; real successive DWG/Revit saves not yet measured;
connector-scan P0 items (tool discovery mode, structured errors, plan-first setting).
