"""AutoCAD for Mac: live mode.

AutoCAD for Mac can't be controlled by other programs, but it loads our AutoLISP with every drawing it
opens (acaddoc.lsp, see ../setup.py). So when Claude has work, connecting.py opens a tiny helper drawing;
that closes itself and starts live mode in the drawing the user was in (loading our current AutoLISP
there first, if the drawing was opened with an older one). If that fails, the user types claude instead.

Live mode is a self-repeating AutoCAD script (archapps_live.scr) which, a few times a second, calls
aa-tick (from archapps_live.lsp): it runs any job Claude put in the folder, redraws and writes the
result. A script keeps AutoCAD responsive between steps. It ends when Claude is done (stop.txt), after a
while without jobs (idle.txt), or when the user presses a key.

Every job resets that wait. Between Claude's steps a health check (a tiny job) runs every 30 seconds, so
live mode stays on while Claude works on a big project. The checks stop when Claude hands AutoCAD back,
when live mode ends (Esc, Stop), or some time after Claude's last real step (limits.py), so AutoCAD can
never stay locked for good.

The blue frame (glow/) shows only while Claude really works in AutoCAD: while a real job runs, and for a
few seconds after it ends. The heartbeat alone doesn't show it, and health checks never do.

Files in ArchApps/autocad (AutoCAD's own script and the blue frame read them too: keep names and formats):
    live.txt               the heartbeat, "2 <date>"
    pending.txt            the id of the job to run now
    job-<id>.lsp / .busy / .result.txt    one job; a health check's id starts with "check-"
    last-job.txt           when the last real job ended
    stop.txt, stopped.txt  please stop; why it last stopped
    knock.txt, knock-busy.txt, knock-ok.txt   Claude wants in; the user is in a command; it has worked here
    live.log               what live mode did; it starts over each time
    knock.log              the steps of connecting, written by both sides; it is kept

The parts:
    backend.py      AutoCAD on a Mac, as the connector needs it
    live.py         jobs, heartbeat, handing AutoCAD back
    connecting.py   getting into the user's drawing without the user; knock_log.py: how far that got
    app.py          the program itself: which copy is open, a picture of its window
    checkup.py      why Claude can or can't work in AutoCAD now
    limits.py       how long live mode lasts
    messages.py     what Claude is told
"""
