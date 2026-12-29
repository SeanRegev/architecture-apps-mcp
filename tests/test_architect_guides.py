"""The guides that make Claude work like an architect: what they must say, and that the drawing
recipes for AutoCAD really give a correct wall, door, window, dimensions and room (see mini_lisp)."""
import ast
import math
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from arch_apps_mcp.connectors import registry  # noqa: E402
from arch_apps_mcp.connectors.autocad.mac import messages  # noqa: E402
from arch_apps_mcp.tools import general  # noqa: E402
from mini_lisp import Lisp, dict_get, points, read_lisp  # noqa: E402

GUIDES = ROOT / "server" / "src" / "arch_apps_mcp" / "guides"


def blocks(name: str, lang: str) -> list[str]:
    return re.findall(rf"```{lang}\n(.*?)```", (GUIDES / f"{name}.md").read_text(encoding="utf-8"), re.S)


def recipe(starts: str) -> str:
    return next(b for b in blocks("autocad", "lisp") if b.startswith("; " + starts))


@pytest.fixture
def cad():
    lisp = Lisp()
    lisp.run(recipe("helpers"))
    return lisp


# ------------------------------------------------------------ the recipes, run
def test_wall_with_door_fills_the_opening_exactly(cad):
    cad.run(recipe("a 500 cm inside wall"))
    walls = [e for e in cad.ents if dict_get(e, 0) == "LWPOLYLINE"]
    assert [points(w) for w in walls][0] == [[0, 0], [100, 0], [100, -20], pytest.approx([0, -20])]
    assert [p[0] for p in points(walls[1])] == pytest.approx([190, 500, 500, 190])
    fills = [e for e in cad.ents if dict_get(e, 0) == "HATCH"]
    assert [(dict_get(f, 2), dict_get(f, 8)) for f in fills] == [("ANSI31", "A-WALL-INT")] * 2
    door = next(e for e in cad.ents if dict_get(e, 0) == "INSERT")
    assert dict_get(door, 2) == "DOOR-90x20" and points(door) == [[100, 0, 0]]
    parts = cad.blocks["DOOR-90x20"]
    xs = [p[0] for e in parts if dict_get(e, 8) == "A-DOOR-FRAME" for p in points(e)]
    assert (min(xs), max(xs)) == (0, 90)                       # frame to frame: no gap, no overlap
    arc = next(e for e in parts if dict_get(e, 0) == "ARC")
    leaf = points(next(e for e in parts if dict_get(e, 0) == "LWPOLYLINE" and dict_get(e, 8) == "0"))
    (cx, cy, _), r = points(arc)[0], dict_get(arc, 40)
    assert cx + r == 85 and [cx, cy + r] in leaf and dict_get(arc, 51) == math.pi / 2


def test_door_block_is_made_once(cad):
    assert cad.run('(ar-door 90.0 20.0)') == cad.run('(ar-door 90.0 20.0)') == "DOOR-90x20"
    assert len(cad.blocks) == 1 and len(cad.blocks["DOOR-90x20"]) == 6


def test_window_glass_is_in_the_middle_of_the_wall(cad):
    cad.run('(ar-put (ar-window 120.0 30.0) \'(0.0 0.0) 0.0 1.0 "A-WINDOW")')
    lines = [e for e in cad.blocks["WINDOW-120x30"] if dict_get(e, 0) == "LINE"]
    assert sorted(points(e)[0][1] for e in lines) == [-16.5, -13.5]


def test_solid_fill_for_outside_walls(cad):
    cad.run('(ar-wall \'(0.0 0.0) (/ pi 2) 300.0 25.0 "A-WALL-EXT" "SOLID")')
    assert dict_get(cad.ents[-1], 2) == "SOLID" and dict_get(cad.ents[-1], 8) == "A-WALL-EXT"
    assert max(p[0] for p in points(cad.ents[0])) == pytest.approx(25)      # to the right when going up


def test_dimensions_are_real_and_the_parts_add_up(cad):
    cad.run(recipe("a dimension style"))
    assert cad.sysvars["DIMSCALE"] * cad.sysvars["DIMTXT"] == 25            # 2.5 mm on paper at 1:100
    cad.sysvars["DIMSTYLE"] = "Standard"
    cad.run(recipe("a row of real dimensions"))
    dims = [dict(e)["pts"] for e in cad.ents if dict_get(e, 0) == "DIMENSION"]
    sizes = [b[0] - a[0] for a, b, _ in dims]
    assert sizes == [100, 90, 310, 500] and sum(sizes[:3]) == sizes[3]
    assert dims[3][2][1] > dims[0][2][1]                                    # the total is further out
    assert all(dict_get(e, 8) == "A-DIM" and dict_get(e, 3) == "ARCH-100" for e in cad.ents)
    assert cad.sysvars["DIMSTYLE"] == "Standard"                            # the user's style is back


def test_room_area_and_label(cad):
    assert cad.run(recipe("room outline")) == 20.0
    assert dict_get(cad.ents[-1], 1) == "Study\\P20.0 m2"


def test_reads_how_the_office_draws(cad):
    cad.run(recipe("a 500 cm inside wall"))
    cad.run('(ar-put "DOOR-90x20" \'(0.0 0.0) 0.0 1.0 "A-DOOR")')
    seen = {tuple(k): n for k, n in cad.run(recipe("how this office draws"))}
    assert seen[("A-DOOR", "INSERT", "DOOR-90x20")] == 2 and seen[("A-WALL-INT", "LWPOLYLINE", "")] == 2


def test_moving_a_wall_is_one_stretch(cad):
    cad.run(recipe("move a wall 30 cm"))
    stretch = next(c for c in cad.commands if c[0] == "_.STRETCH")
    assert stretch[1] == "_C" and stretch[-1] == [30.0, 0.0]


# ------------------------------------------------------------ the recipes, as text
def test_drawing_recipes_work_on_a_mac_and_delete_nothing():
    for code in blocks("autocad", "lisp"):
        bare = re.sub(r';[^\n]*|"[^"]*"', "", code)
        assert read_lisp(code) and bare.count("(") == bare.count(")")
        registry.get("autocad").check_script(code, False)
        if "(Windows)" not in code:
            assert not re.search(r"\b(vla|vlax|vlr)-", code)


@pytest.mark.parametrize("name", ["rhino", "revit"])
def test_python_recipes_parse_and_delete_nothing(name):
    for code in blocks(name, "python"):
        ast.parse(code)
        registry.get(name).check_script(code, False)
        if name == "rhino":
            assert not re.search(r"""\bf["']""", code)                      # Rhino 7: Python 2.7


def test_architect_guide():
    text = general.app_guide("architect")
    for must in ("One change, all its consequences", "own standard always wins", "Real", "structural engineer",
                 "never say a drawing complies", "חתך A-A", "add up"):
        assert must.lower() in text.lower(), must
    core = (GUIDES / "core.md").read_text(encoding="utf-8")
    assert 'app_guide("architect")' in core and "No DIMENSION" not in core
    for old in ("cad-print-sheets", "No DIMENSION objects"):
        assert not any(old in g.read_text(encoding="utf-8") for g in GUIDES.glob("*.md"))


# ------------------------------------------------------------ the rules Claude follows
def test_rulebook():
    core = (GUIDES / "core.md").read_text(encoding="utf-8")
    assert "## The AutoCAD connection: rules" in core
    for rule in ("Check, never guess", "Never** write commands or instructions in capitals",
                 "## No technical steps", "Never ask for the same thing twice", "last resort",
                 "Never** ask the user to use APPLOAD, the terminal", "autocad_check_connection",
                 "Click in AutoCAD, type claude and press Enter.", "blue frame", "autocad_end_live"):
        assert rule in core, rule
    for g in GUIDES.glob("*.md"):
        text = g.read_text(encoding="utf-8")
        assert "type CLAUDE" not in text and "type `CLAUDE`" not in text, g.name
    assert "APPLOAD" not in messages.ASK_USER and messages.ASK_USER.islower() is False


def test_guides_never_send_the_user_to_a_technical_step():
    for guide in GUIDES.glob("*.md"):
        text = guide.read_text(encoding="utf-8")
        assert "RunPythonScript" not in text and "arch_apps_rhino_bridge.py" not in text, guide.name
