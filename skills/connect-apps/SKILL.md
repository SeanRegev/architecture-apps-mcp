---
name: connect-apps
description: This skill should be used when the user wants to set up, check or fix the connection between Claude and their architecture apps. Triggers include "connect Claude to AutoCAD/Rhino/Revit/Photoshop/Illustrator/InDesign", "set up the architecture plugin", "why can't you see my Revit", "Rhino isn't connected", "the connection stopped working", or when an arch-apps tool reports that an app is not connected.
---

# Connecting the apps

1. If the `arch-apps` tools are missing: the Architecture Apps extension isn't installed or is off. Ask the user to double-click `architecture-apps.mcpb` (GitHub page > Releases > Latest build) or switch it on in Claude Settings > Extensions, then restart Claude. The first start takes a minute or two.
2. Otherwise call `apps_status`, then `app_guide("setup")`, and follow it: one small step at a time, in the user's language, with exact clicks. Do every technical step yourself: never ask them to type a command, open a script or Python file, or use a terminal.
