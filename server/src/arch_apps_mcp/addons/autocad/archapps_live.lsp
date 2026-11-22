;; >>> ArchApps for Claude (added automatically; it is replaced on updates, edit outside these lines)
;; Type claude in AutoCAD to let Claude work in this drawing live. Press Esc (or any key) to stop.
;; Uses only AutoLISP that AutoCAD for Mac supports (no vla-/vlax-/vlr- functions).
(setq *aa-dir* "{DIR}")

(defun aa-write (name text / f)
  (if (setq f (open (strcat *aa-dir* name) "w"))
    (progn (princ text f) (close f))
  )
)

(defun aa-log (msg / f)
  ;; A short log of what live mode did, so Claude can explain a problem in plain words.
  (if (setq f (open (strcat *aa-dir* "live.log") "a"))
    (progn (princ (strcat (rtos (getvar "CDATE") 2 6) " " msg "\n") f) (close f))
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
  ;; The busy file tells Claude the job is running, however long it takes. It goes when the
  ;; job is done, and when live mode stops (aa-end-files), so it never keeps the blue frame up.
  (setq *aa-job* id)
  (aa-write (strcat "job-" id ".busy") "1")
  (setq src (aa-read-all (strcat *aa-dir* "job-" id ".lsp")))
  (setq before (list (aa-entity-count) (aa-layer-count)))
  (setq res (vl-catch-all-apply
              (function (lambda () (eval (read (strcat "(progn " src " )")))))
              nil))
  (setq after (list (aa-entity-count) (aa-layer-count)))
  (if (setq f (open (strcat *aa-dir* "job-" id ".tmp") "w"))
    (progn
      (if (vl-catch-all-error-p res)
        (progn (princ "ERROR: " f) (princ (vl-catch-all-error-message res) f)
               (aa-log (strcat "job " id " error: " (vl-catch-all-error-message res))))
        (progn (prin1 (list res before after) f) (aa-log (strcat "job " id " done")))
      )
      (close f)
      (vl-file-rename (strcat *aa-dir* "job-" id ".tmp") (strcat *aa-dir* "job-" id ".result.txt"))
    )
  )
  (vl-file-delete (strcat *aa-dir* "job-" id ".busy"))
  (setq *aa-job* nil)
  ;; Esc during a job cancels the job: that is the user taking AutoCAD back.
  (if (and (vl-catch-all-error-p res)
           (wcmatch (strcase (vl-catch-all-error-message res)) "*CANCEL*"))
    (setq *aa-cancelled* T)
  )
)

;; Live mode ends by itself after a short time without work from Claude (default 600 s;
;; Claude writes the user's setting to idle.txt).
(defun aa-idle-days (/ v)
  (setq v (aa-first-line (strcat *aa-dir* "idle.txt")))
  (setq v (if v (atof v) 0.0))
  (if (< v 5.0) (setq v 600.0))
  (/ v 86400.0)
)

(defun aa-end-files (why)
  ;; Live mode is over: say why first (stopped.txt), then remove the heartbeat, the running
  ;; job's busy file and the stop request, so the blue frame goes at once.
  (aa-write "stopped.txt" why)
  (vl-file-delete (strcat *aa-dir* "live.txt"))
  (if *aa-job* (vl-file-delete (strcat *aa-dir* "job-" *aa-job* ".busy")))
  (setq *aa-job* nil)
  (vl-file-delete (strcat *aa-dir* "stop.txt"))
)

(defun aa-stopped ()
  (vl-file-delete (strcat *aa-dir* "live.txt"))
  (setq *aa-on* nil)
  (if (eq *error* aa-error) (setq *error* *aa-old-error*))
  (setvar "CMDECHO" 1)
  (princ "\nClaude is done. AutoCAD is yours again.")
  (princ)
)

(defun aa-stop-now (why / scr)
  ;; Starting another script ends the repeating one; that script only prints the goodbye.
  (setq *aa-stopping* T)
  (aa-log (strcat "stopped: " why))
  (aa-end-files why)
  (if (setq scr (findfile "archapps_stop.scr"))
    (command "_.SCRIPT" scr)
    (aa-stopped)
  )
)

;; A key press (Esc or any other) on Mac cuts the script's DELAY short instead of stopping
;; the script. aa-tick notes the time just before the wait and aa-after-wait checks right
;; after it: a wait much shorter than asked means the user pressed a key, so AutoCAD goes
;; back to them at once.
(defun aa-ms () (getvar "MILLISECS"))

(defun aa-after-wait (/ now)
  (setq now (aa-ms))
  (if (and (not *aa-stopping*) now *aa-wait-start* (< (- now *aa-wait-start*) 300))
    (aa-stop-now "key pressed")
  )
  (princ)
)

;; Esc while live mode's own code runs cancels the script without reaching aa-after-wait:
;; this error handler (only while live mode is on) still hands AutoCAD back cleanly.
(defun aa-error (msg)
  (if (eq *error* aa-error) (setq *error* *aa-old-error*))
  (if (not msg) (setq msg ""))
  (if (and *aa-on* (not *aa-stopping*))
    (progn
      (setq *aa-stopping* T)
      (aa-log (strcat "stopped: " msg))
      (aa-end-files (if (wcmatch (strcase msg) "*CANCEL*,*QUIT*,*EXIT*,*BREAK*") "key pressed" (strcat "error: " msg)))
      (aa-stopped)
    )
    (if *aa-old-error* (*aa-old-error* msg) (princ (strcat "\n; error: " msg)))
  )
  (princ)
)

(defun aa-tick ()
  (setq *aa-wait-start* nil)
  (if (not *aa-stopping*) (aa-tick-work))
  (princ)
)

(defun aa-tick-work (/ id why)
  (aa-write "live.txt" (strcat "3 " (rtos (getvar "DATE") 2 8)))
  (setq id (aa-first-line (strcat *aa-dir* "pending.txt")))
  (if (and id (/= id "") (/= id *aa-last*))
    (progn (setq *aa-last* id) (aa-run id) (setq *aa-last-work* (getvar "DATE")) (redraw))
  )
  (cond
    (*aa-cancelled* (aa-stop-now "key pressed during a step"))
    ((setq why (aa-first-line (strcat *aa-dir* "stop.txt")))
     (aa-stop-now (if (= why "app") "the Stop Claude app" (if (= why "button") "the Stop button" "Claude finished"))))
    ((> (- (getvar "DATE") *aa-last-work*) *aa-idle-days*)
     (aa-stop-now "no work from Claude for a while"))
    (T (setq *aa-wait-start* (aa-ms)))
  )
  (princ)
)

;; Live mode runs as an AutoCAD script that repeats itself (archapps_live.scr):
;; AutoCAD stays responsive and redraws between steps. It ends when Claude finishes,
;; after a while without work (idle.txt, default 600 s; Claude's health checks every 30 s count as work), or when the user presses a key.
(defun c:CLAUDE (/ scr f)
  (setq *aa-last* (aa-first-line (strcat *aa-dir* "pending.txt"))
        *aa-last-work* (getvar "DATE")
        *aa-idle-days* (aa-idle-days)
        *aa-wait-start* nil
        *aa-stopping* nil
        *aa-cancelled* nil
        *aa-job* nil
        *aa-on* T)
  (if (not (eq *error* aa-error)) (setq *aa-old-error* *error*))
  (setq *error* aa-error)
  (vl-file-delete (strcat *aa-dir* "stop.txt"))
  (vl-file-delete (strcat *aa-dir* "stopped.txt"))
  (if (setq f (open (strcat *aa-dir* "live.log") "w")) (close f))
  (if (setq scr (findfile "archapps_live.scr"))
    (progn
      (aa-log (strcat "started in " (getvar "DWGNAME")))
      (setvar "CMDECHO" 0)
      (princ "\nClaude is working in this drawing. Press Esc (or any key) to take over.")
      (command "_.SCRIPT" scr)
    )
    (progn
      (setq *aa-on* nil *error* *aa-old-error*)
      (aa-log "archapps_live.scr missing")
      (princ "\nClaude can't start here yet: part of its setup is missing. Tell Claude, it will repair it.")
    )
  )
  (princ)
)

(princ "\nClaude is ready: type claude to let it work in this drawing.")
(princ)
;; <<< ArchApps for Claude
