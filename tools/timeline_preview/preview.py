"""Shared helpers for the timeline preview: serve the repo over HTTP and open the preview host.

Needs python playwright and a Chrome/Chromium (CHROME env var, default /usr/bin/google-chrome).
"""
from __future__ import annotations

import contextlib
import functools
import http.server
import os
import threading
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CHROME = os.environ.get("CHROME", "/usr/bin/google-chrome")


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):  # noqa: D401 - silence the access log
        pass


@contextlib.contextmanager
def serve():
    """Serve the repository root on a free localhost port. Yields the base URL."""
    handler = functools.partial(_Quiet, directory=str(REPO))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()


def host_url(base: str, **params) -> str:
    q = "&".join(f"{k}={v}" for k, v in params.items())
    return f"{base}/tools/timeline_preview/host.html" + (f"?{q}" if q else "")


def launch(p):
    return p.chromium.launch(executable_path=CHROME if Path(CHROME).exists() else None,
                             args=["--no-sandbox", "--font-render-hinting=none"])


def view(page):
    """The screen's frame inside the host page."""
    return page.frame_locator("#view")


def wait_cards(page, n_min: int = 1, timeout: int = 10000):
    view(page).locator(".card").nth(n_min - 1).wait_for(timeout=timeout)


def wait_quiet(page, ms: int = 900):
    """Let lazy pictures arrive (the host answers in 120-370 ms each)."""
    page.wait_for_timeout(ms)
