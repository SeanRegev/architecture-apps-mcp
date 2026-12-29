"""Black-box tests of the project version-control contract (project.py docstrings).

Written from the contract alone, with real folders on disk and binary stand-ins for the files an
architect keeps (DWG, 3DM, INDD, PDF). Every promise in the docstrings has a test named after it.
"""
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "src"))

from arch_apps_mcp.versions import project  # noqa: E402
from arch_apps_mcp.versions.project import ProjectError  # noqa: E402
from arch_apps_mcp.core.errors import BridgeError  # noqa: E402


# ------------------------------------------------------------------ test data

def blob(tag: str, version: int) -> bytes:
    """A small binary 'file': null bytes, bytes that are not UTF-8, CRLF that must survive as-is."""
    return (b"\x00\x01ARCH\xff\xfe\x80" + tag.encode() + b"\x00v" + bytes([version])
            + b"\r\n\x89PNG\x00\xc3\x28\xa0\xa1" + bytes(range(256)) * version)


PLAN, MODEL, SHEETS, A101, DETAILS = "plan.dwg", "model.3dm", "sheets.indd", "Sheets/A101.pdf", "details.dwg"
ARCHIGNORE_TEXT = b"# renders are made again from the model\nRenders/\n*.psd\n"

# Files that must never be tracked, nor touched by restore/switch/stash/undo.
IGNORED = {
    "plan_backup-2026-11-19.dwg": blob("plan-backup", 1),
    "model.3dmbak": blob("rhino-backup", 1),
    "~$sheet.indd": blob("indd-lock", 1),
    ".DS_Store": b"\x00\x00\x00\x01Bud1\x00",
    "Tower.0001.rvt": blob("revit-backup", 1),
    ".archapps-versions/plan.dwg": blob("old-plan", 1),
    "Sheets/.archapps-versions/A101.pdf": blob("old-a101", 1),
    "Sheets/A101_backup-2026-11-18.pdf": blob("a101-backup", 1),
    "Renders/view1.png": blob("render", 1),          # .archignore: Renders/
    "Boards/board.psd": blob("psd", 1),              # .archignore: *.psd
    "plan.dwl": blob("autocad-lock", 1),
    "notes.tmp": blob("tmp", 1),
}

FIRST_FILES = sorted([".archignore", A101, MODEL, PLAN, SHEETS, "Tower.rvt"])

COMMIT_KEYS = {"id", "short", "message", "branch", "date", "author", "added", "changed", "deleted"}
LOG_KEYS = {"id", "short", "message", "date", "author", "branch_heads", "tags", "added", "changed", "deleted"}
STATUS_KEYS = {"project", "root", "branch", "head", "added", "changed", "deleted", "clean", "large", "put_aside"}
HEX40 = re.compile(r"^[0-9a-f]{40}$")


class Proj:
    """A project folder on disk with small helpers."""

    def __init__(self, root: Path):
        self.root = root
        self.p = str(root)

    def write(self, rel: str, data: bytes):
        f = self.root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)

    def read(self, rel: str) -> bytes:
        return (self.root / rel).read_bytes()

    def exists(self, rel: str) -> bool:
        return (self.root / rel).exists()

    def rm(self, rel: str):
        (self.root / rel).unlink()

    def snapshot(self) -> dict:
        """Every file on disk (ignored ones included), except the hidden repo."""
        out = {}
        for f in self.root.rglob("*"):
            rel = f.relative_to(self.root).as_posix()
            if f.is_file() and not rel.startswith(project.REPO_DIR + "/"):
                out[rel] = f.read_bytes()
        return out

    def state(self) -> dict:
        """Everything undo must put back: files on disk and all refs."""
        st = project.status(self.p)
        br = project.branches(self.p)
        return {
            "files": self.snapshot(),
            "head": st["head"],
            "branch": st["branch"],
            "branches": sorted((b["name"], b["head"]) for b in br["branches"]),
            "current": br["current"],
            "tags": sorted((t["name"], t["id"]) for t in project.tags(self.p)),
            "stashes": [(s["message"], s["files"]) for s in project.stash_list(self.p)],
        }


def make_files(p: Proj):
    p.write(PLAN, blob("plan", 1))
    p.write(MODEL, blob("model", 1))
    p.write(SHEETS, blob("sheets", 1))
    p.write(A101, blob("a101", 1))
    p.write("Tower.rvt", blob("revit", 1))   # a real Revit model: tracked (only Tower.0001.rvt is a backup)
    p.write(project.IGNORE_FILE, ARCHIGNORE_TEXT)
    for rel, data in IGNORED.items():
        p.write(rel, data)


def assert_ignored_untouched(p: Proj):
    for rel, data in IGNORED.items():
        assert p.exists(rel), f"ignored file {rel} was deleted"
        assert p.read(rel) == data, f"ignored file {rel} was changed"


def assert_short(short: str, full: str):
    assert HEX40.match(full), full
    assert isinstance(short, str) and len(short) == 8 and full.startswith(short)


def assert_iso_with_offset(d: str):
    assert isinstance(d, str)
    parsed = datetime.fromisoformat(d)
    assert parsed.tzinfo is not None and parsed.utcoffset() is not None, d


def assert_changes_shape(r: dict):
    for k in ("added", "changed", "deleted"):
        assert isinstance(r[k], list)
        assert r[k] == sorted(r[k]), f"{k} not sorted: {r[k]}"
        assert all("\\" not in f for f in r[k])


def empty_changes(r: dict) -> bool:
    return r["added"] == [] and r["changed"] == [] and r["deleted"] == []


# ------------------------------------------------------------------ fixtures

@pytest.fixture
def proj(tmp_path) -> Proj:
    """Initialised project 'Tower', no commits yet."""
    p = Proj(tmp_path / "Tower")
    p.root.mkdir()
    make_files(p)
    project.init(p.p, "Tower")
    return p


@pytest.fixture
def hist(proj):
    """Three commits on main:
    c1 "Concept"          - everything added
    c2 "Client comments"  - plan.dwg v2, details.dwg added
    c3 "Facade study"     - model.3dm v2, sheets.indd v2
    """
    ids = {}
    ids["c1"] = project.commit(proj.p, "Concept", author="Dana")["id"]
    proj.write(PLAN, blob("plan", 2))
    proj.write(DETAILS, blob("details", 1))
    ids["c2"] = project.commit(proj.p, "Client comments", author="Dana")["id"]
    proj.write(MODEL, blob("model", 2))
    proj.write(SHEETS, blob("sheets", 2))
    ids["c3"] = project.commit(proj.p, "Facade study", author="Dana")["id"]
    return proj, ids


def short(i: str) -> str:
    return i[:8]


# ------------------------------------------------------------------ errors

def test_project_error_is_a_bridge_error():
    assert issubclass(ProjectError, BridgeError)


NOT_A_PROJECT_CALLS = [
    ("status", lambda d: project.status(d)),
    ("commit", lambda d: project.commit(d, "x")),
    ("log", lambda d: project.log(d)),
    ("diff", lambda d: project.diff(d, "HEAD")),
    ("restore", lambda d: project.restore(d, "HEAD")),
    ("revert", lambda d: project.revert(d, "HEAD")),
    ("branches", lambda d: project.branches(d)),
    ("create_branch", lambda d: project.create_branch(d, "option-b")),
    ("switch", lambda d: project.switch(d, "main")),
    ("delete_branch", lambda d: project.delete_branch(d, "option-b")),
    ("tag", lambda d: project.tag(d, "approved")),
    ("tags", lambda d: project.tags(d)),
    ("stash_save", lambda d: project.stash_save(d)),
    ("stash_list", lambda d: project.stash_list(d)),
    ("stash_pop", lambda d: project.stash_pop(d)),
    ("operations", lambda d: project.operations(d)),
    ("undo_last_operation", lambda d: project.undo_last_operation(d)),
]


@pytest.mark.parametrize("name,call", NOT_A_PROJECT_CALLS, ids=[n for n, _ in NOT_A_PROJECT_CALLS])
def test_every_function_outside_a_project_raises_project_error(tmp_path, name, call):
    folder = tmp_path / "NotAProject"
    folder.mkdir()
    (folder / PLAN).write_bytes(blob("plan", 1))
    with pytest.raises(ProjectError):
        call(str(folder))


def test_errors_can_be_caught_as_bridge_error(tmp_path):
    with pytest.raises(BridgeError):
        project.status(str(tmp_path))


# ------------------------------------------------------------------ find_project

def test_find_project_from_nested_file_returns_root(proj):
    found = project.find_project(str(proj.root / A101))
    assert isinstance(found, str)
    assert Path(found).resolve() == proj.root.resolve()
    assert Path(found).is_absolute()


def test_find_project_from_root_and_subfolder(proj):
    assert Path(project.find_project(proj.p)).resolve() == proj.root.resolve()
    assert Path(project.find_project(str(proj.root / "Sheets"))).resolve() == proj.root.resolve()


def test_find_project_outside_returns_none(tmp_path):
    other = tmp_path / "Elsewhere"
    other.mkdir()
    (other / PLAN).write_bytes(b"x")
    assert project.find_project(str(other / PLAN)) is None
    assert project.find_project(str(other)) is None


# ------------------------------------------------------------------ init

def test_init_returns_documented_shape(tmp_path):
    p = Proj(tmp_path / "Tower")
    p.root.mkdir()
    make_files(p)
    r = project.init(p.p, "Tower")
    assert set(r) == {"project", "root", "branch", "files"}
    assert r["project"] == "Tower"
    assert Path(r["root"]).is_absolute() and Path(r["root"]).resolve() == p.root.resolve()
    assert r["branch"] == "main"


def test_init_lists_tracked_files_sorted_relative_forward_slashes_without_ignored(tmp_path):
    p = Proj(tmp_path / "Tower")
    p.root.mkdir()
    make_files(p)
    (p.root / "EmptyFolder").mkdir()
    r = project.init(p.p, "Tower")
    assert r["files"] == FIRST_FILES
    for rel in IGNORED:
        assert rel not in r["files"]
    assert not any(f.startswith(project.REPO_DIR) for f in r["files"])


def test_init_creates_hidden_repo_folder(proj):
    assert (proj.root / project.REPO_DIR).is_dir()


def test_init_makes_no_commit(proj):
    st = project.status(proj.p)
    assert st["head"] is None
    assert st["branch"] == "main"


def test_init_missing_folder_raises(tmp_path):
    with pytest.raises(ProjectError):
        project.init(str(tmp_path / "DoesNotExist"), "Ghost")


def test_init_already_a_project_raises_and_names_it(proj):
    with pytest.raises(ProjectError) as e:
        project.init(proj.p, "Other name")
    assert "Tower" in str(e.value)


def test_init_inside_another_project_raises(proj):
    with pytest.raises(ProjectError):
        project.init(str(proj.root / "Sheets"), "Sheets only")
    assert not (proj.root / "Sheets" / project.REPO_DIR).exists()


# ------------------------------------------------------------------ status

def test_status_shape_before_first_commit(proj):
    st = project.status(proj.p)
    assert set(st) == STATUS_KEYS
    assert st["project"] == "Tower"
    assert Path(st["root"]).resolve() == proj.root.resolve()
    assert st["head"] is None
    assert st["added"] == FIRST_FILES
    assert st["changed"] == [] and st["deleted"] == []
    assert st["clean"] is False
    assert st["large"] == []
    assert st["put_aside"] == 0


def test_status_clean_after_commit(proj):
    c = project.commit(proj.p, "Concept")
    st = project.status(proj.p)
    assert st["clean"] is True
    assert empty_changes(st)
    assert st["head"] == c["short"]


def test_status_lists_added_changed_deleted_sorted(hist):
    p, ids = hist
    p.write(PLAN, blob("plan", 3))
    p.write(MODEL, blob("model", 3))
    p.write("Sheets/A102.pdf", blob("a102", 1))
    p.write("zz_site.dwg", blob("site", 1))
    p.rm(A101)
    st = project.status(p.p)
    assert_changes_shape(st)
    assert st["changed"] == [MODEL, PLAN]
    assert st["added"] == ["Sheets/A102.pdf", "zz_site.dwg"]
    assert st["deleted"] == [A101]
    assert st["clean"] is False
    assert st["head"] == short(ids["c3"])


def test_status_works_from_nested_file_path(hist):
    p, ids = hist
    st = project.status(str(p.root / A101))
    assert st["head"] == short(ids["c3"])
    assert st["clean"] is True


def test_status_ignores_changes_to_ignored_files(hist):
    p, _ = hist
    for rel in IGNORED:
        p.write(rel, b"\x00changed\xff")
    p.write("Sheets/new_backup-2026-11-19.pdf", b"x")
    p.write("Tower.0002.rvt", b"x")
    p.write("Family.0001.rfa", b"x")
    p.write("drawing.bak", b"x")
    p.write("drawing.dwg~", b"x")
    p.write("Thumbs.db", b"x")
    p.write("desktop.ini", b"x")
    p.write("layout.idlk", b"x")
    p.write("model.rhl", b"x")
    p.write("Renders/sub/deep.png", b"x")
    st = project.status(p.p)
    assert st["clean"] is True, st


def test_status_does_not_track_empty_folders(hist):
    p, _ = hist
    (p.root / "Empty" / "Deeper").mkdir(parents=True)
    assert project.status(p.p)["clean"] is True


def test_status_lists_large_tracked_files(hist):
    p, _ = hist
    big = p.root / "scan.e57"
    with open(big, "wb") as f:
        f.truncate(project.LARGE_FILE_BYTES + 1)   # sparse: cheap on disk
    with open(p.root / "small.dwg", "wb") as f:
        f.write(b"\x00" * 10)
    st = project.status(p.p)
    assert st["large"] == ["scan.e57"]


def test_status_put_aside_counts_stashes(hist):
    p, _ = hist
    p.write(PLAN, blob("plan", 7))
    project.stash_save(p.p, "first")
    p.write(MODEL, blob("model", 7))
    project.stash_save(p.p, "second")
    assert project.status(p.p)["put_aside"] == 2


# ------------------------------------------------------------------ commit

def test_commit_returns_documented_shape(proj):
    c = project.commit(proj.p, "Concept", author="Dana Levi")
    assert set(c) == COMMIT_KEYS
    assert_short(c["short"], c["id"])
    assert c["message"] == "Concept"
    assert c["branch"] == "main"
    assert c["author"] == "Dana Levi"
    assert_iso_with_offset(c["date"])
    assert_changes_shape(c)


def test_first_commit_adds_all_tracked_files(proj):
    c = project.commit(proj.p, "Concept")
    assert c["added"] == FIRST_FILES
    assert c["changed"] == [] and c["deleted"] == []


def test_commit_author_defaults_to_a_user_name(proj):
    c = project.commit(proj.p, "Concept")
    assert isinstance(c["author"], str) and c["author"].strip()


def test_commit_all_changes(hist):
    p, ids = hist
    p.write(PLAN, blob("plan", 3))
    p.write("Sheets/A102.pdf", blob("a102", 1))
    p.rm(A101)
    c = project.commit(p.p, "Sheet set update")
    assert c["changed"] == [PLAN]
    assert c["added"] == ["Sheets/A102.pdf"]
    assert c["deleted"] == [A101]
    assert project.status(p.p)["clean"] is True


def test_commit_selected_files_including_a_deleted_one(hist):
    p, _ = hist
    p.write(PLAN, blob("plan", 3))
    p.write(MODEL, blob("model", 3))
    p.rm(A101)
    c = project.commit(p.p, "Plan only", files=[PLAN, A101])
    assert c["changed"] == [PLAN]
    assert c["deleted"] == [A101]
    assert c["added"] == []
    st = project.status(p.p)
    assert st["changed"] == [MODEL]
    assert st["deleted"] == [] and st["added"] == []
    assert st["head"] == c["short"]


def test_commit_nothing_to_commit_raises(hist):
    p, ids = hist
    with pytest.raises(ProjectError):
        project.commit(p.p, "Nothing")
    assert project.status(p.p)["head"] == short(ids["c3"])


def test_commit_only_ignored_changes_is_nothing_to_commit(hist):
    p, _ = hist
    p.write("plan_backup-2026-11-20.dwg", blob("b", 1))
    p.write(".DS_Store", b"changed")
    with pytest.raises(ProjectError):
        project.commit(p.p, "Nothing real")


def test_commit_empty_message_raises(hist):
    p, ids = hist
    p.write(PLAN, blob("plan", 3))
    with pytest.raises(ProjectError):
        project.commit(p.p, "")
    assert project.status(p.p)["head"] == short(ids["c3"])


def test_commit_unknown_file_raises(hist):
    p, ids = hist
    p.write(PLAN, blob("plan", 3))
    with pytest.raises(ProjectError):
        project.commit(p.p, "Typo", files=["plna.dwg"])
    assert project.status(p.p)["head"] == short(ids["c3"])


def test_commit_unchanged_file_raises(hist):
    p, ids = hist
    p.write(PLAN, blob("plan", 3))
    with pytest.raises(ProjectError):
        project.commit(p.p, "Model", files=[MODEL])
    assert project.status(p.p)["head"] == short(ids["c3"])


def test_commit_ignored_file_raises(hist):
    p, _ = hist
    p.write(PLAN, blob("plan", 3))
    p.write("plan_backup-2026-11-19.dwg", blob("b", 9))
    with pytest.raises(ProjectError):
        project.commit(p.p, "Backup", files=["plan_backup-2026-11-19.dwg"])


def test_commit_never_tracks_ignored_files(hist):
    p, ids = hist
    for entry in project.log(p.p):
        for rel in IGNORED:
            assert rel not in entry["added"] + entry["changed"] + entry["deleted"]


# ------------------------------------------------------------------ log

def test_log_newest_first_with_documented_keys(hist):
    p, ids = hist
    entries = project.log(p.p)
    assert [e["id"] for e in entries] == [ids["c3"], ids["c2"], ids["c1"]]
    assert [e["message"] for e in entries] == ["Facade study", "Client comments", "Concept"]
    for e in entries:
        assert set(e) == LOG_KEYS
        assert_short(e["short"], e["id"])
        assert_iso_with_offset(e["date"])
        assert e["author"] == "Dana"
        assert_changes_shape(e)


def test_log_changes_are_against_first_parent(hist):
    p, ids = hist
    e3, e2, e1 = project.log(p.p)
    assert e2["changed"] == [PLAN] and e2["added"] == [DETAILS] and e2["deleted"] == []
    assert e3["changed"] == [MODEL, SHEETS] and e3["added"] == [] and e3["deleted"] == []


def test_log_first_commit_is_all_added(hist):
    p, ids = hist
    first = project.log(p.p)[-1]
    assert first["added"] == FIRST_FILES
    assert first["changed"] == [] and first["deleted"] == []


def test_log_limit(hist):
    p, ids = hist
    assert [e["id"] for e in project.log(p.p, limit=2)] == [ids["c3"], ids["c2"]]


def test_log_file_filter_only_commits_that_touched_it(hist):
    p, ids = hist
    assert [e["id"] for e in project.log(p.p, file=PLAN)] == [ids["c2"], ids["c1"]]
    assert [e["id"] for e in project.log(p.p, file=A101)] == [ids["c1"]]
    assert [e["id"] for e in project.log(p.p, file=MODEL)] == [ids["c3"], ids["c1"]]


def test_log_ref_filter(hist):
    p, ids = hist
    assert [e["id"] for e in project.log(p.p, ref=ids["c2"])] == [ids["c2"], ids["c1"]]
    assert [e["id"] for e in project.log(p.p, ref="HEAD~2")] == [ids["c1"]]


def test_log_ref_filter_by_branch_name(hist):
    p, ids = hist
    project.create_branch(p.p, "option-b")
    p.write(PLAN, blob("plan", 9))
    b1 = project.commit(p.p, "Option B plan")["id"]
    project.switch(p.p, "main")
    assert [e["id"] for e in project.log(p.p)] == [ids["c3"], ids["c2"], ids["c1"]]
    assert [e["id"] for e in project.log(p.p, ref="option-b")] == [b1, ids["c3"], ids["c2"], ids["c1"]]


def test_log_entries_carry_branch_heads_and_tags(hist):
    p, ids = hist
    project.create_branch(p.p, "option-b", from_ref=ids["c2"], switch=False)
    project.tag(p.p, "client approved 3 Dec", ref=ids["c1"])
    e3, e2, e1 = project.log(p.p)
    assert e3["branch_heads"] == ["main"]
    assert e2["branch_heads"] == ["option-b"]
    assert e1["branch_heads"] == []
    assert e1["tags"] == ["client approved 3 Dec"]
    assert e2["tags"] == [] and e3["tags"] == []


def test_log_unknown_ref_raises(hist):
    p, _ = hist
    with pytest.raises(ProjectError):
        project.log(p.p, ref="no-such-option")


# ------------------------------------------------------------------ diff

def test_diff_between_commits(hist):
    p, ids = hist
    d = project.diff(p.p, ids["c1"], ids["c3"])
    assert set(d) == {"old", "new", "added", "changed", "deleted"}
    assert d["old"] == short(ids["c1"]) and d["new"] == short(ids["c3"])
    assert d["added"] == [DETAILS]
    assert d["changed"] == [MODEL, PLAN, SHEETS]
    assert d["deleted"] == []


def test_diff_backwards_shows_deletions(hist):
    p, ids = hist
    d = project.diff(p.p, ids["c3"], ids["c1"])
    assert d["deleted"] == [DETAILS]
    assert d["added"] == []


def test_diff_against_disk(hist):
    p, ids = hist
    p.write(PLAN, blob("plan", 5))
    p.write("Sheets/A102.pdf", blob("a102", 1))
    p.rm(A101)
    p.write("plan_backup-2026-11-19.dwg", b"changed ignored")
    d = project.diff(p.p, "HEAD")
    assert d["old"] == short(ids["c3"])
    assert d["new"] == "disk"
    assert d["changed"] == [PLAN]
    assert d["added"] == ["Sheets/A102.pdf"]
    assert d["deleted"] == [A101]


def test_diff_same_version_is_empty(hist):
    p, ids = hist
    assert empty_changes(project.diff(p.p, ids["c2"], ids["c2"]))
    assert empty_changes(project.diff(p.p, "HEAD"))


@pytest.mark.parametrize("make_ref", [
    lambda ids: ids["c2"],
    lambda ids: ids["c2"][:4],
    lambda ids: ids["c2"][:8],
    lambda ids: "HEAD~1",
    lambda ids: "option-b",
    lambda ids: "approved 1",
], ids=["full-id", "prefix-4", "short-8", "HEAD~1", "branch", "tag"])
def test_refs_resolve_by_every_documented_form(hist, make_ref):
    p, ids = hist
    project.create_branch(p.p, "option-b", from_ref=ids["c2"], switch=False)
    project.tag(p.p, "approved 1", ref=ids["c2"])
    d = project.diff(p.p, make_ref(ids), "HEAD")
    assert d["old"] == short(ids["c2"])
    assert d["new"] == short(ids["c3"])


def test_ref_head_and_head_tilde(hist):
    p, ids = hist
    assert project.diff(p.p, "HEAD")["old"] == short(ids["c3"])
    assert project.diff(p.p, "HEAD~2", "HEAD~1") == {
        "old": short(ids["c1"]), "new": short(ids["c2"]),
        "added": [DETAILS], "changed": [PLAN], "deleted": []}


@pytest.mark.parametrize("bad", ["nope", "HEAD~9", "0000000", "zzzz", "main~99"])
def test_unknown_ref_raises(hist, bad):
    p, _ = hist
    with pytest.raises(ProjectError):
        project.diff(p.p, bad)


def test_prefix_shorter_than_four_chars_is_not_a_ref(hist):
    p, ids = hist
    with pytest.raises(ProjectError):
        project.diff(p.p, ids["c2"][:3])


# ------------------------------------------------------------------ restore

def test_restore_single_file_from_old_version(hist):
    p, ids = hist
    r = project.restore(p.p, ids["c1"], files=[PLAN])
    assert set(r) == {"restored", "deleted", "from", "put_aside"}
    assert r["restored"] == [PLAN]
    assert r["deleted"] == []
    assert r["from"] == short(ids["c1"])
    assert r["put_aside"] is None
    assert p.read(PLAN) == blob("plan", 1)
    assert p.read(MODEL) == blob("model", 2)


def test_restore_does_not_move_branch_and_shows_as_uncommitted(hist):
    p, ids = hist
    project.restore(p.p, ids["c1"], files=[PLAN])
    st = project.status(p.p)
    assert st["head"] == short(ids["c3"])
    assert st["branch"] == "main"
    assert st["changed"] == [PLAN]
    assert project.log(p.p)[0]["id"] == ids["c3"]


def test_restore_then_commit_goes_back(hist):
    p, ids = hist
    project.restore(p.p, ids["c1"])
    c = project.commit(p.p, "Back to concept")
    assert empty_changes(project.diff(p.p, ids["c1"], c["id"]))


def test_restore_whole_project_deletes_files_added_later(hist):
    p, ids = hist
    r = project.restore(p.p, ids["c1"])
    assert r["deleted"] == [DETAILS]
    assert not p.exists(DETAILS)
    assert set([PLAN, MODEL, SHEETS]) <= set(r["restored"])
    assert r["restored"] == sorted(r["restored"])
    assert p.read(PLAN) == blob("plan", 1)
    assert p.read(MODEL) == blob("model", 1)
    assert p.read(SHEETS) == blob("sheets", 1)
    assert p.read(A101) == blob("a101", 1)
    st = project.status(p.p)
    assert st["head"] == short(ids["c3"])
    assert st["deleted"] == [DETAILS]
    assert st["changed"] == [MODEL, PLAN, SHEETS]


def test_restore_never_touches_ignored_files(hist):
    p, ids = hist
    project.restore(p.p, ids["c1"])
    assert_ignored_untouched(p)


def test_restore_preserves_bytes_in_subfolder(hist):
    p, ids = hist
    p.write(A101, blob("a101", 2))
    project.commit(p.p, "A101 revised")
    project.restore(p.p, ids["c3"], files=[A101])
    assert p.read(A101) == blob("a101", 1)


def test_restore_refuses_to_overwrite_uncommitted_file_and_names_it(hist):
    p, ids = hist
    p.write(PLAN, blob("plan", 8))
    with pytest.raises(ProjectError) as e:
        project.restore(p.p, ids["c1"], files=[PLAN])
    assert PLAN in str(e.value)
    assert p.read(PLAN) == blob("plan", 8)
    assert project.stash_list(p.p) == []


def test_restore_whole_project_refuses_and_lists_all_dirty_files(hist):
    p, ids = hist
    p.write(PLAN, blob("plan", 8))
    p.write(MODEL, blob("model", 8))
    with pytest.raises(ProjectError) as e:
        project.restore(p.p, ids["c1"])
    assert PLAN in str(e.value) and MODEL in str(e.value)
    assert p.read(PLAN) == blob("plan", 8)
    assert p.read(MODEL) == blob("model", 8)
    assert p.exists(DETAILS)


def test_restore_whole_project_refuses_to_delete_new_uncommitted_file(hist):
    p, ids = hist
    p.write("Sheets/A102.pdf", blob("a102", 1))
    with pytest.raises(ProjectError) as e:
        project.restore(p.p, ids["c1"])
    assert "Sheets/A102.pdf" in str(e.value)
    assert p.read("Sheets/A102.pdf") == blob("a102", 1)


def test_restore_single_file_allowed_when_other_files_are_dirty(hist):
    p, ids = hist
    p.write(MODEL, blob("model", 8))
    project.restore(p.p, ids["c1"], files=[PLAN])
    assert p.read(PLAN) == blob("plan", 1)
    assert p.read(MODEL) == blob("model", 8)


def test_restore_with_put_aside_stashes_changes_recoverably(hist):
    p, ids = hist
    p.write(PLAN, blob("plan", 8))
    r = project.restore(p.p, ids["c1"], files=[PLAN], put_aside=True)
    assert r["put_aside"] is not None
    assert p.read(PLAN) == blob("plan", 1)
    stashes = project.stash_list(p.p)
    assert len(stashes) == 1 and PLAN in stashes[0]["files"]
    # get rid of the restored version (putting it aside too), then bring the original edit back
    project.restore(p.p, "HEAD", files=[PLAN], put_aside=True)
    assert p.read(PLAN) == blob("plan", 2)
    assert len(project.stash_list(p.p)) == 2
    popped = project.stash_pop(p.p, index=1)
    assert popped["conflicts"] == []
    assert PLAN in popped["restored"]
    assert p.read(PLAN) == blob("plan", 8)


def test_restore_unknown_ref_raises(hist):
    p, _ = hist
    with pytest.raises(ProjectError):
        project.restore(p.p, "tuesday")


def test_restore_unknown_file_raises(hist):
    p, ids = hist
    with pytest.raises(ProjectError):
        project.restore(p.p, ids["c1"], files=["nope.dwg"])
    assert p.read(PLAN) == blob("plan", 2)


# ------------------------------------------------------------------ revert

def test_revert_reverses_commit_and_keeps_later_work(hist):
    p, ids = hist
    r = project.revert(p.p, ids["c2"])
    assert set(r) == {"commit", "conflicts", "reverted"}
    assert r["reverted"] == short(ids["c2"])
    assert r["conflicts"] == []
    c = r["commit"]
    assert set(c) == COMMIT_KEYS
    assert c["message"] == 'Undo "Client comments"'
    assert c["changed"] == [PLAN]
    assert c["deleted"] == [DETAILS]
    assert p.read(PLAN) == blob("plan", 1)
    assert not p.exists(DETAILS)
    assert p.read(MODEL) == blob("model", 2)       # c3's work kept
    assert p.read(SHEETS) == blob("sheets", 2)
    st = project.status(p.p)
    assert st["clean"] is True
    assert st["head"] == c["short"]
    assert [e["id"] for e in project.log(p.p)][:2] == [c["id"], ids["c3"]]


def test_revert_leaves_files_changed_later_as_conflicts(hist):
    p, ids = hist
    p.write(PLAN, blob("plan", 3))
    project.commit(p.p, "Plan v3")
    r = project.revert(p.p, ids["c2"])
    assert r["conflicts"] == [PLAN]
    assert p.read(PLAN) == blob("plan", 3)
    assert not p.exists(DETAILS)
    assert r["commit"] is not None
    assert r["commit"]["deleted"] == [DETAILS]
    assert r["commit"]["changed"] == []


def test_revert_commits_nothing_when_every_file_conflicts(hist):
    p, ids = hist
    p.write(MODEL, blob("model", 3))
    p.write(SHEETS, blob("sheets", 3))
    head = project.commit(p.p, "Facade v3")["short"]
    r = project.revert(p.p, ids["c3"])
    assert r["commit"] is None
    assert r["conflicts"] == [MODEL, SHEETS]
    assert project.status(p.p)["head"] == head
    assert p.read(MODEL) == blob("model", 3)


def test_revert_first_commit_raises(hist):
    p, ids = hist
    with pytest.raises(ProjectError):
        project.revert(p.p, ids["c1"])


def test_revert_unknown_ref_raises(hist):
    p, _ = hist
    with pytest.raises(ProjectError):
        project.revert(p.p, "beef00")


def test_revert_refuses_uncommitted_changes_in_affected_files(hist):
    p, ids = hist
    p.write(PLAN, blob("plan", 8))
    with pytest.raises(ProjectError):
        project.revert(p.p, ids["c2"])
    assert p.read(PLAN) == blob("plan", 8)
    assert project.status(p.p)["head"] == short(ids["c3"])


def test_revert_with_put_aside_stashes_affected_changes(hist):
    p, ids = hist
    p.write(PLAN, blob("plan", 8))
    r = project.revert(p.p, ids["c2"], put_aside=True)
    assert r["commit"] is not None
    assert p.read(PLAN) == blob("plan", 1)
    stashes = project.stash_list(p.p)
    assert len(stashes) == 1 and PLAN in stashes[0]["files"]


def test_revert_allowed_with_uncommitted_changes_in_other_files(hist):
    p, ids = hist
    p.write(SHEETS, blob("sheets", 8))
    r = project.revert(p.p, ids["c2"])
    assert SHEETS not in r["commit"]["changed"]
    assert p.read(SHEETS) == blob("sheets", 8)
    assert project.status(p.p)["changed"] == [SHEETS]


def test_revert_never_touches_ignored_files(hist):
    p, ids = hist
    project.revert(p.p, ids["c2"])
    assert_ignored_untouched(p)


# ------------------------------------------------------------------ branches

def test_branches_shape(hist):
    p, ids = hist
    b = project.branches(p.p)
    assert set(b) == {"current", "branches"}
    assert b["current"] == "main"
    assert len(b["branches"]) == 1
    main = b["branches"][0]
    assert set(main) == {"name", "head", "message", "date"}
    assert main["name"] == "main"
    assert main["head"] == short(ids["c3"])
    assert main["message"] == "Facade study"
    assert_iso_with_offset(main["date"])


def test_create_branch_switches_by_default_and_keeps_disk(hist):
    p, ids = hist
    p.write(PLAN, blob("plan", 8))   # uncommitted work carries over
    before = p.snapshot()
    r = project.create_branch(p.p, "option-b")
    assert r == {"branch": "option-b", "from": short(ids["c3"]), "switched": True}
    assert project.branches(p.p)["current"] == "option-b"
    assert p.snapshot() == before
    st = project.status(p.p)
    assert st["branch"] == "option-b"
    assert st["changed"] == [PLAN]
    assert st["head"] == short(ids["c3"])


def test_create_branch_without_switch(hist):
    p, ids = hist
    r = project.create_branch(p.p, "option-b", switch=False)
    assert r["switched"] is False
    b = project.branches(p.p)
    assert b["current"] == "main"
    assert sorted(x["name"] for x in b["branches"]) == ["main", "option-b"]


def test_create_branch_from_ref(hist):
    p, ids = hist
    r = project.create_branch(p.p, "option-a", from_ref=ids["c1"], switch=False)
    assert r["from"] == short(ids["c1"])
    heads = {x["name"]: x["head"] for x in project.branches(p.p)["branches"]}
    assert heads["option-a"] == short(ids["c1"])


def test_create_branch_existing_name_raises(hist):
    p, _ = hist
    project.create_branch(p.p, "option-b", switch=False)
    with pytest.raises(ProjectError):
        project.create_branch(p.p, "option-b")
    with pytest.raises(ProjectError):
        project.create_branch(p.p, "main")


@pytest.mark.parametrize("bad", ["", "a..b", "bad:name", "../escape"])
def test_create_branch_invalid_name_raises(hist, bad):
    p, _ = hist
    with pytest.raises(ProjectError):
        project.create_branch(p.p, bad)
    assert project.branches(p.p)["current"] == "main"


def test_create_branch_with_no_commits_raises(proj):
    with pytest.raises(ProjectError):
        project.create_branch(proj.p, "option-b")


def test_create_branch_unknown_from_ref_raises(hist):
    p, _ = hist
    with pytest.raises(ProjectError):
        project.create_branch(p.p, "option-b", from_ref="nope")


@pytest.fixture
def two_options(hist):
    """main at c3; option-b = c3 + plan v9, new Option/B.dwg, Sheets/A101.pdf deleted. On main."""
    p, ids = hist
    project.create_branch(p.p, "option-b")
    p.write(PLAN, blob("plan", 9))
    p.write("Option/B.dwg", blob("option-b", 1))
    p.rm(A101)
    ids["b1"] = project.commit(p.p, "Option B")["id"]
    project.switch(p.p, "main")
    return p, ids


def test_switch_writes_and_deletes_the_right_files(two_options):
    p, ids = two_options
    # we are on main after the fixture
    assert p.read(PLAN) == blob("plan", 2)
    assert not p.exists("Option/B.dwg")
    assert p.read(A101) == blob("a101", 1)
    r = project.switch(p.p, "option-b")
    assert set(r) == {"branch", "head", "written", "deleted", "put_aside"}
    assert r["branch"] == "option-b"
    assert r["head"] == short(ids["b1"])
    assert r["put_aside"] is None
    assert r["deleted"] == [A101]
    assert {PLAN, "Option/B.dwg"} <= set(r["written"])
    assert r["written"] == sorted(r["written"])
    assert MODEL not in r["deleted"]
    assert p.read(PLAN) == blob("plan", 9)
    assert p.read("Option/B.dwg") == blob("option-b", 1)
    assert not p.exists(A101)
    assert p.read(MODEL) == blob("model", 2)


def test_switch_back_restores_exact_bytes(two_options):
    p, ids = two_options
    main_files = p.snapshot()
    project.switch(p.p, "option-b")
    r = project.switch(p.p, "main")
    assert r["head"] == short(ids["c3"])
    assert "Option/B.dwg" in r["deleted"]
    assert p.snapshot() == main_files
    assert project.status(p.p)["clean"] is True


def test_switch_updates_current_branch(two_options):
    p, ids = two_options
    project.switch(p.p, "option-b")
    assert project.branches(p.p)["current"] == "option-b"
    st = project.status(p.p)
    assert st["branch"] == "option-b" and st["head"] == short(ids["b1"]) and st["clean"] is True


def test_switch_never_touches_ignored_files(two_options):
    p, _ = two_options
    project.switch(p.p, "option-b")
    assert_ignored_untouched(p)
    project.switch(p.p, "main")
    assert_ignored_untouched(p)


def test_switch_refuses_with_uncommitted_changes(two_options):
    p, ids = two_options
    p.write(PLAN, blob("plan", 8))
    with pytest.raises(ProjectError):
        project.switch(p.p, "option-b")
    assert p.read(PLAN) == blob("plan", 8)
    assert project.branches(p.p)["current"] == "main"
    assert project.stash_list(p.p) == []


def test_switch_with_put_aside_stashes_and_changes_come_back(two_options):
    p, ids = two_options
    p.write(PLAN, blob("plan", 8))
    p.write("Sheets/A102.pdf", blob("a102", 1))
    r = project.switch(p.p, "option-b", put_aside=True)
    assert r["put_aside"] is not None
    assert p.read(PLAN) == blob("plan", 9)
    assert len(project.stash_list(p.p)) == 1
    project.switch(p.p, "main")
    popped = project.stash_pop(p.p)
    assert popped["conflicts"] == []
    assert p.read(PLAN) == blob("plan", 8)
    assert p.read("Sheets/A102.pdf") == blob("a102", 1)
    assert project.stash_list(p.p) == []


def test_switch_unknown_branch_raises(hist):
    p, _ = hist
    with pytest.raises(ProjectError):
        project.switch(p.p, "option-z")


def test_delete_branch(two_options):
    p, ids = two_options
    r = project.delete_branch(p.p, "option-b")
    assert r == {"deleted": "option-b", "head": short(ids["b1"])}
    assert [b["name"] for b in project.branches(p.p)["branches"]] == ["main"]


def test_delete_current_branch_raises(two_options):
    p, _ = two_options
    project.switch(p.p, "option-b")
    with pytest.raises(ProjectError):
        project.delete_branch(p.p, "option-b")


def test_delete_main_raises(two_options):
    p, _ = two_options
    project.switch(p.p, "option-b")
    with pytest.raises(ProjectError):
        project.delete_branch(p.p, "main")
    assert "main" in [b["name"] for b in project.branches(p.p)["branches"]]


def test_delete_unknown_branch_raises(hist):
    p, _ = hist
    with pytest.raises(ProjectError):
        project.delete_branch(p.p, "option-z")


# ------------------------------------------------------------------ tags

def test_tag_current_version(hist):
    p, ids = hist
    r = project.tag(p.p, "client approved 3 Dec", message="Signed by client")
    assert set(r) == {"tag", "id", "short", "message"}
    assert r["tag"] == "client approved 3 Dec"
    assert r["id"] == ids["c3"]
    assert_short(r["short"], r["id"])
    assert r["message"] == "Signed by client"


def test_tag_a_past_version(hist):
    p, ids = hist
    r = project.tag(p.p, "permit set", ref=ids["c1"][:6])
    assert r["id"] == ids["c1"]


def test_tags_list_newest_first_with_documented_keys(hist):
    p, ids = hist
    project.tag(p.p, "concept approved", ref=ids["c1"], message="ok")
    time.sleep(1.1)   # the contract orders by date; keep the two dates apart
    project.tag(p.p, "facade approved", ref=ids["c3"])
    t = project.tags(p.p)
    assert [x["name"] for x in t] == ["facade approved", "concept approved"]
    for x in t:
        assert set(x) == {"name", "id", "short", "message", "date"}
        assert_short(x["short"], x["id"])
        assert_iso_with_offset(x["date"])
    assert t[1]["id"] == ids["c1"] and t[1]["message"] == "ok"


def test_tag_duplicate_raises(hist):
    p, ids = hist
    project.tag(p.p, "approved")
    with pytest.raises(ProjectError):
        project.tag(p.p, "approved", ref=ids["c1"])
    assert project.tags(p.p)[0]["id"] == ids["c3"]


def test_tag_unknown_ref_raises(hist):
    p, _ = hist
    with pytest.raises(ProjectError):
        project.tag(p.p, "approved", ref="nope")
    assert project.tags(p.p) == []


def test_tag_usable_as_ref(hist):
    p, ids = hist
    project.tag(p.p, "permit set", ref=ids["c1"])
    assert [e["id"] for e in project.log(p.p, ref="permit set")] == [ids["c1"]]
    r = project.restore(p.p, "permit set", files=[PLAN])
    assert r["from"] == short(ids["c1"])
    assert p.read(PLAN) == blob("plan", 1)


def test_tags_empty_list(hist):
    p, _ = hist
    assert project.tags(p.p) == []


# ------------------------------------------------------------------ stash

def test_stash_save_puts_everything_aside(hist):
    p, ids = hist
    p.write(PLAN, blob("plan", 8))
    p.write("Sheets/A102.pdf", blob("a102", 1))
    p.rm(A101)
    r = project.stash_save(p.p, "half-done stair")
    assert set(r) == {"index", "message", "files"}
    assert r["index"] == 0
    assert r["message"] == "half-done stair"
    assert r["files"] == [A101, "Sheets/A102.pdf", PLAN]
    assert p.read(PLAN) == blob("plan", 2)
    assert p.read(A101) == blob("a101", 1)
    assert not p.exists("Sheets/A102.pdf")
    st = project.status(p.p)
    assert st["clean"] is True and st["head"] == short(ids["c3"])
    assert_ignored_untouched(p)


def test_stash_list_shape_and_newest_first(hist):
    p, _ = hist
    p.write(PLAN, blob("plan", 8))
    project.stash_save(p.p, "first")
    p.write(MODEL, blob("model", 8))
    project.stash_save(p.p, "second")
    s = project.stash_list(p.p)
    assert [x["index"] for x in s] == [0, 1]
    assert [x["message"] for x in s] == ["second", "first"]
    for x in s:
        assert set(x) == {"index", "message", "date", "branch", "files"}
        assert x["branch"] == "main"
        assert_iso_with_offset(x["date"])
    assert s[0]["files"] == [MODEL] and s[1]["files"] == [PLAN]


def test_stash_pop_brings_back_exact_bytes_and_drops_it(hist):
    p, _ = hist
    p.write(PLAN, blob("plan", 8))
    p.write("Sheets/A102.pdf", blob("a102", 1))
    p.rm(A101)
    dirty = p.snapshot()
    project.stash_save(p.p)
    r = project.stash_pop(p.p)
    assert set(r) == {"restored", "conflicts"}
    assert r["conflicts"] == []
    assert r["restored"] == [A101, "Sheets/A102.pdf", PLAN]
    assert p.snapshot() == dirty
    assert project.stash_list(p.p) == []
    st = project.status(p.p)
    assert st["changed"] == [PLAN] and st["added"] == ["Sheets/A102.pdf"] and st["deleted"] == [A101]


def test_stash_pop_by_index(hist):
    p, _ = hist
    p.write(PLAN, blob("plan", 8))
    project.stash_save(p.p, "plan edit")
    p.write(MODEL, blob("model", 8))
    project.stash_save(p.p, "model edit")
    project.stash_pop(p.p, index=1)
    assert p.read(PLAN) == blob("plan", 8)
    assert p.read(MODEL) == blob("model", 2)
    assert [s["message"] for s in project.stash_list(p.p)] == ["model edit"]


def test_stash_save_nothing_to_put_aside_raises(hist):
    p, _ = hist
    with pytest.raises(ProjectError):
        project.stash_save(p.p)


def test_stash_save_ignored_changes_only_is_nothing(hist):
    p, _ = hist
    p.write(".DS_Store", b"new junk")
    with pytest.raises(ProjectError):
        project.stash_save(p.p)


def test_stash_pop_no_such_stash_raises(hist):
    p, _ = hist
    with pytest.raises(ProjectError):
        project.stash_pop(p.p)
    p.write(PLAN, blob("plan", 8))
    project.stash_save(p.p)
    with pytest.raises(ProjectError):
        project.stash_pop(p.p, index=3)


def test_stash_pop_conflict_keeps_stash_and_applies_nothing(hist):
    p, _ = hist
    p.write(PLAN, blob("plan", 8))
    p.write(MODEL, blob("model", 8))
    project.stash_save(p.p, "both")
    p.write(PLAN, blob("plan", 6))   # changed on disk since put aside
    r = project.stash_pop(p.p)
    assert r["conflicts"] == [PLAN]
    assert r["restored"] == []
    assert p.read(PLAN) == blob("plan", 6)
    assert p.read(MODEL) == blob("model", 2)      # nothing else applied
    s = project.stash_list(p.p)
    assert len(s) == 1 and s[0]["message"] == "both"


def test_stash_never_touches_ignored_files(hist):
    p, _ = hist
    p.write(PLAN, blob("plan", 8))
    project.stash_save(p.p)
    assert_ignored_untouched(p)
    project.stash_pop(p.p)
    assert_ignored_untouched(p)


# ------------------------------------------------------------------ operations + undo

def test_operations_empty_after_init(proj):
    assert project.operations(proj.p) == []


def test_undo_with_nothing_to_undo_raises(proj):
    with pytest.raises(ProjectError):
        project.undo_last_operation(proj.p)


def test_operations_shape_and_newest_first(hist):
    p, _ = hist
    ops = project.operations(p.p)
    assert [o["op"] for o in ops] == ["commit", "commit", "commit"]
    ns = [o["n"] for o in ops]
    assert ns == sorted(ns, reverse=True) and len(set(ns)) == 3
    for o in ops:
        assert set(o) == {"n", "op", "summary", "date", "undone"}
        assert isinstance(o["summary"], str) and o["summary"]
        assert_iso_with_offset(o["date"])
        assert o["undone"] is False
    assert len(project.operations(p.p, limit=2)) == 2


def test_read_only_calls_are_not_operations(hist):
    p, ids = hist
    project.status(p.p)
    project.log(p.p)
    project.diff(p.p, ids["c1"])
    project.branches(p.p)
    project.tags(p.p)
    project.stash_list(p.p)
    project.find_project(p.p)
    assert len(project.operations(p.p)) == 3


def test_every_operation_type_is_logged(hist):
    p, ids = hist

    def last_op():
        return project.operations(p.p)[0]["op"]

    project.restore(p.p, ids["c1"], files=[PLAN])
    assert last_op() == "restore"
    project.stash_save(p.p)
    assert last_op() == "stash_save"
    project.stash_pop(p.p)
    assert last_op() == "stash_pop"
    project.commit(p.p, "Concept plan again")
    assert last_op() == "commit"
    project.revert(p.p, ids["c3"])
    assert last_op() == "revert"
    project.create_branch(p.p, "option-b")
    assert last_op() == "create_branch"
    project.switch(p.p, "main")
    assert last_op() == "switch"
    project.delete_branch(p.p, "option-b")
    assert last_op() == "delete_branch"
    project.tag(p.p, "approved")
    assert last_op() == "tag"
    project.undo_last_operation(p.p)
    ops = project.operations(p.p)
    assert ops[0]["op"] == "undo"
    tag_entry = next(o for o in ops if o["op"] == "tag")
    assert tag_entry["undone"] is True


# Each case: (setup, operation). setup leaves the project in the "before" state; undo must bring
# back exactly that state - files on disk byte for byte (ignored ones too) and every ref.

def _setup_nothing(p, ids):
    pass


def _setup_dirty(p, ids):
    p.write(PLAN, blob("plan", 8))
    p.write("Sheets/A102.pdf", blob("a102", 1))
    p.rm(A101)


def _setup_two_options(p, ids):
    project.create_branch(p.p, "option-b")
    p.write(PLAN, blob("plan", 9))
    p.write("Option/B.dwg", blob("option-b", 1))
    p.rm(A101)
    project.commit(p.p, "Option B")
    project.switch(p.p, "main")


def _setup_branch_no_switch(p, ids):
    project.create_branch(p.p, "option-b", from_ref=ids["c2"], switch=False)


def _setup_stashed(p, ids):
    _setup_dirty(p, ids)
    project.stash_save(p.p, "aside")


UNDO_CASES = {
    "commit": (_setup_dirty, lambda p, ids: project.commit(p.p, "Sheets reshuffle")),
    "restore": (_setup_nothing, lambda p, ids: project.restore(p.p, ids["c1"])),
    "revert": (_setup_nothing, lambda p, ids: project.revert(p.p, ids["c2"])),
    "create_branch": (_setup_dirty, lambda p, ids: project.create_branch(p.p, "option-c")),
    "switch": (_setup_two_options, lambda p, ids: project.switch(p.p, "option-b")),
    "delete_branch": (_setup_branch_no_switch, lambda p, ids: project.delete_branch(p.p, "option-b")),
    "tag": (_setup_nothing, lambda p, ids: project.tag(p.p, "approved", message="client ok")),
    "stash_save": (_setup_dirty, lambda p, ids: project.stash_save(p.p, "aside")),
    "stash_pop": (_setup_stashed, lambda p, ids: project.stash_pop(p.p)),
}


@pytest.mark.parametrize("op", list(UNDO_CASES))
def test_undo_puts_refs_and_files_back_exactly(hist, op):
    p, ids = hist
    setup, action = UNDO_CASES[op]
    setup(p, ids)
    before = p.state()
    action(p, ids)
    assert p.state() != before, "operation changed nothing - test setup is wrong"
    r = project.undo_last_operation(p.p)
    assert set(r) == {"undone", "files_changed"}
    assert set(r["undone"]) == {"n", "op", "summary"}
    assert r["undone"]["op"] == op
    assert isinstance(r["files_changed"], list)
    assert r["files_changed"] == sorted(r["files_changed"])
    assert p.state() == before
    assert_ignored_untouched(p)


def test_undo_commit_leaves_changes_uncommitted(hist):
    p, ids = hist
    p.write(PLAN, blob("plan", 8))
    p.rm(A101)
    project.commit(p.p, "Oops")
    project.undo_last_operation(p.p)
    st = project.status(p.p)
    assert st["head"] == short(ids["c3"])
    assert st["changed"] == [PLAN] and st["deleted"] == [A101]
    assert p.read(PLAN) == blob("plan", 8)
    assert [e["id"] for e in project.log(p.p)] == [ids["c3"], ids["c2"], ids["c1"]]


def test_undo_first_commit_back_to_no_commits(proj):
    project.commit(proj.p, "Concept")
    project.undo_last_operation(proj.p)
    st = project.status(proj.p)
    assert st["head"] is None
    assert st["added"] == FIRST_FILES


def test_undo_restore_brings_back_deleted_files(hist):
    p, ids = hist
    project.restore(p.p, ids["c1"])
    assert not p.exists(DETAILS)
    u = project.undo_last_operation(p.p)
    assert p.read(DETAILS) == blob("details", 1)
    assert p.read(PLAN) == blob("plan", 2)
    assert DETAILS in u["files_changed"] and PLAN in u["files_changed"]
    assert project.status(p.p)["clean"] is True


def test_undo_restore_with_put_aside_brings_back_uncommitted_work(hist):
    p, ids = hist
    p.write(PLAN, blob("plan", 8))
    project.restore(p.p, ids["c1"], files=[PLAN], put_aside=True)
    project.undo_last_operation(p.p)
    assert p.read(PLAN) == blob("plan", 8)
    assert project.stash_list(p.p) == []


def test_undo_marks_operation_undone_and_logs_undo(hist):
    p, _ = hist
    project.tag(p.p, "approved")
    r = project.undo_last_operation(p.p)
    ops = project.operations(p.p)
    assert ops[0]["op"] == "undo"
    undone = next(o for o in ops if o["n"] == r["undone"]["n"])
    assert undone["op"] == "tag" and undone["undone"] is True


def test_undo_refuses_when_files_changed_since_and_names_them(hist):
    p, ids = hist
    project.restore(p.p, ids["c1"])
    p.write(PLAN, blob("plan", 6))   # new work after the restore
    with pytest.raises(ProjectError) as e:
        project.undo_last_operation(p.p)
    assert PLAN in str(e.value)
    assert p.read(PLAN) == blob("plan", 6)
    assert not p.exists(DETAILS)
    assert project.operations(p.p)[0]["op"] == "restore"
    assert project.operations(p.p)[0]["undone"] is False


def test_undo_switch_refuses_when_files_changed_since(two_options):
    p, _ = two_options
    project.switch(p.p, "option-b")
    p.write("Option/B.dwg", blob("option-b", 5))
    with pytest.raises(ProjectError) as e:
        project.undo_last_operation(p.p)
    assert "Option/B.dwg" in str(e.value)
    assert p.read("Option/B.dwg") == blob("option-b", 5)
    assert project.branches(p.p)["current"] == "option-b"
