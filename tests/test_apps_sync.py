"""Phase 2A + 2B (apps_sync.py) with fake apps: Rhino and Revit run the real in-app scripts
against fake RhinoCommon / Revit API objects; AutoCAD is a fake COM object (Windows) or a fake
live mode (Mac); Illustrator, InDesign and Photoshop answer like the real scripts would (and,
when node is installed, the real ExtendScript runs against a fake Adobe DOM)."""
import builtins
import json
import re
import shutil
import subprocess
import sys
import time
import types
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp import adobe, apps_sync, autocad, launcher, project, revit, rhino  # noqa: E402
from arch_apps_mcp import autocad_mac as mac  # noqa: E402
from arch_apps_mcp.core import settings  # noqa: E402
from arch_apps_mcp.core.errors import BridgeError  # noqa: E402


# ------------------------------------------------------------------ fake Rhino (runs the real scripts)
class RDoc:
    serials = iter(range(100, 10_000))

    def __init__(self, path, modified=False, save_ok=True):
        self.Path, self.Modified, self.save_ok = path, modified, save_ok
        self.RuntimeSerialNumber = next(RDoc.serials)
        self.saves = 0

    def Save(self):
        self.saves += 1
        if self.save_ok:
            self.Modified = False
        return self.save_ok


class OldRDoc(RDoc):
    """Rhino 7 without RhinoDoc.Save(): the script writes the file instead."""
    Save = None

    def __getattribute__(self, name):
        if name == "Save":
            raise AttributeError(name)
        return object.__getattribute__(self, name)

    def WriteFile(self, path, options):
        self.saves += 1
        return True


class FakeRhino:
    def __init__(self, mac_os=False):
        self.docs: list[RDoc] = []
        self.active: RDoc | None = None
        self.mac = mac_os
        self.calls: list[tuple] = []
        self.open_works = True
        self.new_works = True
        self.fail: Exception | None = None
        self.delay = 0.0
        self.has_open_documents = True

    def add(self, path, modified=False, active=True, cls=RDoc, **kw):
        d = cls(str(path), modified, **kw)
        self.docs.append(d)
        if active:
            self.active = d
        return d

    def module(self):
        fake = self

        class RhinoDocApi:
            @property
            def ActiveDoc(self):
                return fake.active

            def OpenDocuments(self):
                if not fake.has_open_documents:
                    raise AttributeError("OpenDocuments")
                return list(fake.docs)

        m = types.ModuleType("Rhino")
        m.RhinoDoc = RhinoDocApi()
        m.Runtime = types.SimpleNamespace(HostUtils=types.SimpleNamespace(RunningOnOSX=fake.mac))
        m.FileIO = types.SimpleNamespace(FileWriteOptions=lambda: object())
        return m

    def call(self, op, timeout=120, **kw):
        self.calls.append((op, kw))
        if self.delay:
            time.sleep(self.delay)
        if self.fail:
            raise self.fail
        if op == "python":
            fake_rhino = self.module()

            def imp(name, *a, **k):  # `import Rhino` gets the fake; sys.modules is left alone
                return fake_rhino if name == "Rhino" else builtins.__import__(name, *a, **k)

            ns = {"result": None, "__builtins__": {**builtins.__dict__, "__import__": imp}}
            exec(compile(kw["code"], "<claude>", "exec"), ns)
            return {"result": ns["result"], "output": "", "changes": {}}
        if op == "info":
            return {"path": (self.active.Path if self.active and self.active.Path else "(not saved yet)")}
        if op == "open":
            if self.open_works:
                old = next(d for d in self.docs if d.Path == kw["path"])
                self.docs.remove(old)
                self.add(kw["path"])
            return {"ok": True, "path": kw["path"]}
        if op == "command":
            if self.new_works:
                self.docs.remove(self.active)
                self.add("")
            return {"ran": True, "history": ""}
        raise AssertionError(op)


# ------------------------------------------------------------------ fake Revit (runs the real scripts)
class VDoc:
    def __init__(self, path, modified=False, linked=False, read_only=False, family=False):
        self.PathName, self.IsModified, self.IsLinked, self.IsReadOnly = path, modified, linked, read_only
        self.IsFamilyDocument = family
        self.saves = 0
        self.fail_close = False
        self.owner = None

    def Equals(self, other):
        return self is other

    def Save(self):
        self.saves += 1
        self.IsModified = False

    def Close(self, save):
        assert save is False
        if self.fail_close:
            raise Exception("Revit can't close it now")
        self.owner.docs.remove(self)


class FakeRevit:
    def __init__(self):
        self.docs: list[VDoc] = []
        self.active: VDoc | None = None
        self.opened: list[str] = []
        self.fail: Exception | None = None

    def add(self, path, active=False, **kw):
        d = VDoc(str(path), **kw)
        d.owner = self
        self.docs.append(d)
        if active:
            self.active = d
        return d

    def OpenAndActivateDocument(self, path):
        self.opened.append(path)
        d = next((x for x in self.docs if x.PathName == path), None) or self.add(path)
        self.active = d

    def call(self, op, payload=None, timeout=180):
        if self.fail:
            raise self.fail
        assert op == "run" and payload["transaction"] == ""
        fake = self
        class Application:
            @property
            def Documents(self):
                return list(fake.docs)

        uiapp = types.SimpleNamespace(
            ActiveUIDocument=types.SimpleNamespace(Document=self.active) if self.active else None,
            Application=Application(),
            OpenAndActivateDocument=fake.OpenAndActivateDocument,
        )
        ns = {"result": None, "uiapp": uiapp, "doc": self.active}
        exec(compile(payload["code"], "<claude>", "exec"), ns)
        return {"result": ns["result"], "output": "", "changes": {}}


# ------------------------------------------------------------------ fake AutoCAD on Windows (COM)
class ADoc:
    def __init__(self, app, path, saved=True, read_only=False):
        self.app, self.FullName, self.Saved, self.ReadOnly = app, path, saved, read_only
        self.fail_save = None
        self.fail_close = None

    def Save(self):
        if self.fail_save:
            raise self.fail_save
        self.Saved = True

    def Close(self, save):
        assert save is False
        if self.fail_close:
            raise self.fail_close
        self.app.docs.remove(self)
        if self.app.active is self:
            self.app.active = self.app.docs[0] if self.app.docs else None


class ADocs:
    def __init__(self, app):
        self.app = app

    @property
    def Count(self):
        return len(self.app.docs)

    def Item(self, i):
        return self.app.docs[i]

    def Open(self, path):
        d = ADoc(self.app, path)
        self.app.docs.append(d)
        self.app.active = d
        self.app.opened.append(path)
        return d


class FakeAcad:
    def __init__(self):
        self.docs: list[ADoc] = []
        self.active: ADoc | None = None
        self.opened: list[str] = []
        self.Documents = ADocs(self)

    def add(self, path, active=False, **kw):
        d = ADoc(self, str(path), **kw)
        self.docs.append(d)
        if active or self.active is None:
            self.active = d
        return d

    @property
    def ActiveDocument(self):
        if self.active is None:
            raise Exception("no drawing")
        return self.active

    @ActiveDocument.setter
    def ActiveDocument(self, d):
        self.active = d


# ------------------------------------------------------------------ fake AutoCAD on a Mac (live mode)
class FakeMacAcad:
    def __init__(self, path="", dbmod=0, titled=1):
        p = Path(path) if path else None
        self.prefix = (str(p.parent) + "/") if p else ""
        self.name = p.name if p else "Drawing1.dwg"
        self.dbmod, self.titled = dbmod, titled
        self.qsave_works = True
        self.codes: list[str] = []

    def run_lisp(self, code, timeout=60):
        self.codes.append(code)
        if code == apps_sync._MAC_STATE:
            return {"result": [self.prefix, self.name, self.dbmod, self.titled], "changes": {}}
        m = re.match(r'\(if \(= \(strcat \(getvar "DWGPREFIX"\) \(getvar "DWGNAME"\)\) "(.*?)"\) ', code)
        assert m and "_.QSAVE" in code
        if m.group(1) != self.prefix + self.name:
            return {"result": -1}
        if self.qsave_works:
            self.dbmod = 0
        return {"result": self.dbmod}


# ------------------------------------------------------------------ fake Illustrator, InDesign, Photoshop
class FakeAdobe:
    """Answers each apps_sync script the way the real one would."""

    def __init__(self):
        self.docs: dict[str, list[dict]] = {a: [] for a in apps_sync.ADOBE}
        self.active: dict[str, str] = {}
        self.running = set()
        self.fail: dict[str, Exception] = {}
        self.save_as: dict[str, str] = {}
        self.codes: list[tuple[str, str]] = []

    def add(self, app, path, unsaved=False, active=True):
        self.running.add(app)
        self.docs[app].append({"path": str(path), "unsaved": unsaved})
        if active:
            self.active[app] = str(path)

    def is_running(self, app):
        return app in self.running

    def run_jsx(self, app, code, timeout=120):
        self.codes.append((app, code))
        if app in self.fail:
            raise self.fail[app]
        docs = self.docs[app]
        if "unsaved:!!(" in code:
            return [{"path": d["path"], "unsaved": d["unsaved"], "active": d["path"] == self.active.get(app)}
                    for d in docs]
        if "d.save()" in code:
            want = json.loads(re.search(r"var P=(\[.*?\]),o=", code).group(1))
            out = []
            for d in docs:
                if d["path"] in want:
                    if d["path"] in self.save_as:
                        out.append({"path": d["path"], "ok": False, "error": "it was saved under another name: "
                                    + self.save_as[d["path"]]})
                    else:
                        d["unsaved"] = False
                        out.append({"path": d["path"], "ok": True})
            return out
        if "var T=" in code:
            items = json.loads(re.search(r"var T=(\[.*?\]),o=", code).group(1))
            out = []
            for t in items:
                d = next((x for x in docs if x["path"] == t["path"]), None)
                if d is None:
                    continue
                if d["unsaved"]:
                    out.append({"path": t["path"], "status": "failed", "why": "unsaved"})
                elif t["exists"]:
                    out.append({"path": t["path"], "status": "reloaded"})
                else:
                    docs.remove(d)
                    out.append({"path": t["path"], "status": "closed"})
            return out
        if "return app.activeDocument.fullName.fsName" in code:
            return self.active.get(app, "")
        raise AssertionError(code)


# ------------------------------------------------------------------ the test setup
@pytest.fixture
def apps(tmp_path, monkeypatch):
    """Every app closed to start with; tests open the ones they need."""
    monkeypatch.setattr(settings, "HOME", tmp_path / "ArchApps")
    monkeypatch.setattr(apps_sync, "ASK_SECONDS", 1.0)
    monkeypatch.setattr(apps_sync, "WORK_SECONDS", 1.0)
    monkeypatch.setattr(apps_sync, "_GRACE", 0.0)
    state = types.SimpleNamespace(rhino=FakeRhino(), revit=FakeRevit(), acad=FakeAcad(), adobe=FakeAdobe(),
                                  macacad=None, open=set())

    def running(app, not_running):
        def f():
            if app in state.open:
                return {"connected": True}
            return {"connected": False, "note": getattr(state, f"{app}_note", None) or not_running}
        return f

    monkeypatch.setattr(rhino, "running", running("rhino", rhino.NOT_RUNNING))
    monkeypatch.setattr(revit, "running", running("revit", revit.NOT_RUNNING))
    monkeypatch.setattr(rhino, "call", lambda op, timeout=120, **kw: state.rhino.call(op, timeout, **kw))
    monkeypatch.setattr(revit, "call", lambda op, payload=None, timeout=180: state.revit.call(op, payload, timeout))
    monkeypatch.setattr(autocad, "IS_WIN", True)
    monkeypatch.setattr(autocad, "running", lambda: {"connected": "autocad" in state.open})

    def acad_app():
        if "autocad" not in state.open:
            raise BridgeError("AutoCAD isn't open")
        return state.acad

    def acad_doc():
        if state.acad.active is None:
            raise BridgeError("AutoCAD is open but no drawing is open.")
        return state.acad.active

    monkeypatch.setattr(autocad, "_app", acad_app)
    monkeypatch.setattr(autocad, "_doc", acad_doc)
    monkeypatch.setattr(mac, "is_live", lambda: state.macacad is not None)
    monkeypatch.setattr(autocad, "run_lisp", lambda code, timeout=60: state.macacad.run_lisp(code, timeout))
    monkeypatch.setattr(adobe, "is_running", state.adobe.is_running)
    monkeypatch.setattr(adobe, "run_jsx", state.adobe.run_jsx)
    return state


@pytest.fixture
def proj(tmp_path):
    """A project folder with two drawings, both saved in a first version."""
    root = tmp_path / "Villa"
    (root / "plans").mkdir(parents=True)
    (root / "plans" / "ground.3dm").write_bytes(b"ground v1")
    (root / "board.ai").write_bytes(b"board v1")
    project.init(str(root), "Villa")
    project.commit(str(root), "first")
    return root


def nothing():
    return {"saved": [], "failed": [], "skipped": []}


# ------------------------------------------------------------------ open_documents / unsaved
def test_no_app_open_means_nothing_to_do(apps, proj):
    assert apps_sync.open_documents(str(proj)) == {"documents": [], "skipped": []}
    assert apps_sync.save_documents(str(proj)) == nothing()
    assert apps_sync.unsaved_documents(str(proj)) == []
    assert apps_sync.reload_documents(str(proj), ["board.ai"]) == {
        "reloaded": [], "closed": [], "failed": [], "skipped": []}
    assert apps_sync.reload_documents(str(proj), [])["reloaded"] == []


def test_open_documents_of_every_app_inside_the_project_only(apps, proj, tmp_path):
    apps.open |= {"rhino", "revit", "autocad"}
    apps.rhino.add(proj / "plans" / "ground.3dm", modified=True)
    apps.rhino.add(tmp_path / "elsewhere.3dm", modified=True, active=False)
    apps.rhino.add("", modified=True, active=False)                      # never saved: ignored
    apps.revit.add(proj / "model.rvt", active=True)
    apps.revit.add(proj / "link.rvt", linked=True)                       # a link, not a document
    apps.revit.add(proj / "door.rfa", modified=True, family=True)        # a family, not a project
    apps.acad.add(proj / "site.dwg", saved=False)
    apps.acad.add("", saved=False)                                       # Drawing1: never saved
    apps.adobe.add("photoshop", proj / "render.psd", unsaved=True)
    apps.adobe.add("indesign", tmp_path / "other.indd")
    out = apps_sync.open_documents(str(proj))
    assert out["skipped"] == []
    assert sorted((d["app"], d["path"], d["unsaved"]) for d in out["documents"]) == [
        ("autocad", "site.dwg", True), ("photoshop", "render.psd", True),
        ("revit", "model.rvt", False), ("rhino", "plans/ground.3dm", True)]
    assert sorted(apps_sync.unsaved_documents(str(proj)), key=str) == [
        {"app": "autocad", "path": "site.dwg"}, {"app": "photoshop", "path": "render.psd"},
        {"app": "rhino", "path": "plans/ground.3dm"}]
    assert apps_sync.unsaved_documents(str(proj), ["plans"]) == [{"app": "rhino", "path": "plans/ground.3dm"}]
    assert apps_sync.unsaved_documents(str(proj), [str(proj / "site.dwg"), str(tmp_path / "x")]) == [
        {"app": "autocad", "path": "site.dwg"}]
    assert len(apps_sync.unsaved_documents(str(proj), ["."])) == 3


def test_paths_are_compared_without_upper_lower_case_and_spelled_as_on_disk(apps, proj):
    apps.open.add("rhino")
    apps.rhino.add(str(proj).upper() + "/PLANS/GROUND.3DM", modified=True)
    apps.rhino.add(str(proj) + "/plans/../plans/ground.3dm", modified=True, active=False)  # same file twice
    apps.rhino.add(str(proj) + "/.archgit/HEAD", active=False)
    apps.rhino.add(str(proj), active=False)
    assert apps_sync.unsaved_documents(str(proj)) == [{"app": "rhino", "path": "plans/ground.3dm"}]


def test_relative_paths_helpers(tmp_path):
    root = tmp_path.resolve()
    assert apps_sync._rel(root, None) is None
    assert apps_sync._rel(root, "\x00bad") is None
    assert apps_sync._rel(root, str(tmp_path / "New Folder" / "a.dwg")) == "New Folder/a.dwg"
    assert apps_sync._wanted(root, "a/b.dwg", None)
    assert not apps_sync._wanted(root, "a/b.dwg", ["ab"])
    assert apps_sync._wanted(root, "a/b.dwg", ["A\\"])
    assert apps_sync._real_case(root / "missing", ["x"]) == "x"


def test_an_app_that_is_open_but_cannot_be_asked_is_skipped_with_a_reason(apps, proj):
    apps.rhino_note = "Rhino didn't answer in time (timed out). It may be busy or showing a dialog."
    apps.revit_note = "Revit didn't answer in time."
    apps.open.add("illustrator")
    apps.adobe.running.add("illustrator")
    apps.adobe.fail["illustrator"] = BridgeError("Illustrator script error: boom")
    out = apps_sync.open_documents(str(proj))
    assert out["documents"] == []
    reasons = {s["app"]: s["reason"] for s in out["skipped"]}
    assert reasons == {"rhino": apps.rhino_note, "revit": "Revit didn't answer in time.",
                       "illustrator": "Illustrator script error: boom"}


def test_an_app_that_hangs_is_given_up_on(apps, proj):
    apps.open.add("rhino")
    apps.rhino.add(proj / "plans" / "ground.3dm", modified=True)
    apps.rhino.delay = 1.5
    t = time.time()
    out = apps_sync.open_documents(str(proj))
    assert time.time() - t < 2.9
    assert out["skipped"][0]["app"] == "rhino" and "didn't answer within 1 seconds" in out["skipped"][0]["reason"]


def test_other_errors_are_put_in_plain_words(apps, proj):
    apps.open.add("revit")
    apps.revit.fail = KeyError("x")
    out = apps_sync.open_documents(str(proj))
    assert out["skipped"] == [{"app": "revit", "reason": "Revit didn't answer: 'x'"}]
    assert apps_sync._reason("rhino", ValueError("")) == "Rhino didn't answer: ValueError"


def test_a_missing_root_is_nothing(apps, tmp_path):
    with mock.patch.object(apps_sync, "_resolve", return_value=None):
        assert apps_sync.open_documents(str(tmp_path)) == {"documents": [], "skipped": []}
        assert apps_sync.reload_documents(str(tmp_path), ["a"])["reloaded"] == []


def test_odd_answers_from_an_app_are_ignored(apps, proj):
    apps.open.add("rhino")
    with mock.patch.object(apps_sync, "_rhino_list", return_value=(["junk", {"path": 5}], False)):
        assert apps_sync.open_documents(str(proj))["documents"] == []


def test_a_plain_list_from_rhino_is_accepted(apps, proj):
    apps.open.add("rhino")
    with mock.patch.object(rhino, "call", return_value={"result": [{"path": str(proj / "board.ai")}]}):
        assert apps_sync._rhino_list() == ([{"path": str(proj / "board.ai")}], False)


# ------------------------------------------------------------------ save_documents
def test_save_documents_saves_only_unsaved_project_documents(apps, proj, tmp_path):
    apps.open |= {"rhino", "revit", "autocad"}
    ground = apps.rhino.add(proj / "plans" / "ground.3dm", modified=True)
    outside = apps.rhino.add(tmp_path / "elsewhere.3dm", modified=True, active=False)
    model = apps.revit.add(proj / "model.rvt", modified=True, active=True)
    clean = apps.revit.add(proj / "clean.rvt")
    site = apps.acad.add(proj / "site.dwg", saved=False)
    apps.adobe.add("illustrator", proj / "board.ai", unsaved=True)
    apps.adobe.add("photoshop", proj / "render.psd", unsaved=False)
    out = apps_sync.save_documents(str(proj))
    assert out["failed"] == [] and out["skipped"] == []
    assert sorted((s["app"], s["path"]) for s in out["saved"]) == [
        ("autocad", "site.dwg"), ("illustrator", "board.ai"), ("revit", "model.rvt"),
        ("rhino", "plans/ground.3dm")]
    assert ground.saves == 1 and outside.saves == 0 and model.saves == 1 and clean.saves == 0
    assert site.Saved is True and apps.adobe.docs["illustrator"][0]["unsaved"] is False
    assert apps_sync.unsaved_documents(str(proj)) == []


def test_save_documents_only_the_files_asked_for(apps, proj):
    apps.open.add("rhino")
    ground = apps.rhino.add(proj / "plans" / "ground.3dm", modified=True)
    apps.adobe.add("illustrator", proj / "board.ai", unsaved=True)
    out = apps_sync.save_documents(str(proj), ["board.ai"])
    assert out["saved"] == [{"app": "illustrator", "path": "board.ai"}] and ground.saves == 0


def test_rhino_7_without_save_writes_the_file(apps, proj):
    apps.open.add("rhino")
    apps.rhino.has_open_documents = False  # older Rhino: only the active document
    d = apps.rhino.add(proj / "plans" / "ground.3dm", modified=True, cls=OldRDoc)
    assert apps_sync.save_documents(str(proj))["saved"] == [{"app": "rhino", "path": "plans/ground.3dm"}]
    assert d.saves == 1 and d.Modified is False


def test_save_failures_are_reported_per_document(apps, proj):
    apps.open |= {"rhino", "revit", "autocad"}
    apps.rhino.add(proj / "plans" / "ground.3dm", modified=True, save_ok=False)
    apps.revit.add(proj / "model.rvt", modified=True, read_only=True)
    bad = apps.acad.add(proj / "site.dwg", saved=False)
    bad.fail_save = Exception("drawing is locked")
    apps.acad.add(proj / "ro.dwg", saved=False, read_only=True)
    apps.adobe.add("illustrator", proj / "board.ai", unsaved=True)
    apps.adobe.save_as[str(proj / "board.ai")] = str(proj / "board copy.ai")
    out = apps_sync.save_documents(str(proj))
    assert out["saved"] == []
    reasons = {f["path"]: f["reason"] for f in out["failed"]}
    assert reasons["plans/ground.3dm"] == ("Rhino couldn't save plans/ground.3dm: Rhino didn't save it. "
                                           "Ask the user to save it there.")
    assert "it is open read-only" in reasons["model.rvt"]
    assert "drawing is locked" in reasons["site.dwg"] and "read-only" in reasons["ro.dwg"]
    assert "saved under another name" in reasons["board.ai"]


def test_autocad_that_does_not_mark_the_drawing_saved(apps, proj):
    apps.open.add("autocad")
    d = apps.acad.add(proj / "site.dwg", saved=False)
    d.Save = lambda: None  # AutoCAD ignored the save
    out = apps_sync.save_documents(str(proj))
    assert "AutoCAD didn't save it" in out["failed"][0]["reason"]


def test_a_save_that_hangs_or_breaks_fails_its_documents(apps, proj):
    apps.open.add("rhino")
    apps.rhino.add(proj / "plans" / "ground.3dm", modified=True)
    real = apps.rhino.call

    def slow_save(op, timeout=120, **kw):
        if op == "python" and "Save" in kw["code"]:
            time.sleep(3)
        return real(op, timeout, **kw)

    apps.rhino.call = slow_save
    t = time.time()
    out = apps_sync.save_documents(str(proj))
    assert time.time() - t < 2.9
    assert out["failed"][0]["path"] == "plans/ground.3dm" and "didn't answer within" in out["failed"][0]["reason"]


def test_a_document_that_disappears_before_the_save(apps, proj):
    apps.open.add("revit")
    apps.revit.add(proj / "model.rvt", modified=True)
    with mock.patch.object(apps_sync, "_revit_save", return_value=["junk", {"path": "/elsewhere"}]):
        out = apps_sync.save_documents(str(proj))
    assert "no longer has model.rvt open" in out["failed"][0]["reason"]


def test_a_document_answered_twice_counts_once(apps, proj):
    apps.open.add("revit")
    apps.revit.add(proj / "model.rvt", modified=True)
    p = str(proj / "model.rvt")
    with mock.patch.object(apps_sync, "_revit_save", return_value=[{"path": p, "ok": True}, {"path": p, "ok": False}]):
        assert apps_sync.save_documents(str(proj))["saved"] == [{"app": "revit", "path": "model.rvt"}]


# ------------------------------------------------------------------ AutoCAD on a Mac
def test_mac_autocad_live_mode_off_is_skipped_with_a_reason(apps, proj, monkeypatch):
    monkeypatch.setattr(autocad, "IS_WIN", False)
    monkeypatch.setattr(apps_sync, "_autocad_surely_closed_on_mac", lambda: False)  # AutoCAD may be open
    out = apps_sync.open_documents(str(proj))
    assert out["skipped"][0]["app"] == "autocad" and "ask the user to save it" in out["skipped"][0]["reason"]
    assert "live mode" not in out["skipped"][0]["reason"] and "claude in" not in out["skipped"][0]["reason"]
    assert apps_sync.version_before_change("autocad") is None


def test_mac_autocad_not_running_at_all_is_skipped_silently(apps, proj, monkeypatch):
    monkeypatch.setattr(autocad, "IS_WIN", False)
    monkeypatch.setattr(apps_sync.sys, "platform", "darwin")
    monkeypatch.setattr(launcher, "find", lambda app, version="": ["/Applications/Autodesk/AutoCAD 2026/AutoCAD 2026.app"])
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", ""))
    assert apps_sync.open_documents(str(proj))["skipped"] == []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "12\n", ""))
    assert apps_sync.open_documents(str(proj))["skipped"][0]["app"] == "autocad"

    def broken(*a, **k):
        raise OSError("no pgrep")

    monkeypatch.setattr(subprocess, "run", broken)
    assert apps_sync._autocad_surely_closed_on_mac() is False


@pytest.mark.skipif(sys.platform == "win32", reason="simulates a Mac (Mac-style drawing paths)")
def test_mac_autocad_in_live_mode(apps, proj, monkeypatch):
    monkeypatch.setattr(autocad, "IS_WIN", False)
    (proj / "site.dwg").write_bytes(b"s")
    apps.macacad = FakeMacAcad(str(proj / "site.dwg"), dbmod=4)
    assert apps_sync.unsaved_documents(str(proj)) == [{"app": "autocad", "path": "site.dwg"}]
    assert apps_sync.save_documents(str(proj))["saved"] == [{"app": "autocad", "path": "site.dwg"}]
    assert apps.macacad.dbmod == 0 and apps_sync.unsaved_documents(str(proj)) == []
    apps.macacad.dbmod, apps.macacad.qsave_works = 1, False
    assert "didn't save it" in apps_sync.save_documents(str(proj))["failed"][0]["reason"]
    assert apps_sync._autocad_save(["/other.dwg"])[0]["error"].startswith("it is no longer the drawing")
    # reloading can't be done safely from outside on a Mac: the user is told what to do
    apps.macacad.dbmod = 0
    out = apps_sync.reload_documents(str(proj), ["site.dwg", "gone.dwg"])
    assert out["failed"] == [{"app": "autocad", "path": "site.dwg",
                              "reason": "Close and reopen site.dwg in AutoCAD to see the restored version."}]
    apps.macacad.dbmod = 2
    assert "unsaved changes" in apps_sync.reload_documents(str(proj), ["site.dwg"])["failed"][0]["reason"]
    (proj / "site.dwg").unlink(missing_ok=True)
    apps.macacad.dbmod = 0
    assert "close it in AutoCAD without saving" in \
        apps_sync.reload_documents(str(proj), ["site.dwg"])["failed"][0]["reason"]


def test_mac_autocad_untitled_drawing_is_ignored(apps, proj, monkeypatch):
    monkeypatch.setattr(autocad, "IS_WIN", False)
    apps.macacad = FakeMacAcad("", dbmod=3, titled=0)
    assert apps_sync.open_documents(str(proj)) == {"documents": [], "skipped": []}
    assert apps_sync.version_before_change("autocad") is None
    apps.macacad.run_lisp = lambda code, timeout=60: {"result": "odd"}
    assert apps_sync._mac_state() is None


# ------------------------------------------------------------------ reload_documents
def test_reload_rhino_on_windows(apps, proj):
    apps.open.add("rhino")
    d = apps.rhino.add(proj / "plans" / "ground.3dm")
    out = apps_sync.reload_documents(str(proj), ["plans/ground.3dm", "board.ai"])
    assert out["reloaded"] == [{"app": "rhino", "path": "plans/ground.3dm"}]
    assert apps.rhino.docs[0] is not d and ("open", {"wait": 1.0, "path": d.Path}) in apps.rhino.calls
    apps.rhino.open_works = False
    out = apps_sync.reload_documents(str(proj), ["plans/ground.3dm"])
    assert out["failed"] == [{"app": "rhino", "path": "plans/ground.3dm",
                              "reason": "Close and reopen plans/ground.3dm in Rhino to see the restored version."}]


def test_reload_never_throws_away_unsaved_work(apps, proj):
    apps.open.add("rhino")
    d = apps.rhino.add(proj / "plans" / "ground.3dm", modified=True)
    out = apps_sync.reload_documents(str(proj), ["plans/ground.3dm"])
    assert "unsaved changes in Rhino" in out["failed"][0]["reason"] and "nothing was lost" in out["failed"][0]["reason"]
    assert apps.rhino.docs == [d] and not any(c[0] == "open" for c in apps.rhino.calls)


def test_reload_rhino_closes_a_file_that_is_gone(apps, proj):
    apps.open.add("rhino")
    apps.rhino.add(proj / "plans" / "ground.3dm")
    (proj / "plans" / "ground.3dm").unlink()
    out = apps_sync.reload_documents(str(proj), ["plans/ground.3dm"])
    assert out["closed"] == [{"app": "rhino", "path": "plans/ground.3dm"}]
    apps.rhino.add(proj / "plans" / "ground.3dm")
    apps.rhino.new_works = False
    out = apps_sync.reload_documents(str(proj), ["plans/ground.3dm"])
    assert "isn't in this version any more" in out["failed"][0]["reason"]


def test_reload_rhino_on_a_mac(apps, proj):
    apps.rhino.mac = True
    apps.open.add("rhino")
    apps.rhino.add(proj / "plans" / "ground.3dm")
    apps.rhino.add(proj / "back.3dm", active=False)
    (proj / "back.3dm").write_bytes(b"x")
    apps.rhino.add(proj / "gone.3dm", active=False)
    apps.rhino.open_works = False  # a Mac only brings an open file to the front
    out = apps_sync.reload_documents(str(proj), ["plans/ground.3dm", "back.3dm", "gone.3dm"])
    assert out["reloaded"] == [] and len(out["failed"]) == 3
    assert "isn't in this version any more" in out["failed"][2]["reason"]


def test_reload_rhino_when_the_open_command_breaks(apps, proj):
    apps.open.add("rhino")
    apps.rhino.add(proj / "plans" / "ground.3dm")
    real = apps.rhino.call

    def broken(op, timeout=120, **kw):
        if op == "open":
            raise BridgeError("Rhino reported an error:\nno")
        return real(op, timeout, **kw)

    apps.rhino.call = broken
    out = apps_sync.reload_documents(str(proj), ["plans/ground.3dm"])
    assert "Rhino couldn't reopen plans/ground.3dm (Rhino reported an error:\nno)" in out["failed"][0]["reason"]


def test_reload_when_the_app_stops_answering(apps, proj):
    apps.open.add("revit")
    apps.revit.add(proj / "model.rvt")
    (proj / "model.rvt").write_bytes(b"x")
    with mock.patch.object(apps_sync, "_revit_reload", side_effect=BridgeError("Revit didn't answer in time.")):
        out = apps_sync.reload_documents(str(proj), ["model.rvt"])
    assert out["failed"][0]["reason"].startswith("Revit didn't answer in time. model.rvt wasn't reopened")


def test_reload_revit(apps, proj):
    apps.open.add("revit")
    for n in ("model.rvt", "other.rvt", "busy.rvt", "stuck.rvt"):
        (proj / n).write_bytes(b"x")
    front = apps.revit.add(proj / "model.rvt", active=True)
    apps.revit.add(proj / "other.rvt")
    apps.revit.add(proj / "gone.rvt")
    apps.revit.add(proj / "busy.rvt", modified=True)
    apps.revit.add(proj / "stuck.rvt").fail_close = True
    out = apps_sync.reload_documents(str(proj), ["model.rvt", "other.rvt", "gone.rvt", "busy.rvt", "stuck.rvt",
                                                 "never-open.rvt"])
    assert out["reloaded"] == [{"app": "revit", "path": "other.rvt"}]
    assert out["closed"] == [{"app": "revit", "path": "gone.rvt"}]
    reasons = {f["path"]: f["reason"] for f in out["failed"]}
    assert reasons["model.rvt"] == "Close and reopen model.rvt in Revit to see the restored version."
    assert "unsaved changes" in reasons["busy.rvt"] and "can't close it now" in reasons["stuck.rvt"]
    assert apps.revit.opened == [str(proj / "other.rvt"), str(proj / "model.rvt")]  # user's view back in front
    assert apps.revit.active is front


def test_reload_revit_active_document_that_is_gone(apps, proj):
    apps.open.add("revit")
    apps.revit.add(proj / "gone.rvt", active=True)
    out = apps_sync.reload_documents(str(proj), ["gone.rvt"])
    assert "close it in Revit without saving" in out["failed"][0]["reason"]


def test_reload_autocad_on_windows(apps, proj):
    apps.open.add("autocad")
    (proj / "site.dwg").write_bytes(b"x")
    (proj / "busy.dwg").write_bytes(b"x")
    (proj / "stuck.dwg").write_bytes(b"x")
    front = apps.acad.add(proj / "front.dwg", active=True)
    apps.acad.add(proj / "site.dwg")
    apps.acad.add(proj / "gone.dwg")
    apps.acad.add(proj / "busy.dwg", saved=False)
    apps.acad.add(proj / "stuck.dwg").fail_close = Exception("AutoCAD is busy")
    out = apps_sync.reload_documents(str(proj), ["site.dwg", "gone.dwg", "busy.dwg", "stuck.dwg"])
    assert out["reloaded"] == [{"app": "autocad", "path": "site.dwg"}]
    assert out["closed"] == [{"app": "autocad", "path": "gone.dwg"}]
    reasons = {f["path"]: f["reason"] for f in out["failed"]}
    assert "unsaved changes" in reasons["busy.dwg"] and "AutoCAD is busy" in reasons["stuck.dwg"]
    assert apps.acad.opened == [str(proj / "site.dwg")] and apps.acad.active is front


def test_reload_the_drawing_in_front_in_autocad(apps, proj):
    apps.open.add("autocad")
    (proj / "site.dwg").write_bytes(b"x")
    apps.acad.add(proj / "site.dwg", active=True)
    out = apps_sync.reload_documents(str(proj), ["site.dwg"])
    assert out["reloaded"] == [{"app": "autocad", "path": "site.dwg"}]
    assert apps.acad.active.FullName == str(proj / "site.dwg")


def test_reload_adobe(apps, proj):
    apps.adobe.add("illustrator", proj / "board.ai")
    apps.adobe.add("indesign", proj / "book.indd", unsaved=True)
    apps.adobe.add("photoshop", proj / "gone.psd")
    out = apps_sync.reload_documents(str(proj), ["board.ai", "book.indd", "gone.psd"])
    assert out["reloaded"] == [{"app": "illustrator", "path": "board.ai"}]
    assert out["closed"] == [{"app": "photoshop", "path": "gone.psd"}]
    assert "unsaved changes in InDesign" in out["failed"][0]["reason"]
    reload_code = [c for a, c in apps.adobe.codes if a == "photoshop" and "var T=" in c][0]
    assert "d.revert()" in reload_code and "DialogModes.NO" in reload_code


# ------------------------------------------------------------------ 2B: version before the AI's change
def _auto_versions(proj):
    return [v for v in project.log(str(proj)) if v["message"] == apps_sync.AUTO_MESSAGE]


def test_version_before_change_saves_the_file_once_per_version(apps, proj):
    apps.open.add("rhino")
    apps.rhino.add(proj / "plans" / "ground.3dm")
    (proj / "plans" / "ground.3dm").write_bytes(b"ground v2 (user)")
    (proj / "board.ai").write_bytes(b"board v2 (user)")
    auto = apps_sync.version_before_change("rhino")
    assert auto["file"] == "plans/ground.3dm" and auto["project"] == "Villa"
    [v] = _auto_versions(proj)
    assert v["short"] == auto["auto_version"] and v["author"].startswith("Claude (automatic)")
    assert v["changed"] == ["plans/ground.3dm"]  # only that file: the other change stays unsaved
    assert project.status(str(proj))["changed"] == ["board.ai"]
    # the AI keeps working (and its changes reach the disk): no more automatic versions
    (proj / "plans" / "ground.3dm").write_bytes(b"ground v3 (claude)")
    assert apps_sync.version_before_change("rhino") is None
    assert json.loads((proj / ".archgit" / "auto_versions.json").read_text())  # remembered
    # another drawing still gets its own one, and the first one is still remembered after it
    apps.adobe.add("illustrator", proj / "board.ai")
    assert apps_sync.version_before_change("illustrator")["file"] == "board.ai"
    assert apps_sync.version_before_change("rhino") is None
    # after the user saves a version, the next AI change gets a new automatic version
    project.commit(str(proj), "user's version")
    (proj / "plans" / "ground.3dm").write_bytes(b"ground v4 (user)")
    assert apps_sync.version_before_change("rhino")["file"] == "plans/ground.3dm"
    assert len(_auto_versions(proj)) == 3


def test_version_before_change_with_an_unchanged_file_does_nothing(apps, proj):
    apps.open.add("revit")
    (proj / "model.rvt").write_bytes(b"m1")
    project.commit(str(proj), "model")
    apps.revit.add(proj / "model.rvt", active=True)
    assert apps_sync.version_before_change("revit") is None
    assert _auto_versions(proj) == []
    (proj / "model.rvt").write_bytes(b"m2 (user, saved in Revit)")
    assert apps_sync.version_before_change("revit")["file"] == "model.rvt"
    (proj / "model.rvt").unlink()                                          # deleted: nothing to keep
    assert apps_sync.version_before_change("revit") is None


def test_version_before_change_per_option(apps, proj):
    apps.open.add("rhino")
    apps.rhino.add(proj / "plans" / "ground.3dm")
    (proj / "plans" / "ground.3dm").write_bytes(b"main change")
    assert apps_sync.version_before_change("rhino")["file"] == "plans/ground.3dm"
    project.create_branch(str(proj), "Option B")                          # from the automatic version
    (proj / "plans" / "ground.3dm").write_bytes(b"option B change")
    assert apps_sync.version_before_change("rhino")["file"] == "plans/ground.3dm"   # its own option
    (proj / "plans" / "ground.3dm").write_bytes(b"option B more")
    assert apps_sync.version_before_change("rhino") is None
    project.commit(str(proj), "B saved by the user")
    project.switch(str(proj), "main")
    (proj / "plans" / "ground.3dm").write_bytes(b"main again")
    assert apps_sync.version_before_change("rhino") is None                # main's entry was kept
    assert apps_sync._base_version(proj) != "none"


def test_only_automatic_versions_so_far(apps, tmp_path):
    root = tmp_path / "Auto"
    root.mkdir()
    (root / "a.3dm").write_bytes(b"a")
    project.init(str(root), "Auto")
    apps.open.add("rhino")
    apps.rhino.add(root / "a.3dm")
    assert apps_sync.version_before_change("rhino")["file"] == "a.3dm"
    assert apps_sync._base_version(root) == "none"
    (root / "a.3dm").write_bytes(b"a2")
    assert apps_sync.version_before_change("rhino") is None


def test_version_before_change_in_a_project_without_versions(apps, tmp_path):
    root = tmp_path / "New"
    root.mkdir()
    (root / "site.dwg").write_bytes(b"s")
    (root / "notes.txt").write_bytes(b"n")
    project.init(str(root), "New")
    apps.open.add("autocad")
    apps.acad.add(root / "site.dwg", active=True)
    auto = apps_sync.version_before_change("autocad")
    assert auto["file"] == "site.dwg"
    [v] = project.log(str(root))
    assert v["added"] == ["site.dwg"] and project.status(str(root))["added"] == ["notes.txt"]


def test_version_before_change_when_nothing_is_needed(apps, proj, tmp_path):
    assert apps_sync.version_before_change("sketchup") is None
    assert apps_sync.version_before_change("rhino") is None                # Rhino isn't open
    apps.open.add("rhino")
    apps.rhino.add("")                                                     # never saved
    assert apps_sync.version_before_change("rhino") is None
    apps.rhino.add(tmp_path / "loose.3dm")                                 # not in a project
    (tmp_path / "loose.3dm").write_bytes(b"x")
    assert apps_sync.version_before_change("rhino") is None
    apps.rhino.add(proj / "missing.3dm")                                   # file not on disk
    assert apps_sync.version_before_change("rhino") is None
    (proj / "temp.tmp").write_bytes(b"x")                                  # ignored by the project
    apps.rhino.add(proj / "temp.tmp")
    assert apps_sync.version_before_change("rhino") is None
    apps.rhino.fail = BridgeError("Rhino isn't connected.")
    assert apps_sync.version_before_change("rhino") is None
    with mock.patch.object(apps_sync, "_rel", return_value=None):
        apps.rhino.fail = None
        apps.rhino.add(proj / "board.ai")
        assert apps_sync.version_before_change("rhino") is None
    assert apps_sync.version_before_change("photoshop") is None           # Photoshop isn't open
    apps.adobe.add("photoshop", "")
    assert apps_sync.version_before_change("photoshop") is None


def test_version_before_change_ignored_file_in_a_new_project(apps, tmp_path):
    root = tmp_path / "Fresh"
    root.mkdir()
    (root / "x.tmp").write_bytes(b"x")
    project.init(str(root), "Fresh")
    apps.open.add("rhino")
    apps.rhino.add(root / "x.tmp")
    assert apps_sync.version_before_change("rhino") is None


def test_version_before_change_never_raises(apps, proj):
    apps.open.add("rhino")
    apps.rhino.add(proj / "plans" / "ground.3dm")
    (proj / "plans" / "ground.3dm").write_bytes(b"changed")
    with mock.patch.object(project, "commit", side_effect=RuntimeError("disk full")):
        assert apps_sync.version_before_change("rhino") is None
    (proj / ".archgit" / "auto_versions.json").write_text("[1, 2]")      # damaged memory file
    assert apps_sync._auto_read(proj) == {}
    (proj / ".archgit" / "auto_versions.json").write_text("{not json")
    assert apps_sync.version_before_change("rhino")["file"] == "plans/ground.3dm"


def test_version_before_change_autocad_windows_without_a_drawing(apps, proj):
    apps.open.add("autocad")
    assert apps_sync.version_before_change("autocad") is None


def test_version_before_change_mac_autocad(apps, proj, monkeypatch):
    monkeypatch.setattr(autocad, "IS_WIN", False)
    (proj / "site.dwg").write_bytes(b"s")
    apps.macacad = FakeMacAcad(str(proj / "site.dwg"))
    assert apps_sync.version_before_change("autocad")["file"] == "site.dwg"


# ------------------------------------------------------------------ the real ExtendScript, in node
NODE = shutil.which("node")

FAKE_DOM = r"""
function F(p){this.fsName=p;this.exists=EXISTS.indexOf(p)>=0;}
function File(p){return new F(p);}
var log=[];
function Doc(p,saved,modified){this.fullName=p?new F(p):null;this.saved=saved;this.modified=modified;this.name=p;}
Doc.prototype.save=function(){if(this.fullName.fsName.indexOf('fail')>=0)throw new Error('disk full');
  this.saved=true;this.modified=false;log.push('save '+this.fullName.fsName);};
Doc.prototype.close=function(o){log.push('close '+this.fullName.fsName+' '+o);var i=app.documents.indexOf(this);app.documents.splice(i,1);};
Doc.prototype.revert=function(){log.push('revert '+this.fullName.fsName);};
Doc.prototype.activate=function(){app._active=this;};
var SaveOptions={DONOTSAVECHANGES:'nosave',NO:'no'};var DialogModes={NO:'dlgno'};
var UserInteractionLevel={DONTDISPLAYALERTS:'quiet'};var UserInteractionLevels={NEVER_INTERACT:'never'};
var app={documents:DOCS,displayDialogs:'all',userInteractionLevel:'all',scriptPreferences:{userInteractionLevel:'all'},
  open:function(f){var d=new Doc(f.fsName,true,false);this.documents.push(d);this._active=d;log.push('open '+f.fsName);return d;}};
Object.defineProperty(app,'activeDocument',{get:function(){if(!this._active)throw new Error('none');return this._active;},
  set:function(d){this._active=d;}});
for(var k=0;k<DOCS.length;k++){if(!DOCS[k].fullName)DOCS[k].fullName=undefined;}
"""


def _run_node(app, code, docs, exists, active):
    docs_js = ",".join(f"new Doc({json.dumps(p)},{json.dumps(s)},{json.dumps(m)})" for p, s, m in docs)
    prog = (f"var EXISTS={json.dumps(exists)};var DOCS=[{docs_js}];" + FAKE_DOM
            + f"app._active=DOCS[{active}]||null;"
            + "DOCS.forEach(function(d){if(d.fullName===undefined)Object.defineProperty(d,'fullName',"
              "{get:function(){throw new Error('not saved');}});});"
            + "var __out=eval(" + json.dumps(adobe.wrap(code)) + ");console.log(JSON.stringify({out:JSON.parse(__out),log:log,"
              "dlg:app.displayDialogs,ui:app.userInteractionLevel,sp:app.scriptPreferences.userInteractionLevel,"
              "front:app._active&&app._active.fullName.fsName}));")
    r = subprocess.run([NODE, "-e", prog], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.mark.skipif(NODE is None, reason="node isn't installed")
@pytest.mark.parametrize("app", apps_sync.ADOBE)
def test_the_adobe_scripts_really_run(app):
    ind = app == "indesign"
    # (path, saved, modified): InDesign uses `modified`, the others `saved`
    docs = [("/p/a.x", ind, ind), ("/p/b.x", True, False), ("", False, True), ("/p/fail.x", False, True)]
    res = _run_node(app, apps_sync._jsx(app, apps_sync._JSX_LIST), docs, [], 1)
    assert res["out"]["result"] == [
        {"path": "/p/a.x", "unsaved": True, "active": False}, {"path": "/p/b.x", "unsaved": False, "active": True},
        {"path": "/p/fail.x", "unsaved": True, "active": False}]
    res = _run_node(app, apps_sync._jsx(app, apps_sync._JSX_SAVE, PATHS=["/p/a.x", "/p/fail.x"]), docs, [], 0)
    assert res["out"]["result"][0] == {"path": "/p/a.x", "ok": True}
    assert res["out"]["result"][1]["ok"] is False and "disk full" in res["out"]["result"][1]["error"]
    assert res["dlg"] == "all" and res["ui"] == "all" and res["sp"] == "all"  # put back afterwards
    items = [{"path": "/p/a.x", "exists": True}, {"path": "/p/b.x", "exists": True},
             {"path": "/p/gone.x", "exists": True}, {"path": "/p/fail.x", "exists": False}]
    docs2 = [("/p/a.x", ind, ind), ("/p/b.x", True, False), ("/p/fail.x", True, False), ("/p/c.x", True, False)]
    res = _run_node(app, apps_sync._jsx(app, apps_sync._JSX_RELOAD, ITEMS=items), docs2, ["/p/b.x"], 3)
    assert res["out"]["result"] == [{"path": "/p/a.x", "status": "failed", "why": "unsaved"},
                                    {"path": "/p/b.x", "status": "reloaded"},
                                    {"path": "/p/fail.x", "status": "closed"}]
    assert ("revert /p/b.x" in res["log"]) == (app == "photoshop")
    assert res["front"] == "/p/c.x"  # the user's document is in front again
