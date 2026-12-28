"""AutoLISP that runs inside AutoCAD. What Mac setup installs is in addons/autocad."""
from __future__ import annotations

from pathlib import Path

from .lisp import quote

ZOOM_EXTENTS = '(command "_.ZOOM" "_E")'
ZOOM_BACK = '(command "_.ZOOM" "_P")'

# ------------------------------------------------------------------ Mac
# The aa- functions are in archapps_live.lsp.

# (name folder units layout layer-count entity-count unsaved layouts)
INFO = """(list (getvar "DWGNAME") (getvar "DWGPREFIX") (getvar "INSUNITS") (getvar "CTAB")
 (aa-layer-count) (aa-entity-count) (getvar "DBMOD")
 (if (vl-catch-all-error-p (setq lo (vl-catch-all-apply 'layoutlist nil))) nil lo))"""

# ((name colour on frozen locked linetype) ...)
LAYERS = """(setq out nil l (tblnext "LAYER" T))
(while l
 (setq c (cdr (assoc 62 l)) fl (cdr (assoc 70 l)))
 (setq out (cons (list (cdr (assoc 2 l)) (abs c) (if (minusp c) 0 1) (logand fl 1) \
(if (= 4 (logand fl 4)) 1 0) (cdr (assoc 6 l))) out))
 (setq l (tblnext "LAYER")))
(reverse out)"""

_ENTITIES = """(setq ss (ssget "_X" FILTER) n (if ss (sslength ss) 0) lim (min n LIMIT) i 0 bt nil bl nil)
(while (< i lim)
 (setq e (entget (ssname ss i)) bt (aa-inc (cdr (assoc 0 e)) bt) bl (aa-inc (cdr (assoc 8 e)) bl) i (1+ i)))
(list n lim bt bl)"""

# (folder name unsaved has-a-file)
STATE = '(list (getvar "DWGPREFIX") (getvar "DWGNAME") (getvar "DBMOD") (getvar "DWGTITLED"))'


def count_entities(layer: str, limit: int) -> str:
    """(total scanned ((type . count) ...) ((layer . count) ...)) of model space, or of one layer in it."""
    name = layer.replace('"', '\\"')
    wanted = f'(list (cons 410 "Model") (cons 8 "{name}"))' if layer else "'((410 . \"Model\"))"
    return _ENTITIES.replace("FILTER", wanted).replace("LIMIT", str(int(limit)))


def save_drawing(path: str) -> str:
    """Save, if this is still the drawing in front. 0: saved; -1: another drawing; else it wasn't saved."""
    return (f'(if (= (strcat (getvar "DWGPREFIX") (getvar "DWGNAME")) {quote(path)}) '
            '(progn (command "_.QSAVE") (getvar "DBMOD")) -1)')


# ------------------------------------------------------------------ Windows
def write_picture(png: Path, zoom_extents: bool) -> str:
    """PNGOUT without its file dialog."""
    path = str(png).replace("\\", "/")
    zoom, back = (ZOOM_EXTENTS, ZOOM_BACK) if zoom_extents else ("", "")
    return (
        '(setq *aa-fd* (getvar "FILEDIA")) (setvar "FILEDIA" 0) '
        f'{zoom} (command "_.PNGOUT" "{path}" "") {back} '
        '(setvar "FILEDIA" *aa-fd*) T'
    )
