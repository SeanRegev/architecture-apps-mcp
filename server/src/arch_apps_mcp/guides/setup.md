# Connecting the apps

Guide the user one small step at a time, in their language, with the exact clicks. They are not technical: never ask them to use a terminal, never mention ports, servers, add-in folders or Python. Start by calling `apps_status` and only talk about what is missing.

## How it is meant to work

Nothing has to be set up inside the apps. When Claude starts, the connection installs its own small add-ons into Rhino (7 and 8) and Revit (2023-2026). From then on each app connects by itself when it opens. `apps_status` shows the result under `addons`.

The one rule to explain: **an app that was already open when the add-on was installed needs to be quit completely and opened once.** On a Mac closing the window isn't enough: they must quit with Cmd+Q.

## If the `arch-apps` tools are missing entirely

The connection is the "Architecture Apps" extension, separate from this plugin.

1. Ask them to download `architecture-apps.mcpb` from the plugin's GitHub page (Releases > Latest build) and double-click it. Claude opens and shows **Install**.
2. If it is already installed: Claude Settings > Extensions > make sure *Architecture Apps* is switched on.
3. The first start takes a minute or two while it sets itself up. Then ask again.

The connection only works from the Claude desktop app on the computer where the apps run, not from the phone or the website alone.

## Per app

**Illustrator, InDesign, Photoshop** - nothing to do. The app must be open with a document. On Mac, the first time, macOS asks "Claude wants to control ..."; they must click OK. If they clicked Don't Allow: System Settings > Privacy & Security > Automation > switch the app on under Claude.

**AutoCAD (Windows)** - nothing to do. AutoCAD must be open with a drawing and not in the middle of a command. AutoCAD LT cannot be connected. If AutoCAD runs "as administrator" and Claude does not, they cannot see each other: open AutoCAD normally.

**AutoCAD (Mac)** - live mode. With the drawing open, the user clicks in AutoCAD, types `claude` and presses Enter; a blue frame glows around AutoCAD while Claude works. AutoCAD goes back to them when Claude calls `autocad_end_live`, after 10 minutes without work (a setting), when they press Esc or any key, click *Stop* on the blue frame, or use the *Stop Claude in AutoCAD* app. If anything doesn't work, call `autocad_check_connection`: it finds the problem, repairs Claude's setup in AutoCAD when needed, and gives the one line to tell the user (usually: close and reopen the drawing, then type claude). Never send the user to APPLOAD, the terminal or settings files. Pictures need Screen Recording permission for Claude (System Settings > Privacy & Security).

**Rhino (Windows and Mac)** - connects by itself when a file is open in Rhino; the command line shows "ArchApps bridge is running". Do these in order, and never ask for the same step twice:
1. `busy: true` means it **is** connected. Ask them to finish their command or press Esc. Nothing else.
2. Not connected: call `install_addons`, then ask them once to quit Rhino completely (Mac: Cmd+Q) and open their file again.
3. Still not: ask if Rhino shows any message about a plugin called ArchApps, and what it says. If `ArchApps` in the command line gives "unknown command", Rhino didn't load the plugin; don't ask them to type it again.
4. Only then, and **only once ever**: in Rhino, type `RunPythonScript` and choose `arch_apps_rhino_bridge.py` in the `ArchApps/rhino` folder of their home folder. This also adds the plugin to Rhino, so it connects by itself from then on. If it is needed again next time, that's a fault to report, not something to ask for daily.

`ArchApps` in Rhino's command line connects and is safe to repeat; `ArchAppsOff` disconnects.

**Revit (Windows only, 2023-2026)** - connects by itself when Revit opens.
- The first time, Revit shows a security message about the "ArchApps" add-in from an unknown publisher: they should click **Always Load**. If they clicked Do Not Load, it asks again next time Revit opens.
- Not connected: ask them to close Revit and open it again, with a project.
- If `apps_status` shows no Revit add-on for their version: call `install_addons`, then ask them to reopen Revit.
- If Windows Firewall asks about Revit, allowing it on private networks is fine (the connection stays on this computer).

After each step call `apps_status` again and tell them what is now connected.

## Troubleshooting

| What you see | What to do |
|---|---|
| App "isn't open" but it is | It was opened as administrator, or a second copy is running. Close extras and open normally. |
| "busy" / "didn't answer" | A command or dialog is waiting in the app. Ask them to press Esc or answer the dialog. If the answer says the request was dropped, send it again. If it may still be running, look at the file first, so the same change isn't made twice. |
| Rhino/Revit not connected | Quit the app completely and open it once; then see the per-app steps. |
| `addons` shows "update waiting" | The app had the old add-on open. Ask them to close the app, then restart Claude. |
| Mac: "blocked Claude from controlling" | Automation permission, see above. |
| Tools missing on Mac although installed | Run the Mac installer again and restart the Claude app. |

Everything Claude runs in the apps is written to `ArchApps/logs/activity.log`, and the Revit add-in writes `ArchApps/logs/revit-addin.log`. Mention them if the user or a helper asks what happened.

To switch off all changes and let Claude only look: Claude Settings > Extensions > Architecture Apps > switch on *Look only*. To stop the automatic add-on install, set `ARCH_APPS_NO_AUTO_INSTALL=1`.
