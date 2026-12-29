"""The helper process: python -m arch_apps_mcp.glow --home <ArchApps folder>."""
from __future__ import annotations

import contextlib
import sys
from pathlib import Path

from . import apps
from .files import FOLDER, log
from .helper_process import ALIVE_FILE


def _draw(home: Path) -> None:
    """Draw frames until there is nothing left to do. Each screen's libraries exist on that computer only."""
    plat = apps.platform()
    if plat == "mac":
        from .screen_mac import run
    elif plat == "win":
        from .screen_windows import run
    else:
        return
    run(home)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    home = Path(argv[argv.index("--home") + 1]) if "--home" in argv else Path.home() / "ArchApps"
    for sub in (FOLDER, "autocad", "logs"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    try:
        _draw(home)
    except Exception as e:  # nobody sees this process: its log is the only place to say so
        log(home, f"glow stopped: {e!r}")
        return 1
    finally:
        with contextlib.suppress(OSError):
            (home / FOLDER / ALIVE_FILE).unlink()
    return 0


if __name__ == "__main__":
    sys.exit(main())
