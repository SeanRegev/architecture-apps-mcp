---
ontology: true
type: design
domain: architecture-apps-mcp
status: active
tags: [refactor, connectors, architecture]
summary: One abstract AppConnector, one folder per app, so adding an app is one folder and one registry line
---

# Connectors: design

Approved by the owner on 2026-12-28.

## Why
App-specific `if app == "rhino"` branches are spread over server, apps_sync, keeper, launcher,
installer, glow and version_pictures. Adding an app means editing all of them. The code should look
professional, be easy to debug, and make a new connector a routine job.

## Goals
- Every app is a class that inherits from `AppConnector` (`connectors/base.py`).
- Adding an app: one folder, one line in `connectors/registry.py`, one guide. Shared tests cover it.
- No `if app == ...` outside `connectors/`.

## Not goals
- No change to what Claude sees: the 36 tools, their descriptions and schemas stay byte for byte
  (`tests/test_tool_surface_snapshot.py`). No new features. No change to user-facing texts.
- `project.py`, `storage_*.py` and `timeline.py` move to `versions/` but are not split until PR #19 is merged.

## Approaches considered
1. **Abstract class plus registry (chosen).** Clear contract, Python itself refuses an incomplete connector.
2. A dictionary of functions per app: less code, but nothing checks that an app is complete.
3. Separate plugin packages: more than six built-in apps need.

## Layout
    server.py       starts everything (entry point: `python -m arch_apps_mcp.server`, must stay)
    keeper.py       commands Parti calls (`python -m arch_apps_mcp.keeper`, must stay)
    core/           errors, settings, activity, safety, files, bridge, programs, timing, system
    connectors/     base.py, registry.py, rhino/, revit/, autocad/, adobe/
    glow/           the blue frame
    versions/       project history, storage, timeline, pictures, sync (saving and reloading documents)
    tools/          registration, general tools, project tools
    addons/ apps/ guides/   data files, stay where they are (the build workflow writes to addons/)

Dependencies go one way: `core` <- `glow` <- `connectors` <- `versions` <- `tools` <- `server`.

## A connector folder
    connector.py    the AppConnector subclass
    client.py       how this app is reached (socket, COM, live mode, ExtendScript)
    scripts.py      code that runs inside the app
    setup.py        installing its add-on, when it has one
    tools.py        `register(tool)`: its MCP tools, thin wrappers over the connector

## Rules for every change
- `status()` and `health()` only look: they never open, front or connect an app, or show the frame.
- Only a tool call for that app may bring an app forward.
- The operating system is asked in one place, `core/system.py`; tests patch it there.
- Errors for users are `BridgeError`, short and in plain words. Unexpected errors are never swallowed
  silently: they go to `activity.error()`.
- Moves keep behaviour. A bug found on the way gets its own commit and test.
- No leftover aliases for old module names once the last step is done.
- Files over about 400 lines need a reason.

## Parallel work on the connectors
- During step C the old modules stay in use and are not edited. A new connector is new files only, plus
  its line in `connectors/registry.py`. Step D switches the callers and removes the old modules.
- Each connector is a class in `connectors/<app>/connector.py`; its `__init__.py` exports only that class.
- User-facing texts, time limits and the order of calls are copied exactly from the old code.
- `client.py` reads time limits from its arguments. `save` and `reload` use `WORK_SECONDS`, looking
  uses `ASK_SECONDS`.
- Tests go to `tests/connectors/test_<app>.py`, ported from the old ones and written against the
  connector's methods. Fake apps shared by several tests go to `tests/fakes/`.

## Order
A. Pilot fixes (`fix/pilot-autocad`, own PR). B. Tool lock, `core/`, `AppConnector`. C. In parallel:
Rhino, Revit, AutoCAD, Adobe, blue frame. D. In parallel: tools, versions and sync, setup and
launching and status. E. Remove old code, guide for adding a connector, sample connector in the tests.
