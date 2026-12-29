"""Golden-file helper for snapshot tests.

compare_or_update(name, data): writes tests/snapshots/<name> when UPDATE_SNAPSHOT=1,
otherwise fails with a short diff when the data differs from the committed file.
Files are canonical JSON: indent=2, sort_keys, ensure_ascii=False, UTF-8, LF, trailing newline.
"""
import difflib
import json
import os
from pathlib import Path

SNAP_DIR = Path(__file__).parent / "snapshots"


def canonical(data) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def compare_or_update(name: str, data, message: str) -> dict:
    """Returns the golden data (the new data when updating)."""
    path = SNAP_DIR / name
    text = canonical(data)
    if os.environ.get("UPDATE_SNAPSHOT") == "1":
        SNAP_DIR.mkdir(exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        return data
    golden = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    if golden != text:
        diff = list(difflib.unified_diff(golden.splitlines(), text.splitlines(),
                                         "golden", "current", lineterm="", n=2))
        shown = "\n".join(diff[:80])
        more = f"\n... ({len(diff) - 80} more diff lines)" if len(diff) > 80 else ""
        raise AssertionError(f"{message}\n{shown}{more}")
    return json.loads(golden)
