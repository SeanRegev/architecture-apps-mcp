"""core/safety.py: what holds for scripts in every app. What counts as deleting in one app is tested there."""
import pytest

from arch_apps_mcp.core import safety
from arch_apps_mcp.core.errors import BridgeError


def test_the_look_only_message_is_plain(monkeypatch):
    monkeypatch.setenv("ARCH_APPS_READ_ONLY", "1")
    with pytest.raises(BridgeError, match="Look only is switched on") as e:
        safety.check_script((), "x", allow_delete=True)
    assert "ARCH_APPS" not in str(e.value)


def test_deleting_files_needs_a_yes_in_every_app():
    code = "import os; os.remove('x')"
    with pytest.raises(BridgeError, match="allow_delete=true"):
        safety.check_script((), code, allow_delete=False)
    safety.check_script((), code, allow_delete=True)
