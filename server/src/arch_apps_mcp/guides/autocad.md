# AutoCAD patterns

Full AutoCAD on Windows or Mac (not LT). Prefer `autocad_run_lisp`: it returns the value of the last form, reports errors, and adds a `changes` summary. Use `autocad_run_commands` for plain command sequences.

## Mac: live mode

On a Mac Claude connects by itself when you call an AutoCAD tool. Follow **The AutoCAD connection: rules** in the main instructions, and end every reply that used AutoCAD with `autocad_end_live`, so the user can draw again. They take it back any time with Esc.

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

```lisp
; how this office draws: (layer, kind, block / dimension style / text style and height) and how many
(setq ss (ssget "_X") i 0 seen nil)
(if ss (repeat (sslength ss)
  (setq e (entget (ssname ss i)) ty (cdr (assoc 0 e))
        what (cond ((= ty "INSERT") (cdr (assoc 2 e)))
                   ((= ty "DIMENSION") (cdr (assoc 3 e)))
                   ((member ty '("TEXT" "MTEXT")) (strcat (cdr (assoc 7 e)) " " (rtos (cdr (assoc 40 e)) 2 1)))
                   (T ""))
        k (list (cdr (assoc 8 e)) ty what) old (assoc k seen)
        seen (if old (subst (cons k (1+ (cdr old))) old seen) (cons (cons k 1) seen))
        i (1+ i))))
seen
```

Run that last one before the first change, and use the layers, blocks and styles it shows. A block called `*U12` is a dynamic block: insert it by copying one that is already there (`_.COPY`), so it keeps its options.

## Drawing natively

Real blocks, hatches and dimensions, made the way the user would make them. Define these helpers once per drawing (they work on Windows and Mac), then use them in short jobs. They make shapes directly, so snap settings and the current layer don't matter. **When the drawing has its own door block, layer or dimension style, use that instead of the ones here.**

```lisp
; helpers
(defun ar-layer (name color)
  (if (not (tblsearch "LAYER" name))
    (entmake (list '(0 . "LAYER") '(100 . "AcDbSymbolTableRecord") '(100 . "AcDbLayerTableRecord")
                   (cons 2 name) '(70 . 0) (cons 62 color) '(6 . "Continuous")))))
(defun ar-to-layer (e lay / d)
  (setq d (entget e))
  (entmod (subst (cons 8 lay) (assoc 8 d) d)))
(defun ar-line (a b lay)
  (entmake (list '(0 . "LINE") (cons 8 lay) (cons 10 a) (cons 11 b))))
(defun ar-poly (pts lay)
  (entmake (append (list '(0 . "LWPOLYLINE") '(100 . "AcDbEntity") (cons 8 lay) '(100 . "AcDbPolyline")
                         (cons 90 (length pts)) '(70 . 1))
                   (mapcar (function (lambda (p) (list 10 (car p) (cadr p)))) pts))))
; a wall piece: p = start, ang = direction, the thickness goes to the RIGHT of that direction.
; pat = "SOLID" (outside) or "ANSI31" (inside)
(defun ar-wall (p ang len th lay pat / q side e)
  (setq side (- ang (/ pi 2)) q (polar p ang len))
  (ar-poly (list p q (polar q side th) (polar p side th)) lay)
  (setq e (entlast))
  (if (= pat "SOLID")
    (command "_.-HATCH" "_P" "_SOLID" "_S" e "" "")
    (command "_.-HATCH" "_P" pat 2 0 "_S" e "" ""))
  (ar-to-layer (entlast) lay))
; door block for an opening w wide in a wall th thick (both real cm). Returns the block name.
(defun ar-door (w th / name c)
  (setq name (strcat "DOOR-" (rtos w 2 0) "x" (rtos th 2 0)) c (- w 10.0))
  (if (not (tblsearch "BLOCK" name))
    (progn
      (entmake (list '(0 . "BLOCK") (cons 2 name) '(70 . 0) '(10 0.0 0.0 0.0)))
      (ar-poly (list (list 0.0 0.0) (list 5.0 0.0) (list 5.0 (- th)) (list 0.0 (- th))) "A-DOOR-FRAME")
      (ar-poly (list (list (- w 5.0) 0.0) (list w 0.0) (list w (- th)) (list (- w 5.0) (- th))) "A-DOOR-FRAME")
      (ar-line (list 5.0 0.0 0.0) (list (- w 5.0) 0.0 0.0) "0")
      (ar-line (list 5.0 (- th) 0.0) (list (- w 5.0) (- th) 0.0) "0")
      (ar-poly (list (list 5.0 0.0) (list 9.0 0.0) (list 9.0 c) (list 5.0 c)) "0")
      (entmake (list '(0 . "ARC") '(8 . "0") '(10 5.0 0.0 0.0) (cons 40 c) '(50 . 0.0) (cons 51 (/ pi 2))))
      (entmake '((0 . "ENDBLK")))))
  name)
; window block: both wall faces, two glass lines, closed ends
(defun ar-window (w th / name)
  (setq name (strcat "WINDOW-" (rtos w 2 0) "x" (rtos th 2 0)))
  (if (not (tblsearch "BLOCK" name))
    (progn
      (entmake (list '(0 . "BLOCK") (cons 2 name) '(70 . 0) '(10 0.0 0.0 0.0)))
      (ar-poly (list (list 0.0 0.0) (list w 0.0) (list w (- th)) (list 0.0 (- th))) "0")
      (ar-line (list 0.0 (- 1.5 (/ th 2.0)) 0.0) (list w (- 1.5 (/ th 2.0)) 0.0) "0")
      (ar-line (list 0.0 (- -1.5 (/ th 2.0)) 0.0) (list w (- -1.5 (/ th 2.0)) 0.0) "0")
      (entmake '((0 . "ENDBLK")))))
  name)
; insert a block; flip = -1.0 mirrors it (hinge on the other side), else 1.0
(defun ar-put (name p ang flip lay)
  (entmake (list '(0 . "INSERT") (cons 8 lay) (cons 2 name) (list 10 (car p) (cadr p) 0.0)
                 (cons 41 flip) '(42 . 1.0) '(43 . 1.0) (cons 50 ang))))
(foreach l '(("A-WALL-EXT" 7) ("A-WALL-INT" 8) ("A-DOOR" 6) ("A-DOOR-FRAME" 6) ("A-WINDOW" 5)
             ("A-TEXT" 2) ("A-DIM" 1) ("A-AREA" 9))
  (ar-layer (car l) (cadr l)))
"ready"
```

```lisp
; a 500 cm inside wall, 20 thick, from (0,0) to the right, with a 90 door 100 from its start
(command "_.UNDO" "_BE")
(ar-wall '(0.0 0.0) 0.0 100.0 20.0 "A-WALL-INT" "ANSI31")
(ar-put (ar-door 90.0 20.0) '(100.0 0.0) 0.0 1.0 "A-DOOR")
(ar-wall '(190.0 0.0) 0.0 310.0 20.0 "A-WALL-INT" "ANSI31")
(command "_.UNDO" "_E")
"wall and door"
```

- **The door** is placed at the hinge corner of the opening, on the wall face it opens towards, and opens to the left of its direction. Hinge on the other side: place it at the other corner of the opening with `flip` -1.0. Opening to the other side of the wall: place it on the other face with the direction turned by `pi`. Look at the picture to confirm the swing.
- **An opening in a wall that exists:** the wall must end at both sides of it. Pull the end of the wall back to the opening with `_.STRETCH` (the hatch follows), add the rest of the wall as a second piece, then put the block in. Where walls meet, draw the corner as one outline (`ar-poly` with all the points), so no line crosses it.
- `_.UNDO _BE` and `_E` around a job make it one undo for the user.

```lisp
; move a wall 30 cm to the right with everything attached to it. c1, c2 = corners of a window that holds
; the whole wall with its doors, and only the ENDS of the walls that join it
(setq c1 '(480.0 -50.0) c2 '(540.0 450.0))
(command "_.ZOOM" "_E")
(command "_.STRETCH" "_C" "_non" c1 "_non" c2 "" "_non" '(0.0 0.0) "_non" '(30.0 0.0))
(command "_.ZOOM" "_P")
"moved"
```

Stretch is how an architect moves a wall: joining walls, hatches, blocks and dimensions follow together. Check first with `(ssget "_C" c1 c2)` what the window holds. Things on frozen, hidden or locked layers stay behind: say so. Then update room areas and labels, and move furniture that now stands in the wall.

```lisp
; a dimension style for 1:100 in cm, only when the drawing has none in use
(if (not (tblsearch "DIMSTYLE" "ARCH-100"))
  (progn
    (foreach v '(("DIMSCALE" 100.0) ("DIMTXT" 0.25) ("DIMTSZ" 0.1) ("DIMEXO" 0.2) ("DIMEXE" 0.1) ("DIMGAP" 0.08)
                 ("DIMTAD" 1) ("DIMTIH" 0) ("DIMTOH" 0) ("DIMDEC" 0) ("DIMLUNIT" 2) ("DIMZIN" 8))
      (setvar (car v) (cadr v)))
    (command "_.-DIMSTYLE" "_S" "ARCH-100")))
"ready"
```

```lisp
; a row of real dimensions along a wall: parts first, then the total further out
(defun ar-dim (a b at lay)
  (command "_.DIMLINEAR" "_non" a "_non" b "_non" at)
  (ar-to-layer (entlast) lay))
(setq was (getvar "DIMSTYLE"))
(command "_.-DIMSTYLE" "_R" "ARCH-100")
(setq xs '(0.0 100.0 190.0 500.0) y 60.0)
(mapcar (function (lambda (a b) (ar-dim (list a 0.0) (list b 0.0) (list a y) "A-DIM"))) xs (cdr xs))
(ar-dim (list (car xs) 0.0) (list (last xs) 0.0) (list (car xs) (+ y 50.0)) "A-DIM")
(if (tblsearch "DIMSTYLE" was) (command "_.-DIMSTYLE" "_R" was))
"dimensioned"
```

Use the style the drawing already uses instead of `ARCH-100`. Leave the measured number alone; never type over it.

```lisp
; room outline along the inner wall faces, with name and area label (text style and height from the drawing)
(defun ar-room (pts name at style h / area)
  (ar-poly pts "A-AREA")
  (command "_.AREA" "_O" (entlast))
  (setq area (/ (getvar "AREA") 10000.0))
  (entmake (list '(0 . "MTEXT") '(100 . "AcDbEntity") '(8 . "A-TEXT") '(100 . "AcDbMText")
                 (list 10 (car at) (cadr at) 0.0) (cons 40 h) '(71 . 5) (cons 7 style)
                 (cons 1 (strcat name "\\P" (rtos area 2 1) " m2"))))
  area)
(ar-room '((0.0 0.0) (500.0 0.0) (500.0 400.0) (0.0 400.0)) "Study" '(250.0 200.0) "Standard" 25.0)
```

The outline stays in the drawing as the source of the area: when a wall moves, stretch it too and write the new number in the label. Hide or switch off printing for `A-AREA` if the drawing doesn't show it.

**Sheets.** Copy one of the user's own layouts, so title block and page setup come along: `(command "_.-LAYOUT" "_C" "Sheet 1" "Sheet 2")`, then `(setvar "CTAB" "Sheet 2")`. In a sheet measured in mm with the drawing in cm, the view scale is `0.1xp` for 1:100, `0.2xp` for 1:50 and `0.02xp` for 1:500: `(command "_.MSPACE")`, `(command "_.ZOOM" "_C" "_non" centre "0.1xp")`, `(command "_.PSPACE")`. Lock the view afterwards (`_.MVIEW`, `_L`, `_ON`) and go back to the tab the user was on. Fill in the title block's own fields.

## Changing

```lisp
; make the standard layers (name, ACI colour)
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
- **Hebrew text: do what the drawing does.** Read a few Hebrew texts that are already there. Final letters (ם ן ץ ף ך) at the **end** of words mean it is stored as typed: write yours as typed too. Final letters at the **start** of words mean it is stored reversed: write yours reversed (numbers and Latin words keep their own order). If there is no Hebrew yet, write the first text reversed, take a picture and zoom in on it; if it reads backwards, write it as typed instead, and keep to what works for the rest of the drawing.
- The positions given to `command` follow the user's own axes. If `(getvar "WORLDUCS")` is 0, the drawing is turned: tell the user and don't draw until you've set `(command "_.UCS" "_W")`; restore theirs after with `(command "_.UCS" "_P")`.
- Put `"_non"` before every point in a `command`, so the user's snaps don't pull it away. Restore anything you set (current layer, tab, dimension style, view).
- `(command ...)` returns nil; end the script with the value to report.
- Never use ERASE, PURGE, LAYDEL, OVERKILL or `entdel` without the user's yes and `allow_delete=true`.
- Plot to PDF: `-PLOT` asks many questions and differs by version. Prefer exporting a DXF copy (`(command "_.SAVEAS" ...)` changes the active file, so use `(command "_.-EXPORT" ...)` or `_.DXFOUT` to a new name) and building the print PDF from that copy.
- If AutoCAD is mid-command, tools report "busy". Ask the user to press Esc.
