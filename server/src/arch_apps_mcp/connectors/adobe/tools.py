"""The adobe_* tools. One set for Illustrator, InDesign and Photoshop: `app` says which."""
from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Literal

from ...core import activity
from ..base import Toolbox
from ..images import Image, png

if TYPE_CHECKING:
    from .base import AdobeConnector

AdobeApp = Literal["illustrator", "indesign", "photoshop"]


def register(connectors: Iterable[AdobeConnector], toolbox: Toolbox) -> None:
    """Offer the tools once, for all the given connectors."""
    apps = {connector.name: connector for connector in connectors}

    @toolbox.tool(read_only=True)
    def adobe_info(app: AdobeApp) -> dict:
        """Active document in Illustrator, InDesign or Photoshop: name, path, size, layers, artboards/pages."""
        return apps[app].info()

    @toolbox.tool
    def adobe_run_script(
        app: AdobeApp, code: str, allow_delete: bool = False, timeout_seconds: int = 120
    ) -> dict:
        """Run ExtendScript (ES3 JavaScript) in Illustrator, InDesign or Photoshop.
        The code is the body of a function: use `return value;` to send a result back
        (plain objects, arrays, strings and numbers). No alert()/confirm() dialogs: they block the app."""
        connector = apps[app]
        connector.check_script(code, allow_delete)
        activity.log(app, "run_script", code)
        return toolbox.change(connector, lambda: {"result": connector.run_script(code, timeout_seconds)})

    @toolbox.tool(read_only=True)
    def adobe_capture(app: AdobeApp, page_or_artboard: str = "", max_size: int = 1600) -> Image:
        """Take a picture of the open document so you can look at it: the whole image in Photoshop,
        an artboard in Illustrator (name or number; default the active one), a page in InDesign
        (page name; default the page on screen). Nothing in the document changes."""
        return png(apps[app].capture(page_or_artboard, max_size))

    @toolbox.tool
    def adobe_open(app: AdobeApp, path: str) -> dict:
        """Open a file (SVG, PDF, AI, PSD, PNG, INDD, IDML ...) in Illustrator, InDesign or Photoshop."""
        activity.log(app, "open", path)
        return apps[app].open_file(path)
