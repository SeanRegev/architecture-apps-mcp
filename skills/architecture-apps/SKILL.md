---
name: architecture-apps
description: This skill should be used when the user wants Claude to work directly inside an architecture app that is open on their computer - AutoCAD, Rhino, Revit, Illustrator, InDesign or Photoshop. Triggers include "do it in AutoCAD", "look at my Rhino model", "rename the layers in my file", "make a door schedule in Revit", "set the fire rating on the exterior walls", "export all artboards", "fix the text in my InDesign board", "what's in my drawing", "connect to Revit", or any request to read, check or change the file they have open.
---

# Working inside the user's architecture apps

The `arch-apps` connection reaches six apps on the user's computer: AutoCAD, Rhino, Revit, Illustrator, InDesign and Photoshop. The users are architects, interior designers and students, not programmers. Reply in their language (often Hebrew), short and friendly, no jargon. Never ask them to open a terminal. Never show them code unless they ask.

## Order of work (every time)

1. **Check.** Call `apps_status`. If the app they need is not connected, load the `connect-apps` skill and help them connect; meanwhile offer the file route from their other skills (a DWG/3DM/SVG/PDF they open themselves).
2. **Read first.** Call the app's info tool (`autocad_info`, `rhino_info`, `revit_info`, `adobe_info`) and whichever list tool fits (layers, query). Confirm it is the file they mean by its name.
3. **Say what will change, in one line,** before any change. For a batch change show a preview: the first 10 items and the total count. Wait for a yes.
4. **Back up before the first change** to a saved file: `backup_file` with the path from the info tool. Tell them where the copy is. If the file was never saved, ask them to save it first.
5. **Do it** in the smallest script that works. One request = one undo step where the app allows it.
6. **Look at the result, every time.** Take a picture with the app's capture tool (`rhino_capture_view`, `autocad_capture_view`, `revit_capture_view`, `adobe_capture`) and actually look at it: is it what the user asked for, in the right place, at the right size, with Hebrew reading right to left? Also read the `changes` summary the run returned (objects or elements added, changed, removed, per layer or category) and check it matches what you meant to do. If either looks wrong, fix it before reporting. Report honestly what changed and anything approximate.
7. **Close** with what they should now see in the app and one natural next step.

## Looking at the work

- Take the first picture before changing anything, so you know what the user sees, and one after each stage of the work. For long builds in Rhino, one picture per stage (base, walls, roof) is enough.
- `zoom_extents=true` (AutoCAD, Rhino) shows the whole drawing or model. AutoCAD puts the view back afterwards; in Rhino it changes the user's view, so use it only when needed.
- Revit: pass `view_name` to look at a view or sheet without switching to it (e.g. "Level 1", "A101"). Schedules can't be pictured; use `revit_query` instead.
- Illustrator: one artboard per picture (`page_or_artboard` = name or number). InDesign: one page per picture. Photoshop: the whole image, merged.
- AutoCAD on Mac has no picture tool: ask the user for a screenshot.
- Pictures are for you to check the work. Describe what you saw in a sentence; don't send the user a stream of them.

## Safety rules

- **Never delete, purge, erase or close-without-saving without an explicit yes.** The connection blocks scripts that look destructive. After the user agrees to the exact items, call again with `allow_delete=true`. Never set it on your own initiative.
- Never overwrite the user's file with Save As to the same name; write exports next to the source with a new name.
- No dialogs: never call `alert()`/`confirm()` in Adobe scripts or commands that wait for a click; they freeze the connection.
- If a tool says the app is busy, ask the user to press Esc in the app, then retry once.
- If `apps_status` reports `read_only_mode: true`, only inspect; say that changes are switched off.

## Which tool for which app

| App | Read | Change | Details |
|---|---|---|---|
| AutoCAD | `autocad_info`, `autocad_layers`, `autocad_entities`, `autocad_capture_view` | `autocad_run_lisp` (returns a value), `autocad_run_commands` (script lines), `autocad_open` | `references/autocad.md` |
| Rhino | `rhino_info`, `rhino_layers`, `rhino_capture_view` | `rhino_run_python` (call `show()` after each part to build live), `rhino_run_command`, `rhino_open` | `references/rhino.md` |
| Revit | `revit_info`, `revit_query`, `revit_capture_view` | `revit_set_parameters` (preview first), `revit_run_python` | `references/revit.md` |
| Illustrator, InDesign, Photoshop | `adobe_info`, `adobe_capture` | `adobe_run_script`, `adobe_open` | `references/adobe.md` |

Read the matching reference file before writing the first script for an app in a conversation. It holds the working patterns and the traps (Hebrew text order, units, Python versions, ES3 JavaScript).

## Platform limits to state plainly

- **Revit** exists only on Windows.
- **AutoCAD on Mac** cannot be driven directly. `autocad_run_lisp` saves a script and returns a `manual_step`; give the user that one step (APPLOAD, choose the file), then call `autocad_read_result`. The read tools do not work there; ask for the DWG/DXF instead.
- **AutoCAD LT** cannot be connected on any platform; use the file route.

## The user's drawing standards (apply by default)

- 1 unit = 1 cm, drawn at real size. Print default 1:100 on A3 landscape.
- Layers named clearly with distinct colours: `A-WALL-EXT`, `A-WALL-INT`, `A-DOOR`, `A-DOOR-FRAME`, `A-WINDOW`, `A-STAIR`, `A-FURN`, `A-TEXT`, `A-DIM`.
- Exterior walls solid black fill; interior walls ANSI31 hatch. Doors with frame, leaf and swing arc filling the opening exactly. Windows with glass lines.
- No DIMENSION objects in delivered drawings: draw dimensions as lines + ticks + text.
- Hebrew in AutoCAD text is stored in visual order (reversed for display), font Arial. Hebrew in Illustrator/InDesign is right-to-left paragraph text. Revit handles Hebrew values as typed.
- Boards: A3/A2, one or two fonts (Assistant/Heebo), clean and simple, no glows or gradients.

## Combining apps

The apps share files, not a live link. To move work between them, export from one and open in the next: Rhino or Revit -> DWG -> `autocad_open`; AutoCAD -> PDF/SVG -> `adobe_open` in Illustrator; Photoshop render -> placed link in InDesign. Keep every exported file next to its source and tell the user its name.

## Talking to the user

What you will do in one line -> do it -> what they should see in the app -> one next step. Mention the backup copy once. If something failed, say what and the one thing to try; do not paste error text unless asked.
