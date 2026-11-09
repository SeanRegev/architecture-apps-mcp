<div align="center">

# 🏛️ Architecture Apps for Claude

**One plugin. One connection. Six apps.**

Claude works directly inside the architecture apps open on your computer:<br>
**AutoCAD · Rhino · Revit · Illustrator · InDesign · Photoshop**

![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS-blue)
![Apps](https://img.shields.io/badge/apps-6-orange)
![Tools](https://img.shields.io/badge/MCP%20tools-22-8A2BE2)
![Python](https://img.shields.io/badge/python-3.10%2B-3776AB)
![Status](https://img.shields.io/badge/status-early%20(v0.1)-yellow)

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
| **AutoCAD** | ✅ Live | 🟡 Scripts you load yourself | None. Full AutoCAD only, not LT |
| **Rhino 7 / 8** | ✅ Live | ✅ Live | Start one small script in Rhino |
| **Revit** | ✅ Live | ❌ Revit is Windows-only | pyRevit + the included extension |
| **Illustrator** | ✅ Live | ✅ Live | None |
| **InDesign** | ✅ Live | ✅ Live | None |
| **Photoshop** | ✅ Live | ✅ Live | None |

**Live** means Claude reads the open file (layers, elements, sizes), makes changes in it and checks them, while you watch.

> [!IMPORTANT]
> The connection runs on your own computer. Use the **Claude desktop app on the machine where the apps are installed**. It does not work from a phone or the website alone.

---

## 🚀 Install

**1. Download** this repository: green **Code** button → **Download ZIP** → unzip.

**2. Run the one-time setup** (double-click):

| Windows | Mac |
|---|---|
| `install/install-windows.bat` | `install/install-mac.command` <br><sub>If macOS refuses: right-click → Open</sub> |

It installs [uv](https://docs.astral.sh/uv/), the small helper that runs the connection, and copies the Rhino and Revit add-ons to an `ArchApps` folder in your home folder. Nothing is deleted, and it is safe to run again.

**3. Add the plugin to Claude.** Upload the `architecture-apps.plugin` file, or in Claude Code:

```
/plugin install architecture-apps --marketplace SeanRegev/architecture-apps-mcp
```

**4. Restart** the Claude desktop app completely, then say:

> **"Connect my architecture apps"**

Claude checks what is reachable and walks you through the rest.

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

**Mac:** AutoCAD for Mac has no live connection. Claude prepares a script, you type `APPLOAD` and choose it, and Claude reads the result.

**AutoCAD LT** cannot be connected on any computer.

</details>

<details>
<summary><b>Rhino</b> — start one script</summary>

<br>

1. In Rhino type `RunPythonScript` and press Enter.
2. Choose `ArchApps/bridges/rhino/arch_apps_rhino_bridge.py`.
3. The command line shows **"ArchApps bridge is running"**.

Run the same script again to switch it off.

**Start it automatically:** Tools → Options (Mac: Rhino → Settings) → General → *Run these commands every time Rhino starts*, and paste:

```
_-RunPythonScript "FULL PATH TO arch_apps_rhino_bridge.py"
```

</details>

<details>
<summary><b>Revit</b> — pyRevit + extension (Windows)</summary>

<br>

1. Install [pyRevit](https://github.com/pyrevitlabs/pyRevit) (free) if the pyRevit tab is not already in Revit.
2. pyRevit tab → **Settings** → **Custom Extension Directories** → Add folder → choose `ArchApps/bridges/revit`.
3. In the same window: **Routes** → switch the Routes server on.
4. Save Settings and Reload, then restart Revit and open your project.

If Windows Firewall asks, allow access on private networks.

</details>

---

## 🧰 What Claude can do

22 tools under one connection named `arch-apps`.

### General
| Tool | What it does |
|---|---|
| `apps_status` | Which of the six apps are open and reachable right now |
| `backup_file` | Timestamped copy of a file, next to the original |

### AutoCAD
| Tool | What it does |
|---|---|
| `autocad_info` | Drawing name, path, units, layouts, counts |
| `autocad_layers` | Every layer with colour, on/frozen/locked, linetype |
| `autocad_entities` | Entity counts by type and by layer |
| `autocad_run_lisp` | Run AutoLISP and get the result back |
| `autocad_run_commands` | Type command lines, like a `.scr` script |
| `autocad_read_result` | Read a result after you ran a script by hand (Mac) |
| `autocad_open` | Open a DWG or DXF |

### Rhino
| Tool | What it does |
|---|---|
| `rhino_info` | Document name, path, units, object and layer counts |
| `rhino_layers` | Layers with colour, visibility, lock, object count |
| `rhino_run_python` | Run Python inside Rhino (one Undo step) |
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

### Illustrator · InDesign · Photoshop
| Tool | What it does |
|---|---|
| `adobe_info` | Document name, size, layers, artboards or pages |
| `adobe_run_script` | Run a script in the chosen app and get the result back |
| `adobe_open` | Open SVG, PDF, AI, PSD, PNG, INDD, IDML… |

### Skills included

| Skill | Purpose |
|---|---|
| `architecture-apps` | How Claude works in each app: read first, preview, back up, verify. Includes the studio's drawing standards (1 unit = 1 cm, layer names, wall fills, Hebrew text handling) and tested patterns per app. |
| `connect-apps` | Step-by-step setup and troubleshooting, in plain language. |

---

## 🛡️ Safety

| | |
|---|---|
| 👀 **Reads first** | Claude inspects the file and confirms it is the one you mean. |
| 💬 **Says what will change** | One line before any change; a preview (first 10 + count) before batch changes. |
| 🚫 **Deletes are blocked** | Scripts that look like they delete, purge or close without saving are refused until you say yes. |
| 💾 **Backups** | A timestamped copy before the first change to a saved file. |
| ↩️ **Undo** | Rhino and Revit changes are a single Undo step. |
| 📝 **Activity log** | Everything run is written to `ArchApps/logs/activity.log`. |
| 🔒 **Local only** | Rhino and Revit listen on this computer only (`127.0.0.1`). |
| 🔍 **Look-only mode** | Set `ARCH_APPS_READ_ONLY=1` to switch off all changes. |

> [!WARNING]
> The delete block is a pattern check, not a sandbox. Scripts run inside your apps with your own permissions, so an unusual script could get past it. Keep backups of important projects.
>
> pyRevit Routes has no password of its own. If that worries you on a shared or public network, keep Routes switched off when you are not using it.

---

## ⚙️ How it works

```mermaid
flowchart LR
    C["Claude<br/>desktop app"] -->|MCP| S["arch-apps server<br/>(Python, on your computer)"]
    S -->|"COM (Windows)"| A["AutoCAD"]
    S -->|"local socket"| RB["Rhino bridge script"] --> R["Rhino"]
    S -->|"local HTTP"| PR["pyRevit Routes<br/>+ ArchApps extension"] --> RV["Revit"]
    S -->|"COM (Windows)<br/>AppleScript (Mac)"| AD["Illustrator<br/>InDesign<br/>Photoshop"]
```

| App | How Claude reaches it |
|---|---|
| AutoCAD | Windows automation (COM). On Mac: script files you load with APPLOAD. |
| Rhino | A small script inside Rhino that runs requests on Rhino's main thread. |
| Revit | A pyRevit extension using pyRevit Routes, running inside the Revit session. |
| Adobe apps | ExtendScript, sent through COM on Windows or AppleScript on Mac. |

---

## 🩺 Troubleshooting

| What happens | What to do |
|---|---|
| Claude has no `arch-apps` tools | Run the installer, then quit and reopen the Claude desktop app. |
| An app "isn't open" but it is | It was opened as administrator, or a second copy is running. Close extras and open normally. |
| "Busy" or "didn't answer" | A command or dialog is waiting in the app. Press Esc or answer the dialog. |
| Rhino not connected after a restart | Start the bridge again, or set the startup command. |
| Revit: "extension isn't loaded" | Add the extension folder in pyRevit Settings and reload. |
| Revit not connected at all | Switch Routes on in pyRevit Settings and restart Revit. |
| Mac: "blocked Claude from controlling" | System Settings → Privacy & Security → Automation. |
| Tools missing on Mac after installing | Run the Mac installer again and restart the app. |

Or just ask Claude: **"Why can't you see my Revit?"**

---

## 🧑‍💻 For developers

<details>
<summary><b>Project layout</b></summary>

```
.claude-plugin/        plugin manifest + marketplace file (the repo installs directly)
.mcp.json              starts the server:  uvx --from ./server arch-apps-mcp
server/                the MCP server (Python)
  src/arch_apps_mcp/
    server.py          the 22 tools
    autocad.py         COM automation; file-based fallback on Mac
    rhino.py           client for the Rhino bridge (local socket)
    revit.py           client for the Revit bridge (pyRevit Routes)
    adobe.py           ExtendScript through COM or AppleScript
    util.py            delete guard, activity log, backups
bridges/
  rhino/               script that runs inside Rhino
  revit/               pyRevit extension that runs inside Revit
skills/                instructions for Claude
install/               one-time setup scripts
tests/                 tests that run without the apps
```

</details>

<details>
<summary><b>Settings</b></summary>

| Environment variable | Default | Purpose |
|---|---|---|
| `ARCH_APPS_HOME` | `~/ArchApps` | Folder for scripts, logs and add-ons |
| `ARCH_APPS_RHINO_PORT` | `47820` | Port of the Rhino bridge |
| `ARCH_APPS_REVIT_URL` | `http://127.0.0.1:48884/arch-apps` | Address of the Revit bridge |
| `ARCH_APPS_READ_ONLY` | off | Set to `1` to switch off all changes |

Set them in the `env` block of `.mcp.json`.

</details>

<details>
<summary><b>Run the tests</b></summary>

```
uv run --no-project --with ./server --with pytest python -m pytest tests -q
```

30 tests. They cover the server over stdio, the delete guard, the real Rhino bridge file against a stand-in for Rhino, the Revit client against a stand-in web address, the Mac AppleScript path, and the script wrapper used for the Adobe apps. The same tests run on GitHub Actions for Windows, Mac and Linux.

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

- **Not yet proven on real apps.** The tests cannot open AutoCAD, Rhino, Revit or the Adobe apps, so the live paths need a first run on a real machine. Expect rough edges in v0.1, and please report what breaks.
- **AutoCAD on Mac** is file-based, and **AutoCAD LT** is not supported.
- **Revit** needs pyRevit and exists only on Windows.
- **Grasshopper** definitions are not edited; Claude builds the geometry in Rhino or describes the definition.
- **Dialogs** in any app (missing fonts, warnings) pause the connection until you answer them.
- The apps share **files, not a live link** between each other: Rhino → DWG → AutoCAD → PDF → Illustrator.

---

<div align="center">
<sub>Built with Claude · v0.1.0</sub>
</div>
