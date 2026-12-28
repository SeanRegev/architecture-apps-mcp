"""AutoLISP as text: writing values into it, and reading what AutoCAD answers."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ...core.errors import BridgeError

ERROR = "ERROR: "  # how an answer starts when the AutoLISP failed

# (, ), a text, <Entity name: ...>, #<...>, anything else
_TOKEN = re.compile(r'\s*(?:(\()|(\))|("(?:[^"\\]|\\.)*")|(<[^>]*>)|(#<[^>]*>)|([^\s()"]+))', re.S)
_STRING = r'"(?:[^"\\]|\\\n*[^\n])*(?:"|\\?\n*$)'  # also one that never ends
_CODE_PIECE = re.compile(_STRING + r'|;[^\n]*|[^";]+', re.S)  # a string, a comment, or other code


# ------------------------------------------------------------------ writing
def quote(text: str) -> str:
    """A text as it goes into AutoLISP. Never paste a name or path in any other way: a quote in it
    would become code."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def command_call(line: str) -> str:
    """A command line as a .scr script would type it (space = Enter) as an AutoLISP call."""
    parts = line.rstrip("\n").split(" ")
    while len(parts) > 1 and parts[-1] == "" and parts[-2] == "":
        parts.pop()
    return f"(command {' '.join(quote(part) for part in parts)})"


def strip_comments(code: str) -> str:
    """Remove ; comments (outside strings): on a Mac the job is read as one line."""
    pieces = (m.group() for m in _CODE_PIECE.finditer("\n".join(code.splitlines())))
    return "".join(piece for piece in pieces if not piece.startswith(";"))


def write_result_to(code: str, out: Path) -> str:
    """Windows: a file for (load ...) that runs `code` and writes its value, or its error, to `out`."""
    out_path = str(out).replace("\\", "/")
    return (
        "(vl-load-com)\n"
        "(setq *aa-res* (vl-catch-all-apply (function (lambda ()\n"
        f"{code}\n"
        "))))\n"
        f'(setq *aa-f* (open "{out_path}" "w"))\n'
        "(if (vl-catch-all-error-p *aa-res*)\n"
        '  (progn (princ "ERROR: " *aa-f*) (princ (vl-catch-all-error-message *aa-res*) *aa-f*))\n'
        "  (prin1 *aa-res* *aa-f*))\n"
        "(close *aa-f*)\n(princ)\n"
    )


# ------------------------------------------------------------------ reading
def raise_error(answer: str) -> None:
    """BridgeError when the answer says that the AutoLISP failed."""
    if answer.startswith(ERROR):
        raise BridgeError(f"AutoCAD reported an error: {answer[len(ERROR):]}")


def parse(text: str) -> Any:
    """Turn what AutoLISP's prin1 writes into Python values. Dotted pairs become 2-item lists."""
    tokens = _tokens(text.strip())
    return _read(tokens, 0)[0] if tokens else None


def pairs_to_dict(pairs: list | None) -> dict:
    return {p[0]: p[1] for p in (pairs or []) if isinstance(p, list) and len(p) == 2}


def changes(before: dict, after: dict) -> dict:
    """Which counts changed, as "old -> new"."""
    return {k: f"{before[k]} -> {after[k]}" for k in before if k in after and before[k] != after[k]}


def _tokens(text: str) -> list[re.Match]:
    tokens, pos = [], 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m or m.end() == pos:
            break
        tokens.append(m)
        pos = m.end()
    return tokens


def _read(tokens: list[re.Match], i: int) -> tuple[Any, int]:
    """(the value that starts at token i, the token after it)."""
    opening, _, string, entity, other, atom = tokens[i].groups()
    if opening:
        return _read_list(tokens, i + 1)
    if string:
        return _unescape(string[1:-1]), i + 1
    return (entity or other or _atom(atom)), i + 1


def _read_list(tokens: list[re.Match], i: int) -> tuple[list, int]:
    items = []
    while i < len(tokens) and not tokens[i].group(2):
        if tokens[i].group(6) == ".":  # a dotted pair: its second half is just the next value
            i += 1
            continue
        value, i = _read(tokens, i)
        items.append(value)
    return items, i + 1


def _atom(text: str) -> Any:
    if text in ("nil", "T"):
        return True if text == "T" else None
    for number in (int, float):
        try:
            return number(text)
        except ValueError:
            continue
    return text


def _unescape(s: str) -> str:
    s = re.sub(r"\\U\+([0-9A-Fa-f]{4})", lambda m: chr(int(m.group(1), 16)), s)
    return (s.replace('\\"', '"').replace("\\n", "\n").replace("\\t", "\t")
             .replace("\\e", "\x1b").replace("\\\\", "\\"))
