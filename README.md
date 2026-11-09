# Architecture Apps for Claude

A Claude plugin with one MCP connection to the six apps an architecture studio works in:

| App | Windows | Mac | What has to be set up |
|---|---|---|---|
| AutoCAD | Live | Scripts you load with APPLOAD | Nothing (full AutoCAD, not LT) |
| Rhino 7 / 8 | Live | Live | Start a small script in Rhino |
| Revit | Live | Not available (Revit is Windows-only) | pyRevit + the included extension |
| Illustrator | Live | Live | Nothing |
| InDesign | Live | Live | Nothing |
| Photoshop | Live | Live | Nothing |

"Live" means Claude can read the file you have open (layers, elements, sizes), make changes in it, and check the result, while you watch.

## Install

1. Download this repository (green **Code** button > **Download ZIP**) and unzip it.
2. Run the one-time setup: Windows `install/install-windows.bat`, Mac `install/install-mac.command`.
   It installs [uv](https://docs.astral.sh/uv/) (the helper that runs the connection) and copies the Rhino and Revit add-ons to an `ArchApps` folder in your home folder.
3. Add the plugin to Claude: upload the `architecture-apps.plugin` file from the latest release or build, or in Claude Code run
   `/plugin install architecture-apps --marketplace SeanRegev/architecture-apps-mcp`.
4. Restart the Claude desktop app and say: **"connect my architecture apps"**. Claude walks you through Rhino and Revit, which need one extra step each.

The connection runs on your own computer, so it works from the Claude desktop app on the machine where the apps are installed.

### Rhino
Type `RunPythonScript` in Rhino, press Enter, choose `ArchApps/bridges/rhino/arch_apps_rhino_bridge.py`. Run it again to switch it off. To start it with Rhino, add `_-RunPythonScript "full path to the file"` under Options > General > startup commands.

### Revit
Install [pyRevit](https://github.com/pyrevitlabs/pyRevit). In Revit: pyRevit > Settings > Custom Extension Directories > add `ArchApps/bridges/revit`; then Settings > Routes > switch on. Save, reload, restart Revit.

## What Claude can do

22 tools, all under the `arch-apps` connection:

- **General**: `apps_status`, `backup_file`
- **AutoCAD**: `autocad_info`, `autocad_layers`, `autocad_entities`, `autocad_run_lisp`, `autocad_run_commands`, `autocad_read_result`, `autocad_open`
- **Rhino**: `rhino_info`, `rhino_layers`, `rhino_run_python`, `rhino_run_command`, `rhino_capture_view`, `rhino_open`
- **Revit**: `revit_info`, `revit_query`, `revit_set_parameters`, `revit_run_python`
- **Adobe**: `adobe_info`, `adobe_run_script`, `adobe_open` (each takes `illustrator`, `indesign` or `photoshop`)

Two skills tell Claude how to use them: `architecture-apps` (how to work in each app, with the studio's drawing standards) and `connect-apps` (setup and troubleshooting).

## Safety

- Claude reads first, says what will change, and previews batch changes.
- Scripts that look like they delete, purge or close without saving are blocked until you say yes. This is a pattern check, not a sandbox: scripts run with your own permissions inside the apps.
- `backup_file` makes a timestamped copy before the first change.
- Rhino and Revit changes are one Undo step.
- Everything that is run is written to `ArchApps/logs/activity.log`.
- Rhino and Revit listen on this computer only (127.0.0.1). pyRevit Routes has no password of its own, so keep it switched off on shared or public networks if that worries you.
- Look-only mode: set `ARCH_APPS_READ_ONLY=1` in the `env` of `.mcp.json`.

## How it is built

```
.claude-plugin/     plugin manifest (+ marketplace file so the repo installs directly)
.mcp.json           starts the server:  uvx --from ./server arch-apps-mcp
server/             the MCP server (Python)
  autocad.py        Windows COM automation; file-based fallback on Mac
  rhino.py          client for the Rhino bridge (local socket)
  revit.py          client for the Revit bridge (pyRevit Routes, local HTTP)
  adobe.py          ExtendScript through COM (Windows) or AppleScript (Mac)
  util.py           delete guard, activity log, backups
bridges/rhino/      script that runs inside Rhino
bridges/revit/      pyRevit extension that runs inside Revit
skills/             instructions for Claude
install/            one-time setup scripts
tests/              tests that run without the apps
```

Settings (environment variables): `ARCH_APPS_HOME` (default `~/ArchApps`), `ARCH_APPS_RHINO_PORT` (47820), `ARCH_APPS_REVIT_URL` (`http://127.0.0.1:48884/arch-apps`), `ARCH_APPS_READ_ONLY`.

## Testing

```
uv run --no-project --with ./server --with pytest python -m pytest tests -q
```

The tests cover the server, the delete guard, the Rhino bridge protocol (the real bridge file against a stand-in for Rhino), the Revit client, the Mac AppleScript path, and the script wrapper used for the Adobe apps. They cannot open the real apps, so **the live paths into AutoCAD, Rhino, Revit and the Adobe apps still need a first run on a real machine**. Please report what breaks.
