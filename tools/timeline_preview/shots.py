"""Take the preview screenshots into ./screenshots (light/dark, wide/narrow, detail, Hebrew, empty,
drawing compare: "compare" = Compare with now on the newest version, scrolled to the drawings;
"drawings" = What changed in the drawings on the newest version; "combined" = the newest version, a
combined one (two parents), selected; "combine-hint" = Combine into the current option clicked in the
options list; "compare-dwg" / "compare-rewritten" = the same, scrolled to the DWG read through its hidden copy /
to the drawing marked "rewritten"; "combine-version" = the same for one version of another option; "nopics-*" = no version has a
picture, so the "No pictures yet" note shows above the first day; Phase 6a, data=merge: "graph-*" = one
column per option with branch and merge lines, "pair-*" = Compare two versions with two cards
picked, "merge-*" = a merge request page (decided, confirm step, merged), "auto-save" = the screen
opened with a project_save result).

    python tools/timeline_preview/shots.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from playwright.sync_api import sync_playwright  # noqa: E402

import preview  # noqa: E402

OUT = Path(__file__).resolve().parent / "screenshots"


def PICK(en, he):  # click the card with this message (English or Hebrew sample)
    return f'pick:{en}|{he}'


DECIDE = ['[data-action="decide"][data-choice="theirs"]', '[data-action="decide"][data-choice="both"]', '[data-action="acknowledge"]']

SHOTS = [
    # name, viewport width, host params, action
    ("wide-light", 1000, dict(theme="light", w=980), None),
    ("wide-dark", 1000, dict(theme="dark", w=980), None),
    ("narrow-light", 380, dict(theme="light", w=380), None),
    ("narrow-dark", 380, dict(theme="dark", w=380), None),
    ("detail-wide-light", 1000, dict(theme="light", w=980), "detail"),
    ("detail-wide-dark", 1000, dict(theme="dark", w=980), "detail"),
    ("detail-narrow-light", 380, dict(theme="light", w=380), "detail"),
    ("hebrew-wide-light", 1000, dict(theme="light", w=980, data="he"), "detail"),
    ("hebrew-narrow-dark", 380, dict(theme="dark", w=380, data="he"), None),
    ("fullscreen-light", 1280, dict(theme="light", mode="fullscreen"), "detail"),
    ("empty-light", 760, dict(theme="light", w=740, data="empty"), None),
    ("compare-wide-light", 1000, dict(theme="light", w=980), "compare"),
    ("compare-wide-dark", 1000, dict(theme="dark", w=980), "compare"),
    ("compare-narrow-light", 380, dict(theme="light", w=380), "compare"),
    ("compare-hebrew-light", 1000, dict(theme="light", w=980, data="he"), "compare"),
    ("compare-hebrew-narrow-dark", 380, dict(theme="dark", w=380, data="he"), "compare"),
    ("drawings-wide-light", 1000, dict(theme="light", w=980), "drawings"),
    ("drawings-hebrew-dark", 1000, dict(theme="dark", w=980, data="he"), "drawings"),
    ("combined-wide-light", 1000, dict(theme="light", w=980), "combined"),
    ("combined-wide-dark", 1000, dict(theme="dark", w=980), "combined"),
    ("combined-hebrew-light", 1000, dict(theme="light", w=980, data="he"), "combined"),
    ("combined-narrow-dark", 380, dict(theme="dark", w=380), "combined"),
    ("combine-option-light", 1000, dict(theme="light", w=980), "combine-hint"),
    ("combine-version-hebrew-dark", 1000, dict(theme="dark", w=980, data="he"), "combine-version"),
    # fix round: the "No pictures yet" note has its own space at chat size (600 px), on a phone and full screen
    ("nopics-inline-light", 620, dict(theme="light", w=600, pics=0), None),
    ("nopics-inline-hebrew-light", 620, dict(theme="light", w=600, pics=0, data="he"), None),
    ("nopics-narrow-hebrew-dark", 380, dict(theme="dark", w=380, pics=0, data="he"), None),
    ("nopics-fullscreen-hebrew-light", 1280, dict(theme="light", mode="fullscreen", pics=0, data="he"), None),
    # the compare legend with orange (changed in place), a "rewritten" drawing and a DWG read via its copy
    ("compare-inline-light", 620, dict(theme="light", w=600), "compare"),
    ("compare-dwg-inline-light", 620, dict(theme="light", w=600), "compare-dwg"),
    ("compare-rewritten-inline-light", 620, dict(theme="light", w=600), "compare-rewritten"),
    ("compare-rewritten-hebrew-light", 620, dict(theme="light", w=600, data="he"), "compare-rewritten"),
    ("compare-rewritten-hebrew-dark", 1000, dict(theme="dark", w=980, data="he"), "compare-rewritten"),
    ("drawings-inline-hebrew-light", 620, dict(theme="light", w=600, data="he"), "drawings"),
    # Phase 6a: git-like graph, compare any two versions, merge requests, auto-open
    ("graph-wide-light", 1000, dict(theme="light", w=980, data="merge"), None),
    ("graph-wide-dark", 1000, dict(theme="dark", w=980, data="merge"), None),
    ("graph-narrow-light", 380, dict(theme="light", w=380, data="merge"), None),
    ("graph-hebrew-wide-light", 1000, dict(theme="light", w=980, data="merge_he"), None),
    ("graph-hebrew-wide-dark", 1000, dict(theme="dark", w=980, data="merge_he"), None),
    ("graph-hebrew-narrow-dark", 380, dict(theme="dark", w=380, data="merge_he"), None),
    ("graph-archived-light", 1000, dict(theme="light", w=980, data="merge"), ["#archT"]),
    ("graph-options-narrow-hebrew-light", 380, dict(theme="light", w=380, data="merge_he"), ["scroll:#reqs"]),
    ("pair-wide-light", 1000, dict(theme="light", w=980, data="merge"), ["#pairT", PICK("Pool fence", "בריכה"), PICK("Garden pergola", "פרגולה בגינה")]),
    ("pair-hebrew-dark", 1000, dict(theme="dark", w=980, data="merge_he"), ["#pairT", PICK("Pool fence", "גדר לבריכה"), PICK("Garden pergola", "פרגולה בגינה"), "scroll:#pairres"]),
    ("pair-narrow-light", 380, dict(theme="light", w=380, data="merge"), ["#pairT", PICK("Pool fence", "x"), PICK("Window schedule", "x")]),
    ("merge-request-light", 1000, dict(theme="light", w=980, data="merge", auto="request"), []),
    ("merge-request-hebrew-light", 1000, dict(theme="light", w=980, data="merge_he", auto="request"), []),
    ("merge-request-pictures-light", 1000, dict(theme="light", w=980, data="merge", auto="request"), ["scroll:#overlaps"]),
    ("merge-confirm-dark", 1000, dict(theme="dark", w=980, data="merge", auto="request"), DECIDE + ["#mergeB"]),
    ("merge-done-light", 1000, dict(theme="light", w=980, data="merge", auto="request"), DECIDE + ["#mergeB", "#yesMerge"]),
    ("merge-narrow-hebrew-dark", 380, dict(theme="dark", w=380, data="merge_he", auto="request"), []),
    ("auto-save-light", 1000, dict(theme="light", w=980, data="merge", auto="save"), []),
]


def shrink(png: Path):
    """Store as a 256-colour PNG when Pillow is available (keeps the committed shots small)."""
    try:
        from PIL import Image
    except ImportError:
        return
    Image.open(png).convert("RGB").quantize(256, dither=Image.Dither.NONE).save(png, optimize=True)


def main():
    OUT.mkdir(exist_ok=True)
    only = set(sys.argv[1:])
    with preview.serve() as base, sync_playwright() as p:
        browser = preview.launch(p)
        for name, width, params, action in SHOTS:
            if only and name not in only:
                continue
            page = browser.new_page(viewport={"width": width, "height": 860}, device_scale_factor=1)
            page.goto(preview.host_url(base, **params))
            v = preview.view(page)
            if params.get("auto") == "request":
                v.locator("#req").wait_for()
            elif params.get("data") == "empty":
                v.locator(".state h2").wait_for()
            else:
                preview.wait_cards(page, 5)
            preview.wait_quiet(page)
            if isinstance(action, list):
                for step in action:
                    if step.startswith("pick:"):
                        en, he = step[5:].split("|")
                        v.locator(".card[data-version]").filter(has_text=en if params.get("data") != "merge_he" else he).first.click()
                    elif step.startswith("scroll:"):
                        v.locator(step[7:]).first.evaluate("e => { const d = document.getElementById(matchMedia('(max-width:759px)').matches ? 'main' : 'detail');"
                                                       " d.scrollTop += e.getBoundingClientRect().top - d.getBoundingClientRect().top - 8; }")
                    elif step.endswith("-noop"):
                        continue
                    else:
                        v.locator(step).first.click()
                    preview.wait_quiet(page, 700)
                preview.wait_quiet(page, 700)
            elif action == "detail":
                v.locator(".row:not(.auto) .card:has(.thumb[data-f])").nth(3).click()
                v.locator("#cmp").click()
                v.locator("#cmpres").wait_for()
                preview.wait_quiet(page, 700)
                v.locator("#detail").evaluate("e => e.scrollTop = 0")
            elif action == "combined":
                v.locator(".row:not(.auto) .card").first.click()
                preview.wait_quiet(page, 700)
            elif action == "combine-hint":
                v.locator('#detail [data-action="combine"]').first.click()
                preview.wait_quiet(page, 500)
            elif action == "combine-version":
                v.locator(".row:not(.auto) .card").filter(has=v.locator('.head[style*="--l2"]')).first.click()  # Extra storey's newest
                v.locator('#detail [data-action="combine"]').click()
                preview.wait_quiet(page, 500)
            elif action in ("compare", "compare-dwg", "compare-rewritten", "drawings"):
                v.locator(".row:not(.auto) .card").first.click()
                if action.startswith("compare"):
                    v.locator("#cmp").click()
                    v.locator("#cmpres .dw").first.wait_for()
                    sec = {"compare": "#cmpres", "compare-dwg": '#cmpres .dw[data-file*=".dwg"]',
                           "compare-rewritten": "#cmpres .dw:has(.rw)"}[action]
                else:
                    v.locator("#dwcmp").click()
                    v.locator("#dwres .dw").first.wait_for()
                    sec = "#dwres"
                v.locator(sec).first.evaluate("e => { const d = document.getElementById('detail');"
                                        " d.scrollTop += e.getBoundingClientRect().top - d.getBoundingClientRect().top - 8; }")
                preview.wait_quiet(page, 1200)
            target = page if params.get("mode") == "fullscreen" else page.locator("#view")
            target.screenshot(path=str(OUT / f"{name}.png"))
            shrink(OUT / f"{name}.png")
            page.close()
            print("saved", name)
        browser.close()


if __name__ == "__main__":
    main()
