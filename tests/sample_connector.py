"""A made-up app, "Sketcher": the smallest complete connector. It proves that adding an app takes one
class, and shows what one looks like. It keeps its documents in a dictionary instead of a program."""
from arch_apps_mcp.connectors.base import AppConnector, Document, Reloaded, Saved, ToReload
from arch_apps_mcp.core.programs import Program

PNG = b"\x89PNG\r\n\x1a\n"


class SampleConnector(AppConnector):
    name = "sketcher"
    label = "Sketcher"
    guide = "setup"
    program = Program(windows=(r"{pf}\Sketcher *\Sketcher.exe",), mac=("/Applications/Sketcher *.app",),
                      windows_exe="Sketcher.exe", mac_window_names=("sketcher",))
    destructive = (r"\bwipe\(",)

    def __init__(self):
        self.open: dict[str, bool] = {}  # path -> has unsaved changes
        self.front: str | None = None

    def status(self):
        return {"connected": True}

    def reachable(self):
        return True

    def documents(self):
        return [Document(p, unsaved, p == self.front) for p, unsaved in self.open.items()]

    def active_document(self, seconds=10):
        return self.front

    def save(self, paths):
        for p in paths:
            self.open[p] = False
        return [Saved(p, True) for p in paths]

    def reload(self, items: list[ToReload]):
        return [self._reload(item) for item in items if item.path in self.open]

    def _reload(self, item: ToReload) -> Reloaded:
        if self.open[item.path]:
            return Reloaded(item.path, "failed", "unsaved")
        if item.exists:
            return Reloaded(item.path, "reloaded")
        del self.open[item.path]
        return Reloaded(item.path, "closed")

    def open_file(self, path):
        self.open[path], self.front = False, path
        return {"opened": path}

    def picture(self, size):
        return PNG
