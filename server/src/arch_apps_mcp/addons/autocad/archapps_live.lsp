;; >>> ArchApps for Claude (added automatically; it is replaced on updates, edit outside these lines)
;; Type CLAUDE in AutoCAD to let Claude work in this drawing live. Press Esc to stop.
;; Uses only AutoLISP that AutoCAD for Mac supports (no vla-/vlax-/vlr- functions).
(setq *aa-dir* "{DIR}")

(defun aa-write (name text / f)
  (if (setq f (open (strcat *aa-dir* name) "w"))
    (progn (princ text f) (close f))
  )
)

(defun aa-first-line (path / f line)
  (if (and (findfile path) (setq f (open path "r")))
    (progn (setq line (read-line f)) (close f) line)
  )
)

(defun aa-read-all (path / f line out)
  (setq out "")
  (if (setq f (open path "r"))
    (progn
      (while (setq line (read-line f)) (setq out (strcat out line " ")))
      (close f)
    )
  )
  out
)

(defun aa-layer-count (/ n l)
  (setq n 0 l (tblnext "LAYER" T))
  (while l (setq n (1+ n) l (tblnext "LAYER")))
  n
)

(defun aa-entity-count (/ ss)
  (if (setq ss (ssget "_X" '((410 . "Model")))) (sslength ss) 0)
)

(defun aa-inc (k al / p)
  (if (setq p (assoc k al))
    (subst (cons k (1+ (cdr p))) p al)
    (cons (cons k 1) al)
  )
)

(defun aa-run (id / src res before after f)
  (setq src (aa-read-all (strcat *aa-dir* "job-" id ".lsp")))
  (setq before (list (aa-entity-count) (aa-layer-count)))
  (setq res (vl-catch-all-apply
              (function (lambda () (eval (read (strcat "(progn " src " )")))))
              nil))
  (setq after (list (aa-entity-count) (aa-layer-count)))
  (if (setq f (open (strcat *aa-dir* "job-" id ".tmp") "w"))
    (progn
      (if (vl-catch-all-error-p res)
        (progn (princ "ERROR: " f) (princ (vl-catch-all-error-message res) f))
        (prin1 (list res before after) f)
      )
      (close f)
      (vl-file-rename (strcat *aa-dir* "job-" id ".tmp") (strcat *aa-dir* "job-" id ".result.txt"))
    )
  )
)

;; Live mode ends by itself after a short time without work from Claude (default 90 s;
;; Claude writes the user's setting to idle.txt).
(defun aa-idle-days (/ v)
  (setq v (aa-first-line (strcat *aa-dir* "idle.txt")))
  (setq v (if v (atof v) 0.0))
  (if (< v 20.0) (setq v 90.0))
  (/ v 86400.0)
)

(defun aa-stopped ()
  (vl-file-delete (strcat *aa-dir* "live.txt"))
  (setvar "CMDECHO" 1)
  (princ "\nClaude live mode stopped. AutoCAD is yours again. Type CLAUDE to start it again.")
  (princ)
)

(defun aa-stop-now (/ scr)
  ;; Starting another script ends the repeating one; that script only prints the goodbye.
  (vl-file-delete (strcat *aa-dir* "stop.txt"))
  (if (setq scr (findfile "archapps_stop.scr"))
    (command "_.SCRIPT" scr)
    (aa-stopped)
  )
)

;; Esc on Mac cuts the script's DELAY short instead of stopping the script. A wait that
;; ended much earlier than 500 ms therefore means the user pressed a key: give AutoCAD back.
(defun aa-ms () (getvar "MILLISECS"))

(defun aa-esc-pressed (/ now)
  (setq now (aa-ms))
  (and now *aa-prev-ms* (< (- now *aa-prev-ms*) 350))
)

(defun aa-tick (/ id)
  (if (aa-esc-pressed) (progn (setq *aa-prev-ms* nil) (aa-stop-now)) (aa-tick-work))
  (princ)
)

(defun aa-tick-work (/ id)
  (aa-write "live.txt" (rtos (getvar "DATE") 2 8))
  (setq id (aa-first-line (strcat *aa-dir* "pending.txt")))
  (if (and id (/= id "") (/= id *aa-last*))
    (progn (setq *aa-last* id) (aa-run id) (setq *aa-last-work* (getvar "DATE")) (redraw))
  )
  (if (or (findfile (strcat *aa-dir* "stop.txt"))
          (> (- (getvar "DATE") *aa-last-work*) *aa-idle-days*))
    (aa-stop-now)
    (setq *aa-prev-ms* (aa-ms))
  )
  (princ)
)

;; Live mode runs as an AutoCAD script that repeats itself (archapps_live.scr):
;; AutoCAD stays responsive and redraws between steps. It ends when Claude finishes,
;; after a short idle time (idle.txt, default 90 s), or with Esc.
(defun c:CLAUDE (/ scr)
  (setq *aa-last* (aa-first-line (strcat *aa-dir* "pending.txt"))
        *aa-last-work* (getvar "DATE")
        *aa-idle-days* (aa-idle-days)
        *aa-prev-ms* nil)
  (vl-file-delete (strcat *aa-dir* "stop.txt"))
  (if (setq scr (findfile "archapps_live.scr"))
    (progn
      (setvar "CMDECHO" 0)
      (princ "\nClaude live mode is on: Claude's changes appear here as they happen. It ends by itself when Claude is done (or press Esc).")
      (command "_.SCRIPT" scr)
    )
    (princ "\nArchApps: archapps_live.scr is missing. Restart Claude to repair the setup.")
  )
  (princ)
)

(princ "\nArchApps: type CLAUDE to let Claude work in this drawing.")
(princ)
;; <<< ArchApps for Claude
