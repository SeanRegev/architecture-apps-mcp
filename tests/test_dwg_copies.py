"""Hidden DXF copies of DWG drawings (dwg_copies.py), with a stand-in AutoCAD.

A stand-in "DWG" here is b"AC1032" + DXF text: the fake AutoCAD writes a DXF by dropping the
6-byte header and a DWG by putting one back, so Hebrew text and layers can be checked in the copy.
Windows: a fake COM AutoCAD (ObjectDBX side database + Documents.Open/SaveAs/Close).
Mac: a fake live mode answering the jobs dwg_copies and apps_sync send.
"""
from __future__ import annotations

import re
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import apps_sync, autocad, combine, drawing_compare, dwg_copies, server, util  # noqa: E402
from arch_apps_mcp import autocad_mac as mac  # noqa: E402
from arch_apps_mcp import project as pj  # noqa: E402
from arch_apps_mcp.drawing_compare import CompareError  # noqa: E402

ezdxf = pytest.importorskip("ezdxf")

FILE = "פרויקטים/דירה/תוכנית קומה.dwg"
HEADER = b"AC1032"
CODES = {12: b"AC1015", 24: b"AC1018", 36: b"AC1021", 48: b"AC1024", 60: b"AC1027", 64: b"AC1032"}


# ------------------------------------------------------------------ drawings
def dxf(n=3, move=None, text="קיר חיצוני", tmp=None) -> bytes:
    doc = ezdxf.new("R2018")
    doc.layers.add("קירות")
    msp = doc.modelspace()
    for i in range(n):
        dy = 50 if move == i else 0
        msp.add_line((0, i * 10 + dy), (100, i * 10 + dy), dxfattribs={"layer": "קירות"})
    msp.add_text(text, dxfattribs={"layer": "קירות", "insert": (0, -10)})
    import io
    s = io.StringIO()
    doc.write(s)
    return s.getvalue().encode("utf-8")


def as_dwg(data: bytes, header=HEADER) -> bytes:
    return header + data


def read_dxf(data: bytes):
    import io
    return ezdxf.read(io.StringIO(data.decode("utf-8")))


@pytest.fixture
def proj(tmp_path, monkeypatch):
    monkeypatch.setattr(util, "HOME", tmp_path / "ArchApps")
    monkeypatch.setattr(dwg_copies, "ASK_SECONDS", 2.0)
    root = tmp_path / "עבודה"
    (root / Path(FILE).parent).mkdir(parents=True)
    (root / FILE).write_bytes(as_dwg(dxf()))
    pj.init(str(root), "דירה")
    pj.commit(str(root), "first")
    return root


# ------------------------------------------------------------------ fake Windows AutoCAD
class WinDoc:
    def __init__(self, app, path, saved=True, user=True):
        self.app, self.FullName, self.Saved, self.user = app, str(path), saved, user
        self.calls = []

    def SaveAs(self, out, kind):
        self.calls.append(("SaveAs", out, kind))
        assert not self.user, "the user's drawing must never be saved as something else"
        if self.app.saveas_fails:
            raise RuntimeError("disk full")
        data = Path(self.FullName).read_bytes()
        if kind == dwg_copies.AC2018_DXF:
            Path(out).write_bytes(data[6:])
        else:
            Path(out).write_bytes(CODES[kind] + data)
        self.app.kinds.append(kind)
        self.FullName = str(out)

    def Close(self, save):
        self.calls.append(("Close", save))
        self.app.docs.remove(self)


class Dbx:
    def __init__(self, app):
        self.app, self.src = app, None

    def Open(self, path):
        self.src = Path(path)

    def DxfOut(self, out):
        if self.app.dbx_fails:
            raise RuntimeError("no DxfOut here")
        Path(out).write_bytes(self.src.read_bytes()[6:])
        self.app.dbx_used += 1


class WinApp:
    def __init__(self):
        self.docs: list[WinDoc] = []
        self.front = None
        self.Version = "25.0s (LMS Tech)"
        self.dbx_fails = False
        self.saveas_fails = False
        self.dbx_used = 0
        self.kinds = []
        self.opened = []
        app = self

        class Docs:
            @property
            def Count(self):
                return len(app.docs)

            def Item(self, i):
                return app.docs[i]

            def Open(self, path, read_only=False):
                app.opened.append((path, read_only))
                d = WinDoc(app, path, user=False)
                app.docs.append(d)
                app.front = d
                return d

        self.Documents = Docs()

    @property
    def ActiveDocument(self):
        return self.front

    @ActiveDocument.setter
    def ActiveDocument(self, d):
        self.front = d

    def GetInterfaceObject(self, progid):
        assert progid == "ObjectDBX.AxDbDocument.25"
        return Dbx(self)

    def add(self, path, saved=True):
        d = WinDoc(self, path, saved)
        self.docs.append(d)
        self.front = d
        return d


@pytest.fixture
def win(monkeypatch):
    state = types.SimpleNamespace(app=WinApp(), running=True)
    monkeypatch.setattr(autocad, "IS_WIN", True)
    monkeypatch.setattr(autocad, "running", lambda: {"connected": state.running})

    def app():
        if not state.running:
            raise util.BridgeError("AutoCAD isn't open")
        return state.app
    monkeypatch.setattr(autocad, "_app", app)
    return state


# ------------------------------------------------------------------ fake Mac live mode
class MacAcad:
    def __init__(self):
        self.front: Path | None = None
        self.dbmod = 0
        self.renames = False
        self.jobs = []
        self.script_ok = True

    def run_lisp(self, code, timeout=60):
        self.jobs.append(code)
        if code == apps_sync._MAC_STATE:
            if self.front is None:
                return {"result": [None, None, 0, 0]}
            return {"result": [str(self.front.parent) + "/", self.front.name, self.dbmod, 1]}
        if "_.DXFOUT" in code:
            out = re.search(r'"_\.DXFOUT" "(.+?)"', code).group(1)
            n0 = str(self.front)
            if self.dbmod == 0:
                Path(out).write_bytes(self.front.read_bytes()[6:])
            n1 = n0
            if self.renames and self.dbmod == 0:  # SAVEAS-like: the safety net writes it back
                self.front.write_bytes(self.front.read_bytes() + b"\n")
            return {"result": [n0, self.dbmod, n1, self.dbmod, 1 if self.renames and self.dbmod == 0 else 0]}
        if "archapps_live.scr" in code:
            if not self.script_ok:
                return {"result": "no-live"}
            scr = Path(re.search(r'\(open "(.+?)" "a"\)', code).group(1))
            lines = scr.read_text(encoding="utf-8").splitlines()
            src = Path(lines[lines.index("_.OPEN") + 1].strip('"'))
            fmt = lines[lines.index("_.SAVEAS") + 1]
            dst = Path(lines[lines.index("_.SAVEAS") + 2].strip('"'))
            head = {v: k for k, v in dwg_copies._FORMATS.items()}[fmt].encode()
            dst.write_bytes(head + src.read_bytes())
            return {"result": "started"}
        raise AssertionError(code)


@pytest.fixture
def macacad(monkeypatch):
    m = MacAcad()
    state = types.SimpleNamespace(live=True)
    monkeypatch.setattr(autocad, "IS_WIN", False)
    monkeypatch.setattr(mac, "is_live", lambda: state.live)
    monkeypatch.setattr(apps_sync, "_autocad_surely_closed_on_mac", lambda: False)
    monkeypatch.setattr(autocad, "run_lisp", m.run_lisp)
    monkeypatch.setattr(dwg_copies.time, "sleep", lambda s: None)
    m.state = state
    return m


def sha_of(root, rel):
    return pj.files_at(str(root))["files"][rel]


# ------------------------------------------------------------------ reading copies
def test_copy_folder_and_bad_ids(proj):
    assert dwg_copies.dxf_for(str(proj), "nonsense") is None
    assert dwg_copies.has_copy(str(proj), "../../x") is False
    dwg_copies._store(proj, "ab" * 20, b"0\nEOF\n")
    assert (proj / ".archgit" / "dwg" / f"{'ab' * 20}.dxf").is_file()
    assert dwg_copies.dxf_for(str(proj), "ab" * 20) == b"0\nEOF\n"


def test_blob_id_is_the_project_content_id(proj):
    assert dwg_copies.blob_id(proj / FILE) == sha_of(proj, FILE)
    assert dwg_copies._bytes_id((proj / FILE).read_bytes()) == sha_of(proj, FILE)


def test_dwg_format_from_header():
    assert dwg_copies.dwg_format(b"AC1027xxxx") == "2013"
    assert dwg_copies.dwg_format(b"AC1015") == "2000"
    assert dwg_copies.dwg_format(b"junk") == "2018"


# ------------------------------------------------------------------ Windows
def test_windows_copy_made_through_side_database(proj, win):
    user = win.app.add(proj / FILE)
    r = dwg_copies.make_copies(str(proj), [FILE, "notes.txt"])
    assert r == {"made": [FILE], "skipped": []}
    assert win.app.dbx_used == 1 and win.app.opened == []          # the editor wasn't used
    data = dwg_copies.dxf_for(str(proj), sha_of(proj, FILE))
    doc = read_dxf(data)
    assert "קירות" in doc.layers
    assert [t.dxf.text for t in doc.modelspace().query("TEXT")] == ["קיר חיצוני"]
    # the user's drawing is untouched: same name, saved, still in front, nothing asked of it
    assert user.FullName == str(proj / FILE) and user.Saved and user.calls == []
    assert win.app.front is user
    # temp files are gone
    assert not list((util.HOME / "autocad" / "copies").iterdir())
    # again: already there, nothing to do
    assert dwg_copies.make_copies(str(proj), [FILE]) == {"made": [FILE], "skipped": []}
    assert win.app.dbx_used == 1


def test_windows_fallback_opens_a_read_only_copy_and_puts_the_user_back_in_front(proj, win):
    win.app.dbx_fails = True
    user = win.app.add(proj / FILE)
    r = dwg_copies.make_copies(str(proj), [FILE])
    assert r["made"] == [FILE]
    [(path, ro)] = win.app.opened
    assert ro is True and Path(path).name.isascii() and Path(path) != proj / FILE
    assert win.app.kinds == [dwg_copies.AC2018_DXF]
    assert win.app.docs == [user] and win.app.front is user and user.calls == []


def test_windows_skips(proj, win):
    (proj / "other.dwg").write_bytes(as_dwg(dxf(1)))
    win.app.add(proj / FILE, saved=False)
    r = dwg_copies.make_copies(str(proj), [FILE, "other.dwg", "gone.dwg"])
    assert r["made"] == [] and r["skipped"] == [{"file": FILE, "reason": dwg_copies.R_UNSAVED}]
    win.running = False
    assert dwg_copies.make_copies(str(proj), [FILE]) == {"made": [], "skipped": []}


def test_windows_failure_is_a_plain_reason(proj, win):
    win.app.dbx_fails = win.app.saveas_fails = True
    win.app.add(proj / FILE)
    r = dwg_copies.make_copies(str(proj), [FILE])
    assert r["made"] == [] and "disk full" in r["skipped"][0]["reason"]
    assert not dwg_copies.has_copy(str(proj), sha_of(proj, FILE))


def test_windows_too_slow(proj, win, monkeypatch):
    win.app.add(proj / FILE)
    monkeypatch.setattr(dwg_copies, "COPY_SECONDS", 0.0)
    r = dwg_copies.make_copies(str(proj), [FILE])
    assert r["skipped"] == [{"file": FILE, "reason": dwg_copies.R_SLOW}]


def test_bad_dxf_from_autocad_is_not_kept(proj, win, monkeypatch):
    win.app.add(proj / FILE)
    monkeypatch.setattr(Dbx, "DxfOut", lambda self, out: Path(out).write_bytes(b"garbage"))
    win.app.saveas_fails = True
    r = dwg_copies.make_copies(str(proj), [FILE])
    assert r["made"] == [] and r["skipped"][0]["reason"].startswith("AutoCAD couldn't")


def test_windows_to_dwg_keeps_the_format(proj, win):
    (proj / FILE).write_bytes(as_dwg(dxf(), b"AC1027"))
    user = win.app.add(proj / FILE)
    new = dxf(4)
    dwg_copies.to_dwg(str(proj), new, FILE)
    data = (proj / FILE).read_bytes()
    assert data[:6] == b"AC1027" and data[6:] == new
    assert win.app.kinds == [60] and win.app.front is user and win.app.docs == [user]
    assert dwg_copies.dxf_for(str(proj), dwg_copies._bytes_id(data)) == new


def test_to_dwg_needs_autocad_and_failures_leave_dest(proj, win):
    before = (proj / FILE).read_bytes()
    win.running = False
    with pytest.raises(CompareError) as e:
        dwg_copies.to_dwg(str(proj), dxf(), FILE)
    assert str(e.value) == dwg_copies.NEEDS_AUTOCAD
    win.running = True
    win.app.saveas_fails = True
    with pytest.raises(CompareError) as e:
        dwg_copies.to_dwg(str(proj), dxf(), FILE)
    assert "disk full" in str(e.value)
    with pytest.raises(CompareError):
        dwg_copies.to_dwg(str(proj), b"", FILE)
    with pytest.raises(CompareError):
        dwg_copies.to_dwg(str(proj), dxf(), "")
    assert (proj / FILE).read_bytes() == before


def test_to_dwg_new_file_and_bad_output(proj, win, monkeypatch):
    dwg_copies.to_dwg(str(proj), dxf(2), "new/חדש.dwg")
    assert (proj / "new" / "חדש.dwg").read_bytes()[:6] == b"AC1032"
    monkeypatch.setattr(WinDoc, "SaveAs", lambda self, out, kind: Path(out).write_bytes(b"nope"))
    with pytest.raises(CompareError) as e:
        dwg_copies.to_dwg(str(proj), dxf(2), FILE)
    assert "didn't save" in str(e.value)


# ------------------------------------------------------------------ Mac
def test_mac_copy_made_in_live_mode(proj, macacad):
    macacad.front = proj / FILE
    before = (proj / FILE).read_bytes()
    r = dwg_copies.make_copies(str(proj), [FILE])
    assert r == {"made": [FILE], "skipped": []}
    doc = read_dxf(dwg_copies.dxf_for(str(proj), sha_of(proj, FILE)))
    assert [t.dxf.text for t in doc.modelspace().query("TEXT")] == ["קיר חיצוני"]
    assert (proj / FILE).read_bytes() == before
    job = macacad.jobs[-1]
    assert '"_.DXFOUT"' in job and "SAVEAS" in job and "FILEDIA" in job
    assert FILE not in job and "תוכנית" not in job   # no Hebrew in the job: compared in Python


def test_mac_live_mode_off_unsaved_and_not_in_front(proj, macacad):
    macacad.state.live = False
    r = dwg_copies.make_copies(str(proj), [FILE])
    assert r["skipped"] == [{"file": FILE, "reason": dwg_copies.R_MAC_OFF}]
    macacad.state.live = True
    macacad.front = proj / FILE
    macacad.dbmod = 1
    assert dwg_copies.make_copies(str(proj), [FILE])["skipped"][0]["reason"] == dwg_copies.R_UNSAVED
    macacad.front = None
    assert dwg_copies.make_copies(str(proj), [FILE]) == {"made": [], "skipped": []}


def test_mac_job_finds_another_drawing_in_front(proj, macacad, tmp_path, monkeypatch):
    macacad.front = proj / FILE
    other = tmp_path / "other.dwg"
    other.write_bytes(as_dwg(dxf(1)))
    real = macacad.run_lisp

    def switched(code, timeout=60):
        if "_.DXFOUT" in code:
            macacad.front = other
        return real(code, timeout)
    monkeypatch.setattr(autocad, "run_lisp", switched)
    r = dwg_copies.make_copies(str(proj), [FILE])
    assert r["skipped"] == [{"file": FILE, "reason": dwg_copies.R_NOT_FRONT}]


def test_mac_drawing_saved_meanwhile_is_not_kept(proj, macacad, monkeypatch):
    macacad.front = proj / FILE
    real = macacad.run_lisp

    def saved_meanwhile(code, timeout=60):
        out = real(code, timeout)
        if "_.DXFOUT" in code:
            (proj / FILE).write_bytes(as_dwg(dxf(5)))
        return out
    monkeypatch.setattr(autocad, "run_lisp", saved_meanwhile)
    assert dwg_copies.make_copies(str(proj), [FILE])["skipped"][0]["reason"] == dwg_copies.R_CHANGED


def test_mac_safety_net_when_dxfout_renames(proj, macacad):
    macacad.front = proj / FILE
    macacad.renames = True
    old = sha_of(proj, FILE)
    r = dwg_copies.make_copies(str(proj), [FILE])
    assert r["made"] == [FILE]
    new = dwg_copies.blob_id(proj / FILE)
    assert dwg_copies.has_copy(str(proj), old) and dwg_copies.has_copy(str(proj), new)
    assert (util.HOME / "autocad" / dwg_copies.MARKER).exists()
    (proj / FILE).write_bytes(as_dwg(dxf(7)))
    r = dwg_copies.make_copies(str(proj), [FILE])
    assert r["skipped"] == [{"file": FILE, "reason": dwg_copies.R_MAC_RENAMES}]


def test_mac_to_dwg_through_a_script(proj, macacad):
    macacad.front = proj / FILE
    new = dxf(2)
    dwg_copies.to_dwg(str(proj), new, FILE)
    assert (proj / FILE).read_bytes() == HEADER + new
    macacad.script_ok = False
    with pytest.raises(CompareError) as e:
        dwg_copies.to_dwg(str(proj), new, FILE)
    assert "autocad_check_connection" in str(e.value)
    macacad.state.live = False
    with pytest.raises(CompareError) as e:
        dwg_copies.to_dwg(str(proj), new, FILE)
    assert str(e.value) == dwg_copies.NEEDS_AUTOCAD


def test_mac_to_dwg_too_slow(proj, macacad, monkeypatch):
    monkeypatch.setattr(dwg_copies, "WORK_SECONDS", 0.2)
    monkeypatch.setattr(macacad, "run_lisp", lambda code, timeout=60: {"result": "started"})
    monkeypatch.setattr(autocad, "run_lisp", macacad.run_lisp)
    before = (proj / FILE).read_bytes()
    with pytest.raises(CompareError) as e:
        dwg_copies.to_dwg(str(proj), dxf(), FILE)
    assert "too long" in str(e.value) and (proj / FILE).read_bytes() == before


def test_never_raises_on_a_broken_folder(proj, win, monkeypatch):
    win.app.add(proj / FILE)
    monkeypatch.setattr(dwg_copies, "_make", lambda *a: (_ for _ in ()).throw(OSError("boom")))
    r = dwg_copies.make_copies(str(proj), [FILE, "x.txt"])
    assert r["made"] == [] and r["skipped"][0]["file"] == FILE and "boom" in r["skipped"][0]["reason"]


def test_asking_autocad_fails_or_hangs(proj, win, monkeypatch):
    win.app.add(proj / FILE)
    monkeypatch.setattr(apps_sync, "_autocad_list", lambda: (_ for _ in ()).throw(RuntimeError("odd")))
    assert "odd" in dwg_copies.make_copies(str(proj), [FILE])["skipped"][0]["reason"]
    monkeypatch.setattr(dwg_copies, "ASK_SECONDS", 0.05)
    import time as _t
    monkeypatch.setattr(apps_sync, "_autocad_list", lambda: _t.sleep(1))
    assert dwg_copies.make_copies(str(proj), [FILE])["skipped"][0]["reason"] == dwg_copies.R_SLOW


# ------------------------------------------------------------------ hooks
def test_project_save_makes_copies(proj, win, monkeypatch):
    monkeypatch.setattr(server.version_pictures, "capture_for_version", lambda *a: {"pictures": [], "skipped": []})
    monkeypatch.setattr(server.apps_sync, "save_documents", lambda root, files=None: {"saved": [], "failed": [], "skipped": []})
    win.app.add(proj / FILE)
    (proj / FILE).write_bytes(as_dwg(dxf(4)))
    out = server.project_save.fn(str(proj), "קיר הוזז") if hasattr(server.project_save, "fn") \
        else server.project_save(str(proj), "קיר הוזז")
    assert out["dwg_copies"] == {"made": [FILE], "skipped": []}
    assert dwg_copies.has_copy(str(proj), sha_of(proj, FILE))
    (proj / "notes.txt").write_text("x")
    out = server.project_save(str(proj), "notes") if not hasattr(server.project_save, "fn") \
        else server.project_save.fn(str(proj), "notes")
    assert "dwg_copies" not in out


def test_project_save_hook_never_fails(proj, monkeypatch):
    monkeypatch.setattr(dwg_copies, "make_copies", lambda *a: (_ for _ in ()).throw(RuntimeError("x")))
    assert server._dwg_copies_for(str(proj), {"added": ["a.dwg"]}) is None
    monkeypatch.setattr(dwg_copies, "make_copies", lambda *a: {"made": [], "skipped": []})
    assert server._dwg_copies_for(str(proj), {"added": ["a.dwg"]}) is None
    assert server._dwg_copies_for(str(proj), {"added": ["a.txt"], "changed": []}) is None


def test_starting_a_project_makes_copies(tmp_path, win, monkeypatch):
    monkeypatch.setattr(util, "HOME", tmp_path / "ArchApps")
    monkeypatch.setattr(server.version_pictures, "capture_for_version", lambda *a: {"pictures": [], "skipped": []})
    root = tmp_path / "חדש"
    root.mkdir()
    (root / "plan.dwg").write_bytes(as_dwg(dxf()))
    win.app.add(root / "plan.dwg")
    call = getattr(server.project_save, "fn", server.project_save)
    out = call(str(root), "ראשון", start_project="חדש")
    assert out["dwg_copies"]["made"] == ["plan.dwg"]


def test_version_before_change_makes_a_copy(proj, win):
    user = win.app.add(proj / FILE)
    (proj / FILE).write_bytes(as_dwg(dxf(6)))
    out = apps_sync.version_before_change("autocad")
    assert out["file"] == FILE and out["dwg_copies"] == {"made": [FILE], "skipped": []}
    assert dwg_copies.has_copy(str(proj), sha_of(proj, FILE)) and user.calls == []


def test_version_before_change_copy_problem_never_fails(proj, monkeypatch):
    monkeypatch.setattr(dwg_copies, "make_copies", lambda *a: (_ for _ in ()).throw(RuntimeError("x")))
    assert apps_sync._dwg_copies(proj, FILE) is None


# ------------------------------------------------------------------ combine through copies
OPT = "חלופה"


@pytest.fixture
def options(proj, win):
    """plan.dwg changed on both options, each version saved while open in AutoCAD."""
    user = win.app.add(proj / FILE)
    ensure = lambda: dwg_copies.make_copies(str(proj), [FILE])  # noqa: E731
    assert ensure()["made"] == [FILE]
    pj.create_branch(str(proj), OPT)
    (proj / FILE).write_bytes(as_dwg(dxf(move=0)))
    pj.commit(str(proj), "first line moved")
    ensure()
    pj.switch(str(proj), "main")
    (proj / FILE).write_bytes(as_dwg(dxf(move=2)))
    pj.commit(str(proj), "third line moved")
    ensure()
    return types.SimpleNamespace(root=proj, user=user, win=win)


def ys(data: bytes) -> list[float]:
    doc = read_dxf(data[6:] if data[:4] == b"AC10" else data)
    return sorted(round(e.dxf.start.y) for e in doc.modelspace().query("LINE"))


def test_combine_dwg_object_by_object(options):
    root = options.root
    plan = combine.plan(str(root), OPT)
    assert [m["file"] for m in plan["merged"]] == [FILE] and plan["conflicts"] == []
    done = combine.apply(str(root), plan["token"])
    assert done["merged"][0]["file"] == FILE
    data = (root / FILE).read_bytes()
    assert data[:6] == HEADER and ys(data) == [10, 50, 70]
    assert pj.status(str(root))["clean"]
    # the new DWG has its copy, so compare reads it object by object
    assert dwg_copies.has_copy(str(root), sha_of(root, FILE))
    e = drawing_compare.compare(str(root), "HEAD~1", "HEAD")["drawings"][0]
    assert e["via_copy"] is True and e["counts"]["moved"] == 1
    assert options.user.calls == []


def test_combine_dwg_without_autocad(options):
    root, win = options.root, options.win
    win.running = False
    plan = combine.plan(str(root), OPT)
    [c] = plan["conflicts"]
    assert c["key"] == FILE and c["level"] == "file" and c["note"] == dwg_copies.NEEDS_AUTOCAD
    win.running = True
    plan = combine.plan(str(root), OPT)
    win.running = False
    before = (root / FILE).read_bytes()
    with pytest.raises(pj.ProjectError) as e:
        combine.apply(str(root), plan["token"])
    assert "nothing changed" in str(e.value) and "AutoCAD" in str(e.value)
    assert (root / FILE).read_bytes() == before


def test_combine_dwg_object_conflict(options):
    root = options.root
    pj.switch(str(root), OPT)
    (root / FILE).write_bytes(as_dwg(dxf(move=1, text="קיר חיצוני")))
    pj.commit(str(root), "B moves line 2")
    dwg_copies.make_copies(str(root), [FILE])
    pj.switch(str(root), "main")
    d = dxf(move=2)
    doc = read_dxf(d)
    line2 = sorted(doc.modelspace().query("LINE"), key=lambda e: e.dxf.start.y)[1]
    line2.translate(0, -5, 0)
    import io
    s = io.StringIO()
    doc.write(s)
    (root / FILE).write_bytes(as_dwg(s.getvalue().encode()))
    pj.commit(str(root), "main moves line 2 too")
    dwg_copies.make_copies(str(root), [FILE])
    plan = combine.plan(str(root), OPT)
    objs = [c for c in plan["conflicts"] if c["level"] == "object"]
    assert objs and all(c["file"] == FILE for c in objs)
    combine.apply(str(root), plan["token"], {c["key"]: "theirs" for c in objs})
    assert 60 in ys((root / FILE).read_bytes())


def test_combine_dwg_side_without_copy_is_a_whole_file(options, monkeypatch):
    root = options.root
    monkeypatch.setattr(dwg_copies, "dxf_for", lambda r, s: None)
    [c] = combine.plan(str(root), OPT)["conflicts"]
    assert c["key"] == FILE and c["note"] is None


def test_combine_dwg_copy_problems(options, monkeypatch):
    root = options.root
    monkeypatch.setattr(dwg_copies, "dxf_for", lambda r, s: (_ for _ in ()).throw(OSError("x")))
    assert combine.plan(str(root), OPT)["conflicts"][0]["note"] is None
    monkeypatch.setattr(dwg_copies, "dxf_for", lambda r, s: b"x")
    monkeypatch.setattr(drawing_compare, "MAX_BYTES", 0)
    assert combine.plan(str(root), OPT)["conflicts"][0]["note"] == drawing_compare.NOTE_TOO_BIG
    monkeypatch.setattr(drawing_compare, "MAX_BYTES", 10 ** 9)
    monkeypatch.setattr(combine.drawing_merge, "merge3", lambda *a, **k: (_ for _ in ()).throw(ValueError()))
    assert combine.plan(str(root), OPT)["conflicts"][0]["note"] == combine._MERGE_FAILED
