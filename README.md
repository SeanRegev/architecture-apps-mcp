<div align="center">

# 🏛️ Architecture Apps for Claude

**One plugin. One connection. Six apps.**

Claude works directly inside the architecture apps open on your computer:<br>
**AutoCAD · Rhino · Revit · Illustrator · InDesign · Photoshop**

![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS-blue)
![Apps](https://img.shields.io/badge/apps-6-orange)
![Tools](https://img.shields.io/badge/MCP%20tools-34-8A2BE2)
![Python](https://img.shields.io/badge/python-3.10%2B-3776AB)
![Status](https://img.shields.io/badge/status-early%20(v0.7)-yellow)

</div>

---

## ✨ What it does

You keep working in your app. Claude looks at the file you have open, tells you what it is about to change, does it, and checks the result.

> "Rename all the layers in my drawing to our standard names."<br>
> "Look at my Rhino model and tell me why the walls look wrong."<br>
> "Make a door schedule and set the fire rating on all exterior walls."<br>
> "Export every artboard as a PDF next to the file."<br>
> "שנה את כל הטקסטים בלוח לפונט Assistant"

No copying scripts, no terminal. Built for architects, interior designers and students, not programmers.

---

## 📋 Contents

- [Which apps, on which computer](#-which-apps-on-which-computer)
- [Install](#-install)
- [Connect each app](#-connect-each-app)
- [What Claude can do](#-what-claude-can-do)
- [Safety](#-safety)
- [How it works](#-how-it-works)
- [Troubleshooting](#-troubleshooting)
- [For developers](#-for-developers)
- [Known limits](#-known-limits)

---

## 💻 Which apps, on which computer

| App | Windows | Mac | Setup needed |
|---|:---:|:---:|---|
| **AutoCAD** | ✅ Live | ✅ Live mode | None on Windows. Mac: type `claude` in AutoCAD when Claude asks. Full AutoCAD only, not LT |
| **Rhino 7 / 8** | ✅ Live | ✅ Live | None. Connects by itself when Rhino opens |
| **Revit 2023–2026** | ✅ Live | ❌ Revit is Windows-only | None. Click **Always Load** once |
| **Illustrator** | ✅ Live | ✅ Live | None |
| **InDesign** | ✅ Live | ✅ Live | None |
| **Photoshop** | ✅ Live | ✅ Live | None |

**Live** means Claude reads the open file (layers, elements, sizes), makes changes in it and checks them, while you watch.

> [!IMPORTANT]
> The connection runs on your own computer. Use the **Claude desktop app on the machine where the apps are installed**. It does not work from a phone or the website alone.

---

## 🚀 Install

**One file. Install it and forget it's there.**

1. Download **`architecture-apps.mcpb`** from the [latest release](https://github.com/SeanRegev/architecture-apps-mcp/releases/tag/latest).
2. Double-click it. Claude opens and shows **Install**.

That's all. Ask Claude for something, like *"open my Rhino model and add the standard layers"*, and it opens the app and gets to work.

The first time, Claude sets itself up (a minute or two; it downloads Python by itself) and puts small add-ons into Rhino and Revit, so they connect by themselves whenever they open. Your drawing standards and the know-how for each app are built in.

> [!TIP]
> If Rhino or Revit was already open during setup, close it and open it again once.

### Settings

In Claude: **Settings → Extensions → Architecture Apps**

| Setting | What it does |
|---|---|
| **Ask before opening apps** | Claude asks in the chat before it opens an app. Off by default: Claude follows your normal permission setting (in auto mode it just opens the app; otherwise Claude asks you to approve). |
| **Look only** | Claude can read your files but never change them. |
| **Back up before changes** | On by default. Before Claude's first change to a saved file, a copy is kept next to it. |
| **AutoCAD for Mac: give AutoCAD back after** | Seconds without work before AutoCAD goes back to you by itself (default 600, that is 10 minutes). Raise it if you often have to type `claude` again between Claude's steps. |
| **Blue frame while Claude works** | On by default. A pulsing light-blue frame around the app Claude is working in (AutoCAD, Rhino, Revit, Illustrator, InDesign, Photoshop), with a Stop button. |

<details>
<summary><b>Optional: the plugin</b></summary>

<br>

`architecture-apps.plugin` (same release) adds two small skills that make Claude reach for the connection sooner, for example when you only mention Revit in passing. The extension works fully without it.

</details>

<details>
<summary><b>Using Claude Code instead?</b></summary>

<br>

```
/plugin install architecture-apps --marketplace SeanRegev/architecture-apps-mcp
```

This version starts the connection with [uv](https://docs.astral.sh/uv/). If you don't have uv, run `install/install-windows.bat` or `install/install-mac.command` once. Don't install the `.mcpb` extension as well, or the connection runs twice.

</details>

---

## 🔌 Connect each app

<details open>
<summary><b>Illustrator · InDesign · Photoshop</b> — nothing to install</summary>

<br>

Open the app with a document. That's it.

On **Mac**, the first time, macOS asks *"Claude wants to control …"*. Click **OK**. If you clicked Don't Allow: System Settings → Privacy & Security → Automation → switch the app on.

</details>

<details>
<summary><b>AutoCAD</b> — nothing to install</summary>

<br>

**Windows:** open AutoCAD with a drawing, and make sure no command is running (press Esc). Open AutoCAD normally, not "as administrator".

**Mac:** AutoCAD for Mac doesn't let other programs control it, so it has **live mode**. When Claude has work to do in AutoCAD, it asks you: click in AutoCAD, type `claude` and press Enter. Claude then reads the drawing, makes changes you watch appear, and takes pictures.

While Claude works, a **pulsing light-blue frame** glows around the AutoCAD window. When Claude finishes, the frame fades and AutoCAD is yours again. Press **Esc** to take it back at any moment. Otherwise AutoCAD goes back to you by itself after 10 minutes without work from Claude (a setting). Every step Claude takes resets that wait, and so does a health check Claude runs every 30 seconds between steps, so AutoCAD stays with Claude during long jobs on big projects. The checks stop two hours after Claude's last step, so AutoCAD is never locked for good.

To take over yourself at any moment:
- press **Esc** or any key in AutoCAD, or
- click **Stop** on the blue frame, or
- tell Claude "stop", or
- open **Stop Claude in AutoCAD** (installed automatically: press Cmd+Space and type *Stop Claude*).

If it doesn't connect, tell Claude: it checks the connection, repairs its setup in AutoCAD when needed, and tells you the one thing to do (usually: close and reopen the drawing).

- Pictures show only the AutoCAD window. The first one asks for macOS Screen Recording permission for Claude.

**AutoCAD LT** cannot be connected on any computer.

</details>

<details>
<summary><b>Rhino 7 / 8</b> — connects by itself</summary>

<br>

Open Rhino. The command line shows **"ArchApps bridge is running"**. That's it.

- Type `ArchApps` in the command line to switch the connection off, and again to switch it on.
- Not connecting? Close Rhino and open it again.

</details>

<details>
<summary><b>Revit 2023–2026</b> — connects by itself (Windows)</summary>

<br>

Open Revit with a project. The first time, Revit asks about the **ArchApps** add-in from an unknown publisher. Click **Always Load**.

- Nothing else to install. pyRevit is not needed.
- Not connecting? Close Revit and open it again.

</details>

---

## 🧰 What Claude can do

34 tools under one connection named `arch-apps`. Every app has a picture tool, so Claude looks at its own work and checks it before telling you it's done.

### General
| Tool | What it does |
|---|---|
| `apps_status` | Which of the six apps are open and reachable right now |
| `open_app` | Open an app, optionally with a file, and wait until it's connected |
| `app_guide` | The built-in know-how for one app (patterns, units, Hebrew, traps) |
| `install_addons` | Install or repair the Rhino and Revit add-ons (also runs by itself) |
| `backup_file` | Timestamped copy of a file, next to the original (changes back up the open file by themselves) |

### Office memory and change history
| Tool | What it does |
|---|---|
| `office_standards` | The office's standards: units, scale and sheet, layers, fonts, Hebrew rules, title block, notes |
| `office_update` | Save a standard the user states, for the whole office or one project |
| `office_remember` | Keep a short rule the office wants followed every time |
| `recent_changes` | What Claude changed lately, with the backup made before each change |
| `undo_last_change` | Undo Claude's last change (Rhino and AutoCAD for Windows directly; the others say which key to press) |

### AutoCAD
| Tool | What it does |
|---|---|
| `autocad_info` | Drawing name, path, units, layouts, counts |
| `autocad_layers` | Every layer with colour, on/frozen/locked, linetype |
| `autocad_entities` | Entity counts by type and by layer |
| `autocad_run_lisp` | Run AutoLISP and get the result back |
| `autocad_run_commands` | Type command lines, like a `.scr` script |
| `autocad_capture_view` | Picture of the drawing area, so Claude can check its work |
| `autocad_check_connection` | Why Claude can or can't work in AutoCAD, in plain words, and repairs its setup when needed |
| `autocad_end_live` | Mac: end live mode so AutoCAD is yours again |
| `autocad_open` | Open a DWG or DXF |

### Rhino
| Tool | What it does |
|---|---|
| `rhino_info` | Document name, path, units, object and layer counts |
| `rhino_layers` | Layers with colour, visibility, lock, object count |
| `rhino_run_python` | Run Python inside Rhino, building live part by part (one Undo step) |
| `rhino_run_command` | Run a Rhino command line |
| `rhino_capture_view` | Picture of the active viewport, so Claude can look |
| `rhino_open` | Open a 3DM, or import DWG/DXF and others |

### Revit
| Tool | What it does |
|---|---|
| `revit_info` | Project title, version, levels, counts per category |
| `revit_query` | List doors, walls, rooms, sheets… with chosen parameters |
| `revit_set_parameters` | Batch-set values, with a preview before anything changes |
| `revit_run_python` | Run Python inside Revit, in one undoable transaction |
| `revit_capture_view` | Picture of any plan, section, 3D view or sheet |

### Illustrator · InDesign · Photoshop
| Tool | What it does |
|---|---|
| `adobe_info` | Document name, size, layers, artboards or pages |
| `adobe_run_script` | Run a script in the chosen app and get the result back |
| `adobe_capture` | Picture of the image, artboard or page |
| `adobe_open` | Open SVG, PDF, AI, PSD, PNG, INDD, IDML… |

### Built-in know-how

The connection carries its own instructions, so Claude always works the same way: read the office standards, read the file, say what will change, make the change (backed up automatically), look at a picture, report. It comes with a tested guide per app, which Claude reads with `app_guide` before its first script.

### Office memory

Claude reads your office's standards before every task: 1 unit = 1 cm, print scale and sheet, layer names and colours, wall, door, window and dimension rules, fonts, Hebrew text handling and title block. It starts from built-in defaults. When you tell Claude how your office works ("we print at 1:50", "remember: title block bottom right"), it offers to save that, and follows it from then on.

| Where | What |
|---|---|
| `ArchApps/office/standards.json` | Your office's settings on this computer (only what differs from the defaults). Earlier versions are kept in `ArchApps/office/history/`. |
| `archapps-standards.json` | Standards for one project. Put it in the project folder (or a parent folder) and it applies to every file inside. |

---|---|
| `architecture-apps` | How Claude works in each app: read first, preview, back up, verify. Includes the studio's drawing standards (1 unit = 1 cm, layer names, wall fills, Hebrew text handling) and tested patterns per app. |
| `connect-apps` | Step-by-step setup and troubleshooting, in plain language. |

---

## 🛡️ Safety

| | |
|---|---|
| 🔵 **You see when Claude works** | A pulsing light-blue frame glows around the app Claude is working in, on Mac and Windows. Press **Stop** on it and Claude stops working in that app and waits for you. |
| 👀 **Reads first** | Claude inspects the file and confirms it is the one you mean. |
| 💬 **Says what will change** | One line before any change; a preview (first 10 + count) before batch changes. |
| 🚫 **Deletes are blocked** | Scripts that look like they delete, purge or close without saving are refused until you say yes. |
| 🖼️ **Checks its work** | After each change Claude takes a picture and reads a summary of what was added, changed or removed. |
| 💾 **Backups** | Automatic: a timestamped copy before Claude's first change to each saved file (switch off in the settings). |
| ↩️ **Undo** | Ask Claude to undo its last change. Rhino and AutoCAD for Windows are undone directly; Revit, Adobe and AutoCAD for Mac changes are one Ctrl/Cmd+Z, and Claude tells you which. |
| 🗂️ **Change history** | Every change is listed in `ArchApps/logs/changes.jsonl` with its file and backup; ask Claude "what did you change?". |
| 📝 **Activity log** | Everything run is written to `ArchApps/logs/activity.log`. |
| 🔒 **Local only** | Rhino and Revit listen on this computer only (`127.0.0.1`). |
| 🔍 **Look-only mode** | Set `ARCH_APPS_READ_ONLY=1` to switch off all changes. |

> [!WARNING]
> The delete block is a pattern check, not a sandbox. Scripts run inside your apps with your own permissions, so an unusual script could get past it. Keep backups of important projects.
>
> The Rhino and Revit add-ons accept connections only from this computer, but any program on it could use them. Turn them off when you don't need them: type `ArchApps` in Rhino, or set `ARCH_APPS_NO_AUTO_INSTALL=1` and remove `ArchApps.addin` from Revit's add-ins folder.

---

## ⚙️ How it works

```mermaid
flowchart LR
    C["Claude<br/>desktop app"] -->|MCP| S["arch-apps server<br/>(Python, on your computer)"]
    S -->|"COM (Windows)"| A["AutoCAD"]
    S -->|"local socket"| RB["ArchApps Rhino plugin"] --> R["Rhino"]
    S -->|"local socket"| PR["ArchApps Revit add-in"] --> RV["Revit"]
    S -.->|"installs on start"| RB
    S -.->|"installs on start"| PR
    S -->|"COM (Windows)<br/>AppleScript (Mac)"| AD["Illustrator<br/>InDesign<br/>Photoshop"]
```

| App | How Claude reaches it |
|---|---|
| AutoCAD | Windows automation (COM). On Mac: live mode, a small AutoLISP loop Claude adds to your *acaddoc.lsp* (your own lines are kept, and a backup is saved) that runs Claude's changes while it is on. |
| Rhino | A plugin that loads when Rhino opens and runs requests on Rhino's main thread. Claude installs it into Rhino's packages folder. |
| Revit | An add-in with its own Python (IronPython 3.4, kept separate from other add-ins). Claude installs it into Revit's add-ins folder for each installed version. |
| Adobe apps | ExtendScript, sent through COM on Windows or AppleScript on Mac. |

---

## 🩺 Troubleshooting

| What happens | What to do |
|---|---|
| Claude has no `arch-apps` tools | Check Settings → Extensions shows *Architecture Apps* switched on. If not, double-click `architecture-apps.mcpb` again. |
| Claude opens an app but can't connect | Wait a moment (Revit can take two minutes), then ask again. Otherwise see the Rhino/Revit steps above. |
| An app "isn't open" but it is | It was opened as administrator, or a second copy is running. Close extras and open normally. |
| "Busy" or "didn't answer" | A command or dialog is waiting in the app. Press Esc or answer the dialog. |
| Rhino or Revit not connected | Close the app and open it again. In Rhino you can also type `ArchApps`. |
| Revit never connects | You may have clicked *Do Not Load*. Reopen Revit and click **Always Load**. |
| Installed Rhino or Revit later | Ask Claude to "install the add-ons again", then reopen the app. |
| Mac: "blocked Claude from controlling" | System Settings → Privacy & Security → Automation. |
| Every tool appears twice | Both the extension and the Claude Code plugin with its own connection are installed. Keep one. |

Or just ask Claude: **"Why can't you see my Revit?"**

---

## 🧑‍💻 For developers

<details>
<summary><b>Project layout</b></summary>

```
extension/             the one-click Claude extension (.mcpb): manifest, entry point, icon
.claude-plugin/        plugin manifest + marketplace file (the repo installs directly)
.mcp.json              Claude Code only: starts the server with  uvx --from ./server arch-apps-mcp
server/                the MCP server (Python)
  src/arch_apps_mcp/
    server.py          the 34 tools
    office.py          office memory: standards in force (defaults + office + project)
    office_default.json  the built-in default standards
    journal.py         safety net: automatic backups, change history, undo
    launcher.py        finds and opens the apps on Windows and Mac
    guides/            the know-how: core rules (loaded with the connection) + one guide per app
    installer.py       puts the Rhino and Revit add-ons in place on start
    autocad.py         COM automation (Windows)
    autocad_mac.py     live mode for AutoCAD for Mac
    glow.py            the blue frame around each app while Claude works in it (Mac and Windows)
    rhino.py, revit.py clients for the add-ons (local socket)
    adobe.py           ExtendScript through COM or AppleScript
    util.py            delete guard, activity log, backups
    addons/            built add-ons, ready to install
      rhino/           ArchApps.rhp + the bridge script it starts
      revit/           add-in for net48 (2023-24) and net8 (2025-26), handler, Python stdlib
addons-src/            C# source of the Rhino plugin and Revit add-in
                       (built by GitHub Actions and committed into server/.../addons)
skills/                optional plugin skills that point Claude to the connection
scripts/               build the .mcpb extension and the .plugin file
install/               uv setup, only for the Claude Code route
tests/                 tests that run without the apps
```

</details>

<details>
<summary><b>Settings</b></summary>

| Environment variable | Default | Purpose |
|---|---|---|
| `ARCH_APPS_HOME` | `~/ArchApps` | Folder for scripts, logs and add-ons |
| `ARCH_APPS_RHINO_PORT` | `47820` | Port of the Rhino bridge |
| `ARCH_APPS_REVIT_PORT` | `47821` | Port of the Revit add-in |
| `ARCH_APPS_READ_ONLY` | off | Set to `1` to switch off all changes |
| `ARCH_APPS_NO_AUTO_INSTALL` | off | Set to `1` to stop installing the Rhino and Revit add-ons |

Set them in the `env` block of `.mcp.json` (Claude Code), or in `extension/manifest.json` before building. In the extension, *Look only* is a switch in its settings.

</details>

<details>
<summary><b>Run the tests</b></summary>

```
uv run --no-project --with ./server --with pytest python -m pytest tests -q
```

With test coverage (which lines of the server the tests run):

```
uv run --no-project --with ./server --with pytest --with pytest-cov python -m pytest tests -q --cov
```

152 tests, 94% coverage. They cover the server over stdio, the delete guard, the real Rhino bridge file against a stand-in for Rhino (including live drawing and change summaries), the real Revit handler against stand-ins for the Revit API (including view pictures), the automatic add-on install on Windows and Mac, AutoCAD for Mac live mode against a stand-in for AutoCAD, the Mac AppleScript path and the Adobe picture scripts, and the script wrapper used for the Adobe apps. The same tests run on GitHub Actions for Windows, Mac and Linux; the run's summary shows coverage per system and for all three together, and the check fails if total coverage drops below 90%. Fake AutoCAD and Adobe apps stand in for Windows COM, so the Windows paths are tested on every system. Only the two loops that draw the blue frame on screen are left out (checked by eye). A second workflow builds the C# add-ons.

</details>

<details>
<summary><b>Build the install files</b></summary>

```
./scripts/build-extension.sh   # dist/architecture-apps.mcpb  (needs Node)
./scripts/build-plugin.sh      # dist/architecture-apps.plugin
```

GitHub builds both on every change and puts them on the `latest` release. The extension uses the experimental `uv` server type of the extension format: Claude installs Python and the dependencies from `pyproject.toml` itself.

</details>

<details>
<summary><b>Run the server by hand</b></summary>

```
uvx --from ./server arch-apps-mcp
```

It speaks MCP over stdio and works with both version 1 and version 2 of the MCP Python SDK.

</details>

---

## 🚧 Known limits

- **Partly proven.** Rhino works on a real machine (v0.1). The automatic Rhino plugin, the Revit add-in, AutoCAD and the Adobe apps still need their first run on real machines. Please report what breaks.
- **The extension format's `uv` type is still marked experimental.** If your Claude version refuses the `.mcpb`, use the Claude Code route for now and tell us.
- **AutoCAD on Mac** works only while live mode is on, and you can't draw while it is (Claude ends it when done); **AutoCAD LT** is not supported.
- **Revit** exists only on Windows. The add-in is not code-signed yet, so Revit asks once to *Always Load* it.
- **Grasshopper** definitions are not edited; Claude builds the geometry in Rhino or describes the definition.
- **Dialogs** in any app (missing fonts, warnings) pause the connection until you answer them.
- The apps share **files, not a live link** between each other: Rhino → DWG → AutoCAD → PDF → Illustrator.

---

<div align="center">
<sub>Built with Claude · v0.7.4</sub>
</div>
