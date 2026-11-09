---
name: connect-apps
description: This skill should be used when the user wants to set up, check or fix the connection between Claude and their architecture apps. Triggers include "connect Claude to AutoCAD/Rhino/Revit/Photoshop/Illustrator/InDesign", "set up the architecture plugin", "why can't you see my Revit", "Rhino isn't connected", "the connection stopped working", or when an arch-apps tool reports that an app is not connected.
---

# Connecting the apps

Guide the user one small step at a time, in their language, with the exact clicks. They are not technical: never ask them to use a terminal, never mention ports, servers or Python. Start by calling `apps_status` and only walk through what is missing.

## If the `arch-apps` tools are missing entirely

The helper program that runs the connection ("uv") is not installed, or the Claude desktop app has not been restarted since installing the plugin.

1. Ask them to open the plugin's GitHub page, download it as a ZIP (green **Code** button > **Download ZIP**) and unzip it.
2. Windows: double-click `install/install-windows.bat`. Mac: double-click `install/install-mac.command` (if macOS refuses, right-click > Open).
3. Quit the Claude desktop app completely and open it again.

The installer also copies the Rhino and Revit add-ons to a folder named `ArchApps` in their home folder (`C:\Users\<name>\ArchApps\bridges` or `/Users/<name>/ArchApps/bridges`).

The connection only works from the Claude desktop app on the computer where the apps run, not from the phone or the website alone.

## Per app

**Illustrator, InDesign, Photoshop** - nothing to install. The app must be open with a document. On Mac, the first time, macOS asks "Claude wants to control ..."; they must click OK. If they clicked Don't Allow: System Settings > Privacy & Security > Automation > switch the app on under Claude.

**AutoCAD (Windows)** - nothing to install. AutoCAD must be open with a drawing and not in the middle of a command. AutoCAD LT cannot be connected. If AutoCAD runs "as administrator" and Claude does not, they cannot see each other: open AutoCAD normally.

**AutoCAD (Mac)** - no live connection exists. Explain once: Claude prepares a script, they load it with APPLOAD, Claude reads the result.

**Rhino (Windows and Mac)**
1. In Rhino type `RunPythonScript` and press Enter.
2. Choose `arch_apps_rhino_bridge.py` in `ArchApps/bridges/rhino`.
3. Rhino's command line shows "ArchApps bridge is running".
To start it automatically with Rhino: Tools > Options (Mac: Rhino > Settings) > General > "Run these commands every time Rhino starts", and paste
`_-RunPythonScript "FULL PATH TO arch_apps_rhino_bridge.py"` (give them the full path for their computer).
Running the script a second time switches the bridge off.

**Revit (Windows only)**
1. Install pyRevit (free) from the pyRevit website if the pyRevit tab is not already in Revit. Search the web for the current installer page rather than guessing the link.
2. In Revit: pyRevit tab > Settings > **Custom Extension Directories** > Add folder > choose `ArchApps/bridges/revit` (the folder that contains `ArchApps.extension`).
3. In the same Settings window: **Routes** > switch on the Routes server. Save Settings and Reload.
4. Restart Revit and open the project. If Windows Firewall asks, allow access on private networks.

After each step call `apps_status` again and tell them what is now connected.

## Troubleshooting

| What you see | What to do |
|---|---|
| App "isn't open" but it is | It was opened as administrator, or it is a second copy. Close extras and open normally. |
| "busy" / "didn't answer" | A command or dialog is waiting in the app. Ask them to press Esc or answer the dialog. |
| Rhino not connected after restart | The bridge was not started; repeat RunPythonScript or set the startup command. |
| Revit: "extension isn't loaded" | Step 2 missing or pyRevit not reloaded. |
| Revit not connected at all | Routes is off (step 3), or Revit was not restarted. |
| Mac: "blocked Claude from controlling" | Automation permission, see above. |
| Tools missing on Mac although installed | The desktop app cannot find the helper. Ask them to run the Mac installer again and restart the app. |

Everything Claude runs in the apps is written to `ArchApps/logs/activity.log`. Mention it if they ask what was done.

To switch off all changes and let Claude only look, the user (or whoever helps them) sets the environment variable `ARCH_APPS_READ_ONLY=1` in the plugin's connection settings.
