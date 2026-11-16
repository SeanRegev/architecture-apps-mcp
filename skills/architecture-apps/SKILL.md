---
name: architecture-apps
description: This skill should be used when the user wants Claude to work directly inside an architecture app on their computer - AutoCAD, Rhino, Revit, Illustrator, InDesign or Photoshop. Triggers include "do it in AutoCAD", "open my Rhino model", "look at my Rhino model", "rename the layers in my file", "make a door schedule in Revit", "set the fire rating on the exterior walls", "export all artboards", "fix the text in my InDesign board", "what's in my drawing", or any request to open, read, check or change a file in one of those apps.
---

# Working inside the user's architecture apps

The know-how lives in the `arch-apps` connection itself (the Architecture Apps extension), so it is the same with or without this plugin. This skill only makes sure Claude reaches for it early.

1. Call `apps_status` first. If the app isn't open, open it with `open_app`.
2. Follow the connection's instructions: read the office standards (`office_standards`), read first, say what will change, do it (backups are automatic), look at a picture of the result, report.
3. Before the first script for an app, call `app_guide` with that app (`autocad`, `rhino`, `revit`, `adobe`).
4. If the `arch-apps` tools are missing, the extension isn't installed or is switched off: ask the user to double-click `architecture-apps.mcpb` (from the plugin's GitHub page, Releases > Latest build), or switch it on under Claude Settings > Extensions.

Reply in the user's language (often Hebrew), short and friendly, no jargon, no code unless asked.
