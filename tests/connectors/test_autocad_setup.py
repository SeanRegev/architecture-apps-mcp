"""AutoCAD for Mac: putting Claude's part into AutoCAD, and the AutoLISP itself."""
import os
import re
import shutil
from pathlib import Path

import pytest
from fakes.autocad import Mac, fresh_computer

from arch_apps_mcp.connectors import addons
from arch_apps_mcp.connectors.autocad import AutocadConnector, lisp, scripts, setup
from arch_apps_mcp.connectors.autocad.mac import folder, knock_log, messages
from arch_apps_mcp.core import system

SHIPPED = addons.ADDONS / "autocad"
OUR_FILES = {"archapps_claude.lsp", "archapps_knock.scr", "archapps_live.scr", "archapps_stop.scr"}


@pytest.fixture(autouse=True)
def on_a_mac(tmp_path, monkeypatch):
    fresh_computer(monkeypatch, tmp_path, "mac")
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(setup, "APPLICATIONS", tmp_path / "Applications")


@pytest.fixture
def mac(monkeypatch):
    return Mac(monkeypatch)


@pytest.fixture
def library(tmp_path):
    return tmp_path / "home" / "Library" / "Application Support"


def install():
    return AutocadConnector().install_addon()


def balanced(code: str) -> bool:
    """Every bracket closed, outside strings and comments."""
    bare = re.sub(r'"(?:[^"\\]|\\.)*"|;[^\n]*', "", code)
    depth = 0
    for bracket in re.findall("[()]", bare):
        depth += 1 if bracket == "(" else -1
        if depth < 0:
            return False
    return depth == 0 and '"' not in bare


# ------------------------------------------------------------------ installing
def test_install(mac, library, tmp_path):
    support = library / "Autodesk/roaming/AutoCAD 2025/R25.0/enu/Support"
    support.mkdir(parents=True)
    startup, mine = support / "acaddoc.lsp", '(load "my-tools.lsp")\n'
    startup.write_text(mine, encoding="utf-8")
    stop_app = str(tmp_path / "home" / "Applications" / "Stop Claude in AutoCAD.app")
    assert install() == [{"app": "autocad 2025", "status": setup.INSTALLED, "path": str(startup),
                          "stop_app": stop_app}]
    text = startup.read_text(encoding="utf-8")
    assert text.startswith(mine) and "defun c:CLAUDE" in text and balanced(text)
    assert str(folder.path()).replace("\\", "/") + "/" in text
    assert (support / "acaddoc.lsp.before-archapps").read_text() == mine
    assert (support / "archapps_live.scr").read_bytes() == (SHIPPED / "archapps_live.scr").read_bytes()
    assert folder.read("idle.txt") == "600\n"
    assert install() == [{"app": "autocad 2025", "status": "ready", "path": str(startup)}]
    assert startup.read_text(encoding="utf-8") == text
    made = [cmd for cmd in mac.ran if cmd[0] == "osacompile"]
    assert len(made) == 1 and "stop.txt" in made[0][-1] and "printf app" in made[0][-1]  # not built again


def test_a_folder_that_cant_be_written(mac, library, monkeypatch):
    (library / "Autodesk/AutoCAD 2026/Support").mkdir(parents=True)

    def full(support):
        raise OSError("disk full")

    monkeypatch.setattr(setup, "write_files", full)
    assert install() == [{"app": "autocad 2026", "status": "could not install (disk full)"}]


@pytest.mark.parametrize("layout", [
    "Autodesk/roaming/AutoCAD 2026/R25.1/enu/Support",          # usual layout
    "Autodesk/AutoCAD 2026/R25.1/enu/support",                  # no roaming, lowercase
    "Autodesk/roaming/AutoCAD 2026/R25.1/@en@/Support",         # other language folder
    "Autodesk/AutoCAD 2026/Support",                            # flat
    "Autodesk/local/AutoCAD 2026/R25.1/heb/Support",
])
def test_the_support_folder_is_found_anywhere(library, layout):
    (library / layout).mkdir(parents=True)
    (library / "Autodesk/roaming/AutoCAD LT 2026/R25.1/enu/Support").mkdir(parents=True)   # LT must be skipped
    (library / "Autodesk/roaming/AutoCAD 2026/R25.1/enu/Plot Styles").mkdir(parents=True, exist_ok=True)
    assert setup.support_folders() == [library / layout]


def test_nothing_found_reports_what_it_saw(mac, library, tmp_path):
    (library / "Autodesk/Weird/AutoCAD 2026/stuff").mkdir(parents=True)
    assert install() == []                                      # AutoCAD isn't on this Mac at all
    (tmp_path / "Applications").mkdir()
    out = install()
    assert out[0]["app"] == "autocad" and "wasn't found" in out[0]["status"] and not setup.was_found(out)
    assert any("AutoCAD 2026" in seen for seen in out[0]["autodesk_folders_seen"])


def test_only_a_mac_needs_it(library, monkeypatch):
    (library / "Autodesk/AutoCAD 2026/Support").mkdir(parents=True)
    monkeypatch.setattr(system, "name", lambda: "win")
    assert install() == []


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_the_users_own_lines_stay_around_our_block(ending):
    old = f"(mine){ending}{setup.BEGIN}{ending}(old){ending}{setup.END}{ending}(also-mine){ending}"
    assert setup.merge_block(old, "NEW\n") == f"(mine){ending}NEW\n(also-mine){ending}"
    assert setup.merge_block("(mine)", "NEW\n") == "(mine)\n\nNEW\n" and setup.merge_block("", "NEW\n") == "NEW\n"


def test_our_files_are_named_with_the_full_folder_of_each_autocad(tmp_path, monkeypatch):
    supports = [tmp_path / f"AutoCAD {year}" / "Support" for year in (2025, 2026)]
    monkeypatch.setattr(setup, "support_folders", lambda: supports)
    versions = set()
    for support in supports:
        support.mkdir(parents=True)
        setup.write_files(support)
        assert {f.name for f in support.glob("archapps_*")} == OUR_FILES
        texts = [f.read_text(encoding="utf-8") for f in support.iterdir()]
        assert not any("{SUPPORT}" in t or "{VERSION}" in t or "{DIR}" in t for t in texts)
        code = "\n".join(re.sub(r"^;;.*", "", t, flags=re.M) for t in texts)
        used = re.findall(r'"([^"]*)archapps_\w+\.(?:scr|lsp)"', code)
        assert len(used) == 7 and set(used) == {str(support).replace("\\", "/") + "/"}
        mine = set(re.findall(r'\*aa-version\* "(\w+)"', code))
        assert len(mine) == 1
        versions |= mine
    assert len(versions) == 2 and all(s["current"] for s in setup.state())
    shutil.copy(supports[0] / "acaddoc.lsp", supports[1] / "acaddoc.lsp")
    assert [s["current"] for s in setup.state()] == [True, False]


def test_a_quote_in_a_folder_name_stays_inside_the_text():
    assert setup.lisp_folder(Path('/Users/a"b')) == '/Users/a\\"b/'


def test_script_lines_fit_the_command_line_and_leave_nothing_behind():
    support = Path("/Users/a-rather-long-name/Library/Application Support/Autodesk/roaming/AutoCAD 2026/R25.1/enu/"
                   "Support")
    for line in setup.own_files(support)["archapps_knock.scr"].splitlines():
        assert len(line) < 250 and line.endswith("(princ))")        # a value could answer a user's command


def test_the_helper_drawing_is_a_copy_of_autocads_own_template(library):
    assert setup.install_helper_drawing() is None
    for version, name in (("2026", "acadiso.dwt"), ("2024", "acad.dwt"), ("2024", "acadiso.dwt")):
        template = library / "Autodesk" / "roaming" / f"AutoCAD {version}" / "Template" / name
        template.parent.mkdir(parents=True, exist_ok=True)
        template.write_text(f"{version} {name}")
        template.chmod(0o444)
    made = setup.install_helper_drawing()
    assert made.name == folder.HELPER and made.read_text() == "2024 acadiso.dwt"
    assert os.access(made, os.W_OK) and setup.install_helper_drawing() == made


# ------------------------------------------------------------------ the AutoLISP
def test_the_shipped_script():
    text = (SHIPPED / "archapps_live.lsp").read_text(encoding="utf-8")
    assert balanced(text) and "while T" not in text      # never a blocking loop: live mode is a repeating script
    code = text.split("(setq *aa-dir*")[1]
    assert not any(bad in code for bad in ("vla-", "vlax-", "vlr-", "vl-load-com"))  # Mac has none of these
    assert (SHIPPED / "archapps_live.scr").read_text() == "(aa-tick)\n_.DELAY 400\n(aa-after-wait)\n_.RSCRIPT\n"
    assert (SHIPPED / "archapps_stop.scr").read_text() == "(aa-stopped)\n"
    for snippet in (
            # the wait is measured right around DELAY, so a key press anywhere in it is noticed
            "(setq *aa-wait-start* (aa-ms))", "(< (- now *aa-wait-start*) 300)",
            '(aa-write (strcat "job-" id ".busy") "1")', '"live.log"', '"stopped.txt"', '"key pressed"',
            '"no work from Claude for a while"', '(= why "app") "the Stop Claude app"',
            '(= why "button") "the Stop button"', '(strcat "2 " (rtos (getvar "DATE") 2 8))',
            "(if (< v 5.0) (setq v 600.0))"):
        assert snippet in text, snippet


def test_what_the_user_reads_is_friendly():
    text = (SHIPPED / "archapps_live.lsp").read_text(encoding="utf-8")
    printed = [line for line in text.splitlines() if '(princ "\\n' in line]
    assert printed and all("CLAUDE" not in line and "APPLOAD" not in line for line in printed)
    assert "APPLOAD" not in messages.ASK_USER and "don't suggest APPLOAD" in messages.LIVE_HINT
    assert not any("APPLOAD" in why for why in knock_log.STOPPED_AFTER.values())


def test_the_scripts_are_well_formed():
    line = '_.-LAYER _M "A-WALL" _C 7  '
    for code in (scripts.INFO, scripts.LAYERS, scripts.STATE, scripts.count_entities('a"b', 5),
                 scripts.save_drawing('/a"b/c.dwg'), lisp.command_call(line)):
        assert balanced(code) and "vla-" not in code
    assert lisp.command_call("_.ZOOM _E") == '(command "_.ZOOM" "_E")'
    assert lisp.command_call("_.-LAYER _M X  ") == '(command "_.-LAYER" "_M" "X" "")'


def test_reading_what_autocad_writes():
    assert lisp.parse('("a" 1 2.5 nil T)') == ["a", 1, 2.5, None, True]
    assert lisp.parse('(("LINE" . 3) ("ARC" . 1))') == [["LINE", 3], ["ARC", 1]]
    assert lisp.parse('("\\U+05E7\\U+05D9\\U+05E8" "q\\"x" <Entity name: 7ff4a1>)') == [
        "קיר", 'q"x', "<Entity name: 7ff4a1>"]
    assert lisp.parse("((1 2) ((3 . 4)))") == [[1, 2], [[3, 4]]] and lisp.parse("") is None


def test_comments_are_removed_outside_strings():
    assert lisp.strip_comments('(setq a "x;y") ; note\n(b)') == '(setq a "x;y") \n(b)'
    assert lisp.strip_comments('(a "\\";" 1) ; "\n(b "two\nlines;")') == '(a "\\";" 1) \n(b "two\nlines;")'
