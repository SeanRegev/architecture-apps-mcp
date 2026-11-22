"""New versions show the person's full name (fix 7), with the login name as the fallback."""
from __future__ import annotations

import subprocess
import sys
import types

import pytest

from arch_apps_mcp import project as pj


def test_mac_full_name_hebrew(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: types.SimpleNamespace(returncode=0, stdout="נועם אשכנזי\n"))
    assert pj._full_name() == "נועם אשכנזי"


def test_mac_no_full_name_falls_back(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: types.SimpleNamespace(returncode=1, stdout=""))
    monkeypatch.setattr(pj, "_user", lambda: "nwmsknzy")
    assert pj._full_name() == "nwmsknzy"


def test_error_falls_back(monkeypatch):
    def boom(*a, **k):
        raise OSError("no id")
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(pj, "_user", lambda: "noam")
    assert pj._full_name() == "noam"


def test_windows_uses_display_name(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(pj, "_windows_full_name", lambda: "Noam Ashkenazi")
    assert pj._full_name() == "Noam Ashkenazi"


@pytest.mark.skipif(sys.platform == "win32", reason="pwd is POSIX")
def test_linux_gecos(monkeypatch):
    import pwd
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: types.SimpleNamespace(pw_gecos="Noam Ashkenazi,,,"))
    assert pj._full_name() == "Noam Ashkenazi"


def test_new_version_author_is_full_name(tmp_path, monkeypatch):
    monkeypatch.setattr(pj, "_full_name", lambda: "נועם אשכנזי")
    (tmp_path / "a.txt").write_text("x")
    pj.init(str(tmp_path), "P")
    pj.commit(str(tmp_path), "first")
    assert pj.log(str(tmp_path))[0]["author"] == "נועם אשכנזי"
