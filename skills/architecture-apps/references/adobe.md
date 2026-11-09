# Illustrator, InDesign and Photoshop patterns

Works on Windows and Mac with the app open; nothing to install inside the apps. `adobe_run_script(app, code)` runs ExtendScript. The code is the **body of a function**: end with `return value;`. Plain objects, arrays, strings and numbers come back as data.

**ExtendScript is old JavaScript (ES3)**: use `var`, `function`, string concatenation. No `let`/`const`, arrow functions, template strings, `JSON`, `Array.map/forEach`. Never call `alert()`, `confirm()` or `prompt()`.

## Illustrator

```javascript
// layers with item counts
var d = app.activeDocument, out = [];
for (var i = 0; i < d.layers.length; i++)
  out.push({name: d.layers[i].name, items: d.layers[i].pageItems.length, visible: d.layers[i].visible});
return out;
```

```javascript
// rename layers and export every artboard as PDF next to the file
var d = app.activeDocument, folder = d.fullName.parent, made = [];
for (var i = 0; i < d.artboards.length; i++) {
  var o = new PDFSaveOptions(); o.artboardRange = String(i + 1);
  var f = new File(folder + "/" + d.artboards[i].name + ".pdf");
  d.saveAs(f, o); made.push(f.fsName);
}
return made;
```
`saveAs` switches the open document to the PDF. Remember the original path and reopen it afterwards with `adobe_open`, or use `d.exportFile` for PNG/SVG, which leaves the document alone.

Sizes are in points: mm x 2.834645. A3 = 1190.55 x 841.89 pt.

## InDesign

```javascript
// change every paragraph in style "Caption" to a font, report how many
var d = app.activeDocument, n = 0;
var st = d.paragraphStyles.itemByName("Caption");
if (!st.isValid) return "No style named Caption";
st.appliedFont = "Assistant"; st.pointSize = 9;
return "Updated style Caption";
```

```javascript
// place every image in a folder, one per page, fitted to the margins
var d = app.activeDocument, files = Folder("C:/boards/images").getFiles(/\.(jpg|png|tif|psd)$/i), n = 0;
for (var i = 0; i < files.length; i++) {
  var pg = i < d.pages.length ? d.pages[i] : d.pages.add();
  var b = pg.bounds, m = pg.marginPreferences;
  var r = pg.rectangles.add({geometricBounds: [b[0] + m.top, b[1] + m.left, b[2] - m.bottom, b[3] - m.right]});
  r.place(files[i]); r.fit(FitOptions.PROPORTIONALLY); r.fit(FitOptions.CENTER_CONTENT); n++;
}
return n;
```

```javascript
// print-ready PDF next to the file
var d = app.activeDocument;
var f = new File(d.filePath + "/" + d.name.replace(/\.indd$/i, "") + "_print.pdf");
d.exportFile(ExportFormat.PDF_TYPE, f, false, app.pdfExportPresets.itemByName("[High Quality Print]"));
return f.fsName;
```

Hebrew: set `paragraphDirection = ParagraphDirectionOptions.RIGHT_TO_LEFT_DIRECTION` and `composer = "Adobe World-Ready Paragraph Composer"` on the paragraph style. Bleed for a print shop: 3 mm (`d.documentPreferences.documentBleedTopOffset` etc.).

## Photoshop

```javascript
// document facts for print
var d = app.activeDocument;
return {name: d.name, px: [d.width.as("px"), d.height.as("px")], dpi: d.resolution,
        print_cm_at_300: [d.width.as("px") / 300 * 2.54, d.height.as("px") / 300 * 2.54]};
```

```javascript
// save a flattened PNG copy next to the file (the PSD is untouched)
var d = app.activeDocument, f = new File(d.path + "/" + d.name.replace(/\.[^.]+$/, "") + "_copy.png");
d.saveAs(f, new PNGSaveOptions(), true);   // true = save as a copy
return f.fsName;
```

Never upscale silently: if an image is too small for the print size at 300 dpi, say so and ask.

## Traps

- An unsaved document has no path (`fullName`/`filePath`/`path` throw). `adobe_info` shows "(not saved yet)"; ask the user to save first.
- `.remove()`, `removeAll()` and closing with `SaveOptions.DONOTSAVECHANGES` are blocked until the user agrees and you pass `allow_delete=true`. Prefer hiding a layer (`visible = false`).
- Paths: forward slashes on both platforms (`C:/Users/...`, `/Users/...`).
- Mac, first use: macOS asks the user to allow Claude to control the app. If a tool reports that macOS blocked it, send them to System Settings > Privacy & Security > Automation.
- A modal dialog in the app (missing fonts, missing links, colour profile) blocks the script. Ask the user to answer it and retry.
- Colours: tell the user when a file is RGB and they are sending it to a print shop that needs CMYK.
