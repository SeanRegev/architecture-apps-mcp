"""Stand-ins for the blue frame's helper, for tests of anything that shows the frame."""
from arch_apps_mcp import glow
from arch_apps_mcp.glow import helper_process


def replace_ensure_running(monkeypatch, stand_in):
    """Replace starting the helper everywhere: glow uses its own name for it, other modules the public one."""
    monkeypatch.setattr(helper_process, "ensure_running", stand_in)
    monkeypatch.setattr(glow, "ensure_running", stand_in)
