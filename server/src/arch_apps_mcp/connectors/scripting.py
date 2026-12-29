"""Putting values into the Python scripts that run inside an app."""
from __future__ import annotations

import json


def python_value(value: object) -> str:
    """Python source that gives `value` inside the app. The script needs `import json`. Never paste
    paths or names into a script any other way: a quote in them would become code."""
    return f"json.loads({json.dumps(json.dumps(value))})"
