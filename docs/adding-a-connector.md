---
ontology: true
type: guide
domain: architecture-apps-mcp
status: active
tags: [connectors, architecture, how-to]
summary: How to add a new app to the package, step by step
---

# Adding a connector

Every app Claude works in is one class that inherits from `AppConnector`
(`server/src/arch_apps_mcp/connectors/base.py`). The server, project versions, the desktop app's commands
and the blue frame only use that class, so they don't have to change for a new app.

## Steps

1. **Its window:** add one entry to `app_windows.py`: the name people know, the program file on Windows, and
   what its window is called on a Mac. The blue frame uses it.
2. **Its folder:** `connectors/<app>/`, with

   | File | What is in it |
   |---|---|
   | `connector.py` | the class |
   | `client.py` | how the app is reached (socket, COM, AppleScript, files) |
   | `scripts.py` | code that runs inside the app |
   | `tools.py` | `register(connector, toolbox)`: the app's own tools, thin wrappers over the connector |
   | `setup.py` | installing its add-on, if it needs one |

   `__init__.py` exports only the class. A small app can do with fewer files.
3. **The list:** add the class to `CONNECTORS` in `connectors/registry.py`. Its place there is its place in
   every list the user sees.
4. **Its guide for Claude:** `guides/<guide>.md`, named by the class's `guide`.
5. **Its tests:** `tests/connectors/test_<app>.py`, with a fake app in `tests/fakes/`.
   `tests/test_connector_contract.py` checks the general rules for every app in the list by itself.
6. **The tool list:** new tools change what Claude sees. Run the snapshot test with `UPDATE_SNAPSHOT=1`,
   read the difference, and add the tools to `extension/manifest.json`.

`tests/sample_connector.py` is the smallest complete connector. `connectors/rhino/` is a good real example,
`connectors/adobe/` shows several apps on one shared base, and `connectors/autocad/` shows an app that works
completely differently on Windows and on a Mac.

## What the class must do

Python refuses a class that misses one of these: `status`, `reachable`, `documents`, `active_document`,
`save`, `reload`, `open_file`, `picture`. Everything else in `base.py` has a default. Override it only when
the app needs it, for example `install_addon`, `before_change`, `connect` or `health`.

## Rules

- **Looking never touches the app.** `status`, `health` and `reachable` never open the app, bring it to the
  front, connect to it or show the blue frame. Breaking this rule is how AutoCAD once jumped in front of
  someone working in Rhino.
- **Never lose the user's work.** `reload` leaves a document with unsaved changes alone.
- **Ask before deleting.** List the app's delete commands in `destructive`, and call `check_script` before
  running any script. It is a safety net against accidents, not a security wall.
- **Values go into scripts through `connectors/scripting.py`** or an equivalent for the app's language. A
  file name with a quote in it must never become code.
- **Changes go through `toolbox.change`,** so a version of the project is kept first.
- **Errors for the user are `BridgeError`:** short, in plain words, with what to do next. No programmer words.
- **The operating system is asked only through `core/system.py`,** so both systems can be tested anywhere.
