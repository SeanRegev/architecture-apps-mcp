# AutoCAD patterns

Full AutoCAD on Windows or Mac (not LT). Prefer `autocad_run_lisp`: it returns the value of the last form, reports errors, and adds a `changes` summary. Use `autocad_run_commands` for plain command sequences.

## Mac: live mode

On a Mac every AutoCAD tool works only while **live mode** is on: the user types `CLAUDE` in AutoCAD's command line. While it is on, Claude's changes appear as they run and the user can't draw. End every reply that used AutoCAD with `autocad_end_live` to give AutoCAD back. Live mode also ends by itself about 90 seconds after the last change (a setting); the user can also stop it with the *Stop Claude in AutoCAD* app or Esc; next time, ask them to type CLAUDE again. Do the work in quick, consecutive steps.

- If a tool says live mode is off, ask in one line: "Click in AutoCAD and type CLAUDE, then Enter." Then retry.
- If AutoCAD says CLAUDE is unknown, the drawing was opened before setup: ask them to close and reopen it (and to click **Always Load** if AutoCAD asks about acaddoc.lsp).
- **Plain AutoLISP only.** AutoCAD for Mac has no `vla-`, `vlax-` or `vlr-` functions and no `vl-load-com`. Use `entget`/`entmod`/`entmake`, `tblnext`/`tblsearch`, `ssget`, `command`, `getvar`/`setvar`. `vl-catch-all-apply`, `vl-file-*`, `vl-string-*` and `vl-directory-files` are fine.
- The job runs as one expression: don't leave a `(command ...)` waiting for input (finish every prompt, use `""` for Enter), and don't use `getpoint`/`entsel` (no one is there to click).
- Pictures show just the AutoCAD window and need macOS Screen Recording permission for Claude once.

The Windows-only patterns below use `vla-`; on a Mac use the plain versions marked **Mac**.

## Reading

```lisp
; all text strings on a layer
(setq ss (ssget "_X" '((0 . "TEXT,MTEXT") (8 . "A-TEXT"))) i 0 out nil)
(if ss (repeat (sslength ss)
  (setq out (cons (cdr (assoc 1 (entget (ssname ss i)))) out) i (1+ i))))
out
```

```lisp
; drawing extents and units
(list (getvar "EXTMIN") (getvar "EXTMAX") (getvar "INSUNITS"))
```

## Changing

```lisp
; make the standard layers (name, ACI colour). These are the defaults: use the names and
; colours from office_standards when the office has its own.
(foreach l '(("A-WALL-EXT" 7) ("A-WALL-INT" 8) ("A-DOOR" 6) ("A-DOOR-FRAME" 6)
             ("A-WINDOW" 5) ("A-STAIR" 3) ("A-FURN" 30) ("A-TEXT" 2) ("A-DIM" 1))
  (command "_.-LAYER" "_M" (car l) "_C" (cadr l) (car l) ""))
(setvar "CLAYER" "0")
```

```lisp
; rename layers by prefix, return how many  (Windows)
(vl-load-com)
(setq n 0)
(vlax-for l (vla-get-layers (vla-get-activedocument (vlax-get-acad-object)))
  (if (wcmatch (strcase (vla-get-name l)) "WALL*")
    (progn (vla-put-name l (strcat "A-" (vla-get-name l))) (setq n (1+ n)))))
n
```

```lisp
; rename layers by prefix, return how many  (Mac, also works on Windows)
(setq n 0 l (tblnext "LAYER" T))
(while l
  (setq nm (cdr (assoc 2 l)))
  (if (wcmatch (strcase nm) "WALL*")
    (progn (command "_.-RENAME" "_LA" nm (strcat "A-" nm)) (setq n (1+ n))))
  (setq l (tblnext "LAYER")))
n
```

```lisp
; set every text to style Arial
(command "_.-STYLE" "HEB" "arial.ttf" 0 1 0 "_N" "_N")
(setq ss (ssget "_X" '((0 . "TEXT,MTEXT"))) i 0)
(if ss (repeat (sslength ss)
  (setq e (entget (ssname ss i)))
  (entmod (subst (cons 7 "HEB") (assoc 7 e) e)) (setq i (1+ i))))
(if ss (sslength ss) 0)
```

## Traps

- Units: check `INSUNITS` (5 = cm). Set with `(setvar "INSUNITS" 5)`; set `MEASUREMENT` to 1.
- In `autocad_run_commands`, a space is Enter. Layer or file names with spaces must go through LISP instead.
- Always prefix commands `_.` (English name, original definition) so they work in Hebrew or customised installs.
- Hebrew text: AutoCAD does not reorder. Reverse the string into visual order before writing it (numbers and Latin words keep their own order inside the line).
- `(command ...)` returns nil; end the script with the value to report.
- Never use ERASE, PURGE, LAYDEL, OVERKILL or `entdel` without the user's yes and `allow_delete=true`.
- Plot to PDF: `-PLOT` asks many questions and differs by version. Prefer exporting a DXF copy (`(command "_.SAVEAS" ...)` changes the active file, so use `(command "_.-EXPORT" ...)` or `_.DXFOUT` to a new name) and building the print PDF with the cad-print-sheets skill.
- If AutoCAD is mid-command, tools report "busy". Ask the user to press Esc.
