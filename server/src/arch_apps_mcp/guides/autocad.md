# AutoCAD patterns

Windows with full AutoCAD only. Prefer `autocad_run_lisp`: it returns the value of the last form and reports errors. Use `autocad_run_commands` for plain command sequences.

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
; make the standard layers (name, ACI colour)
(foreach l '(("A-WALL-EXT" 7) ("A-WALL-INT" 8) ("A-DOOR" 6) ("A-DOOR-FRAME" 6)
             ("A-WINDOW" 5) ("A-STAIR" 3) ("A-FURN" 30) ("A-TEXT" 2) ("A-DIM" 1))
  (command "_.-LAYER" "_M" (car l) "_C" (cadr l) (car l) ""))
(setvar "CLAYER" "0")
```

```lisp
; rename layers by prefix, return how many
(vl-load-com)
(setq n 0)
(vlax-for l (vla-get-layers (vla-get-activedocument (vlax-get-acad-object)))
  (if (wcmatch (strcase (vla-get-name l)) "WALL*")
    (progn (vla-put-name l (strcat "A-" (vla-get-name l))) (setq n (1+ n)))))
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
