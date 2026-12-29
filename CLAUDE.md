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
  tests/tools/). No release to `main` until Phase 2 has been tried in a real app once
  (e.g. by a pilot user with Rhino or AutoCAD).

## Where things are
All in `server/src/arch_apps_mcp/`. Dependencies go one way: `core` <- `glow` <- `connectors` <- `versions`
<- `tools` <- `server.py`. Design: `docs/superpowers/specs/2026-12-28-connectors-design.md`.
- `server.py`: starts everything. `keeper.py`: the commands the desktop app (Parti) runs. Both are entry
  points (`python -m arch_apps_mcp.server` / `.keeper`), like `python -m arch_apps_mcp.glow`: keep them.
- `connectors/`: one folder per app, each a class that inherits from `AppConnector` (`base.py`), listed in
  `registry.py`. **To add an app follow `docs/adding-a-connector.md`.** No app names in code outside
  this folder and `app_windows.py` (a test checks it).
- `tools/`: `registration.py` (the `tool` decorator, `change` = keep a version first), `general.py`,
  `project.py`. Each app's own tools are in its connector folder. 36 tools, locked by
  `tests/snapshots/tool_surface.json` (change on purpose only: `UPDATE_SNAPSHOT=1`).
- `versions/`: `project.py` (engine: real git via dulwich, bare repo in `<project>/.archgit`, own
  streaming blob code, operation log + undo), `sync.py` (save open documents before a version, reload
  after going back, automatic version before Claude's first change), `pictures.py`, `folder.py`
  (arrange a proper project folder), `storage_pack.py` (compact as deltas, own encoder),
  `storage_thin.py` (Time Machine thinning), `storage.py` (space overview), `timeline.py`.
- `glow/`: the blue frame, its own small process. `core/`: errors, settings, safety, activity log, files,
  sockets, time limits, finding programs, and the only place that asks for the operating system.
- `addons/` (built by a workflow), `guides/`, `apps/timeline.html`: data files.
- Tests: `tests/connectors/` per app, `tests/fakes/` stand-in apps, `tests/test_connector_contract.py`
  general rules for every connector.
- `tools/storage_benchmark.py` (6-month simulated project; results in `tools/storage_benchmark_results.md`),
  `tools/timeline_preview/` (stand-in MCP Apps host, sample data, screenshots, protocol check).

## State (28 Dec 2026)
- **0.7.7 on `dev`, not released yet** (`main` is 0.7.5): first release with version control: engine
  (PR #11), versions work with the apps (#12), storage (#13), timeline screen (#14). Also the pilot
  fixes (#24, #25) and, after the first try on a real Mac (28 Dec): saving a version no longer brings
  AutoCAD forward during work in other apps, and AutoCAD connects by itself in drawings that were open
  before an update. The pilot user tries these before the release.
- When connecting fails on a Mac, `autocad_check_connection` says at which step (`knock.log`).
- **#19** (Phases 4 + 5: drawing compare, combining options) is open and needs updating to `dev`.
  Since the connector refactor its files live in `versions/`, so its imports need adjusting.
- **Parti** ships its own pinned copy of these tools (`ref:` in its release workflow): fixes here reach
  Parti users only after that pin is moved and Parti is released.
- **#1** (office memory) is parked on purpose: later, take only the office-memory part.
- About 1,100 tests, 97% coverage, green on all three systems.
- Owner's Windows machine: antivirus/proxy breaks TLS for uv (`invalid peer certificate:
  UnknownIssuer`). Add `--system-certs` to uv commands, or set `UV_SYSTEM_CERTS=true`.

## Next
1. Try the timeline in Claude Desktop with a test build from `dev` (not yet seen in a real host:
   colors, fullscreen, what a screen message does).
2. **Phase 4: drawing compare.** Object list between two versions (Rhino GUIDs via `rhino3dm`,
   DXF handles via `ezdxf`; DWG needs AutoCAD or a converter), a red/green overlay picture (code
   from closed PR #3, branch still on GitHub), a summary in words; shown in the timeline's detail panel.
3. Phase 5: merge options, cherry-pick, rebase (object level for Rhino/DXF, file level otherwise).
4. Phase 6: sharing: a shared copy on an office server / cloud, push/pull, file locks; later the
   paid hub (GitHub model: free local engine, paid team sync/cloud/client approvals).
Open items: files > 128 MB don't compact; real successive DWG/Revit saves not yet measured;
connector-scan P0 items (tool discovery mode, structured errors, plan-first setting).
