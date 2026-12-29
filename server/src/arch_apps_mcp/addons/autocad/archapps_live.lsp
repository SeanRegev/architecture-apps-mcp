;; >>> ArchApps for Claude (added automatically; it is replaced on updates, edit outside these lines)
;; Claude connects by itself: it opens a tiny helper drawing, which closes at once and connects in
;; the drawing the user was in (see aa-ring). Fallback: type claude. Press Esc (or any key) to stop.
;; Uses only AutoLISP that AutoCAD for Mac supports (no vla-/vlax-/vlr- functions).
(setq *aa-dir* "{DIR}")
;; Claude's own files are always named with their full folder: by name alone AutoCAD would first look next
;; to the drawing, and run a file with the same name that came with somebody's project.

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

(defun aa-step (msg / f)
  ;; How far connecting got. Unlike live.log it survives typing claude. Never drawing names or folders.
  (if (setq f (open (strcat *aa-dir* "knock.log") "a"))
    (progn (princ (strcat (rtos (getvar "CDATE") 2 6) " " msg "\n") f) (close f))
  )
  (princ)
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
  ;; The busy file tells Claude the job is running, however long it takes.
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
  ;; Whatever happened to Claude meanwhile, the step is over: the blue frame must not stay.
  (vl-file-delete (strcat *aa-dir* "job-" id ".busy"))
)

;; Live mode ends by itself after a short time without work from Claude (default 600 s;
;; Claude writes the user's setting to idle.txt).
(defun aa-idle-days (/ v)
  (setq v (aa-first-line (strcat *aa-dir* "idle.txt")))
  (setq v (if v (atof v) 0.0))
  (if (< v 5.0) (setq v 600.0))
  (/ v 86400.0)
)

(defun aa-stopped ()
  (vl-file-delete (strcat *aa-dir* "live.txt"))
  (setvar "CMDECHO" 1)
  (princ "\nClaude is done. AutoCAD is yours again.")
  (princ)
)

(defun aa-stop-now (why / scr)
  ;; Starting another script ends the repeating one; that script only prints the goodbye.
  (aa-log (strcat "stopped: " why))
  (aa-write "stopped.txt" why)
  (vl-file-delete (strcat *aa-dir* "stop.txt"))
  (setq *aa-stopping* T)
  (if (setq scr (findfile "{SUPPORT}archapps_stop.scr"))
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

(defun aa-tick ()
  (setq *aa-wait-start* nil)
  (if (not *aa-stopping*) (aa-tick-work))
  (princ)
)

(defun aa-tick-work (/ id why)
  (aa-write "live.txt" (strcat "2 " (rtos (getvar "DATE") 2 8)))
  (setq id (aa-first-line (strcat *aa-dir* "pending.txt")))
  (if (and id (/= id "") (/= id *aa-last*) (findfile (strcat *aa-dir* "job-" id ".lsp")))
    (progn (setq *aa-last* id) (aa-run id) (setq *aa-last-work* (getvar "DATE")) (redraw))
  )
  (cond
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
        *aa-stopping* nil)
  (vl-file-delete (strcat *aa-dir* "stop.txt"))
  (vl-file-delete (strcat *aa-dir* "stopped.txt"))
  (if (setq f (open (strcat *aa-dir* "live.log") "w")) (close f))
  (if (setq scr (findfile "{SUPPORT}archapps_live.scr"))
    (progn
      (aa-log (strcat "started in " (getvar "DWGNAME")))
      (setvar "CMDECHO" 0)
      (princ "\nClaude is working in this drawing. Press Esc (or any key) to take over.")
      (command "_.SCRIPT" scr)
    )
    (progn
      (aa-log "archapps_live.scr missing")
      (princ "\nClaude can't start here yet: part of its setup is missing. Tell Claude, it will repair it.")
    )
  )
  (princ)
)

;; Connecting without the user. Claude writes knock.txt and opens the helper drawing. AutoCAD loads
;; this file with every drawing, so the helper starts archapps_knock.scr, which closes the helper and
;; goes on in the user's drawing. Every step checks which drawing it is in: only the helper is ever closed.
;; A drawing opened before an update still has the old code: archapps_knock.scr first loads today's there
;; (archapps_claude.lsp, a copy of this part) when *aa-version*, the last thing set below, is another one.
(defun aa-helper-p () (= (strcase (getvar "DWGNAME")) "CLAUDE IS CONNECTING.DWG"))

(defun aa-knocked-p () (if (findfile (strcat *aa-dir* "knock.txt")) T))

;; Also when Claude has stopped waiting: a helper left open could never be opened again.
(defun aa-ring (/ scr)
  (if (aa-helper-p)
    (progn
      (aa-step "helper opened")
      (if (setq scr (findfile "{SUPPORT}archapps_knock.scr"))
        (command "_.SCRIPT" scr)
        (aa-step "part of the setup is missing")
      )
    )
  )
  (princ)
)

(defun aa-close-helper ()
  (if (aa-helper-p)
    (progn
      (aa-step "closing helper")
      ;; An unsaved change would bring up a question; the helper is ours, so save it.
      (if (/= 0 (getvar "DBMOD")) (command "_.QSAVE"))
      (command "_.CLOSE")
    )
  )
  (princ)
)

(defun aa-connect ()
  (cond
    ((not (aa-knocked-p)) nil)
    ((aa-helper-p) (aa-step "helper still open"))
    (T
      (vl-file-delete (strcat *aa-dir* "knock.txt"))
      ;; Never type into a command the user is in the middle of (1 = command, 2 = transparent one).
      (if (= 0 (logand 3 (getvar "CMDACTIVE")))
        (progn (aa-step "connecting") (c:CLAUDE))
        (progn (aa-step "user in a command") (aa-write "knock-busy.txt" "1"))
      )
    )
  )
  (princ)
)

;; Only the helper gets a startup action, so the user's own S::STARTUP is never touched.
(if (aa-helper-p) (defun-q S::STARTUP () (aa-ring)))

(setq *aa-version* "{VERSION}")

(princ "\nClaude is ready to work with you in this drawing.")
(princ)
;; <<< ArchApps for Claude
