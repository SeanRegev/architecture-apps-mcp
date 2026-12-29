"""What Claude is told about AutoCAD for Mac, and what it should ask the user."""
from __future__ import annotations

ASK_USER = "Click in AutoCAD, type claude and press Enter."
NOT_OPEN = "AutoCAD isn't open. Open it with open_app, with the user's drawing if you know which one."
READY = ("AutoCAD is open. Just call the AutoCAD tool you need: Claude connects by itself. Don't ask the "
         "user to type or click anything first.")
BUSY = ("The user is in the middle of a command in AutoCAD, so nothing was done. Ask them in one line to "
        "finish it or press Esc, then call the tool again.")
TAKEN = ("The user took AutoCAD back. Stop working in AutoCAD, say in one line what is done so far, and "
         "wait. When they ask you to go on, just call the tool again.")
AGAIN = "AutoCAD was handed back to the user before this step ran. Call the tool again to go on."
LIVE_HINT = (
    "AutoCAD isn't letting Claude in right now, and connecting by itself didn't work. Ask the user exactly this, "
    f"as one short line, then try again: \"{ASK_USER}\" Don't turn it on yourself, don't write commands in "
    "capitals, and don't suggest APPLOAD, the terminal or any other setup step. If it still doesn't "
    "work, call autocad_check_connection and follow what it says."
)
NO_ANSWER = ("AutoCAD didn't answer in time. It may be showing a message or dialog: ask the "
             "user to look at AutoCAD and close it, then try again.")
CANT_SEE_DRAWING = ("Claude can't see the drawing that is open in AutoCAD right now. If it belongs to "
                    "this project, ask the user to save it first.")
NO_PICTURE = "Claude isn't in AutoCAD right now, so there is no picture of the drawing"
STARTED = ("started. When a drawing is open, just call the AutoCAD tool you need: Claude "
           "connects by itself. Don't ask the user to type anything unless a tool says so.")
