"""Protocol check for the timeline screen, run against the preview host (host.html).

    python tools/timeline_preview/check.py

Asserts: the ui/initialize handshake and initialized notification; one card per version; pictures
only for versions that list them, at most 4 at a time; clicking a card asks for its picture;
"Compare with now" calls project_history(changes) and project_compare with the project root and
shows the drawings, pictures of what changed only via project_compare_picture for drawings marked
picture, a failing project_compare keeps the file list; "What changed in the drawings" sends
old=parent new=version; "Go back" sends a
ui/message with the short id and never calls project_versions or any other write tool; "Load
older" calls project_timeline with a higher limit; theme/locale changes apply; a combined version shows its tag and joining line, and "Combine
into the current option" only sends a ui/message; a host that refuses
tools or messages is handled; the empty project state; no console errors in the screen.
Phase 6a (data=merge): one graph column per option with main first (left; right in Hebrew) and merge
marks; ahead/behind chips and the "Show archived" toggle; Compare two versions calls project_compare
with old=<older> new=<newer>; the merge request page decides, acknowledges, asks inside the screen
before project_combine(action="merge"), then reloads the timeline and selects the merge version;
auto=save / auto=request: the screen loads project_timeline itself and selects the version / opens
the request; the only write tool is project_combine with a merge-request action.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from playwright.sync_api import sync_playwright  # noqa: E402

import preview  # noqa: E402

READ_TOOLS = {"project_picture", "project_history", "project_timeline", "project_compare", "project_compare_picture"}
ok_count = 0


def check(cond, what):
    global ok_count
    if not cond:
        raise AssertionError(what)
    ok_count += 1
    print("  ok:", what)


def log(page):
    return page.evaluate("window.__log")


def sent(page, method=None, tool=None):
    out = [m for m in log(page) if m["dir"] == "view->host" and (method is None or m.get("method") == method)]
    if tool:
        out = [m for m in out if (m.get("params") or {}).get("name") == tool]
    return out


def max_in_flight(entries, tool):
    ids, cur, peak = set(), 0, 0
    for m in entries:
        if m["dir"] == "view->host" and m.get("method") == "tools/call" and m["params"].get("name") == tool:
            ids.add(m["id"]); cur += 1; peak = max(peak, cur)
        elif m["dir"] == "host->view" and m.get("id") in ids and "method" not in m:
            ids.discard(m["id"]); cur -= 1
    return peak


def open_page(browser, base, width=1000, **params):
    page = browser.new_page(viewport={"width": width, "height": 860})
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(preview.host_url(base, **params))
    return page, errors


def main():
    sample = json.loads((HERE / "sample.json").read_text(encoding="utf-8"))
    full = json.loads((HERE / "sample_full.json").read_text(encoding="utf-8"))
    with_pics = {v["short"] for v in sample["versions"] if v["pictures"]}
    with preview.serve() as base, sync_playwright() as p:
        browser = preview.launch(p)

        print("main flow")
        page, errors = open_page(browser, base, w=980)
        v = preview.view(page)
        preview.wait_cards(page, len(sample["versions"]))
        preview.wait_quiet(page, 1500)
        msgs = log(page)
        init = sent(page, "ui/initialize")
        check(len(init) == 1 and init[0]["params"]["protocolVersion"] == "2026-01-26"
              and "appInfo" in init[0]["params"] and "appCapabilities" in init[0]["params"], "ui/initialize sent once with spec params")
        i_init = msgs.index(init[0])
        i_res = next(i for i, m in enumerate(msgs) if m["dir"] == "host->view" and m.get("id") == init[0]["id"])
        i_done = next(i for i, m in enumerate(msgs) if m.get("method") == "ui/notifications/initialized")
        check(i_init < i_res < i_done, "initialized notification follows the initialize result")
        check(page.evaluate("window.__state.initialized"), "host saw the handshake complete")
        check(len(sent(page, "ui/notifications/size-changed")) >= 1, "size-changed sent")
        cards = v.locator(".card[data-version]")
        check(cards.count() == len(sample["versions"]), f"{len(sample['versions'])} version cards rendered")
        check(v.locator(".msg").first.get_attribute("dir") == "auto", "messages use dir=auto")
        pic_calls = sent(page, "tools/call", "project_picture")
        check(pic_calls and all(c["params"]["arguments"]["version"] in with_pics for c in pic_calls),
              "project_picture only for versions that list pictures")
        check(all(c["params"]["arguments"]["path"] == sample["root"] for c in pic_calls), "pictures asked with the project root")
        check(len(pic_calls) < len(with_pics), f"pictures load lazily ({len(pic_calls)} of {len(with_pics)} so far)")
        check(max_in_flight(log(page), "project_picture") <= 4, "at most 4 picture calls at a time")

        target = next(x for x in reversed(sample["versions"]) if x["pictures"] and not x["thinned"])
        before = len(sent(page, "tools/call", "project_picture"))
        v.locator(f'.card[data-version="{target["short"]}"]').click()
        v.locator("#big img").wait_for(timeout=5000)
        after = sent(page, "tools/call", "project_picture")[before:]
        check(any(c["params"]["arguments"]["version"] == target["short"] for c in after), "clicking a card requests its picture")

        v.locator('[data-action="compare"]').click()
        v.locator("#cmpres").wait_for(timeout=5000)
        hist = sent(page, "tools/call", "project_history")
        check(len(hist) == 1 and hist[0]["params"]["arguments"] == {"path": sample["root"], "show": "changes",
                                                                     "old": target["short"], "new": ""},
              "Compare with now calls project_history(path=root, show=changes, old=<short>, new='')")
        v.locator("#cmpres .dw").first.wait_for(timeout=5000)
        pc = sent(page, "tools/call", "project_compare")
        check(len(pc) == 1 and pc[0]["params"]["arguments"] == {"path": sample["root"], "old": target["short"], "new": ""},
              "Compare with now also calls project_compare(path=root, old=<short>, new='')")
        check(v.locator("#cmpres .bdg").count() >= 1, "object counts shown for a Rhino drawing")
        for k in range(v.locator("#cmpres .dpic").count()):
            v.locator("#cmpres .dpic").nth(k).scroll_into_view_if_needed()
        page.wait_for_timeout(600)
        cp = sent(page, "tools/call", "project_compare_picture")
        marked = set(v.locator("#cmpres .dpic").evaluate_all("ds => ds.map(d => d.dataset.f)"))
        check(cp and {c["params"]["arguments"]["file"] for c in cp} <= marked and all(c["params"]["arguments"]["new"] == ""
                         for c in cp), "compare pictures only for drawings marked picture")
        dwg = v.locator('#cmpres .dw[data-file$=".dwg"]:not(:has(.rw))').first
        check(dwg.locator(".bdg").count() == 1 and "AutoCAD" not in dwg.inner_text(),
              "a DWG read through its hidden copy shows counts and no file-level note")
        check(v.locator("#cmpres .rw").count() == 1 and "Most of this drawing changed" in v.locator("#cmpres .rw").inner_text(),
              "a rewritten drawing gets its note")
        check(v.locator("#cmpres .leg").first.locator("li").count() == 4, "the legend has new / changed in place / removed / unchanged")

        newest = sample["versions"][0]
        v.locator(f'.card[data-version="{newest["short"]}"]').click()
        v.locator('[data-action="drawings"]').click()
        v.locator("#dwres .dw").first.wait_for(timeout=5000)
        pc = sent(page, "tools/call", "project_compare")
        check(pc[-1]["params"]["arguments"] == {"path": sample["root"], "old": newest["parents"][0], "new": newest["short"]},
              "What changed in the drawings sends old=parent, new=version")
        v.locator(f'.card[data-version="{target["short"]}"]').click()
        v.locator("#cmpres").wait_for(timeout=5000)

        v.locator('[data-action="go-back"]').click()
        page.wait_for_timeout(400)
        um = sent(page, "ui/message")
        check(len(um) == 1 and um[0]["params"]["role"] == "user" and isinstance(um[0]["params"]["content"], list)
              and um[0]["params"]["content"][0]["type"] == "text" and target["short"] in um[0]["params"]["content"][0]["text"],
              "Go back sends ui/message (content array, text block) with the short id")
        check("Claude" in v.locator("#dnotice").inner_text(), "the screen says the chat will ask first")

        v.locator('[data-action="ask"]').click()
        page.wait_for_timeout(300)
        check(len(sent(page, "ui/message")) == 2, "Ask about it in the chat sends a ui/message")

        thin = next(x for x in sample["versions"] if x["thinned"])
        v.locator(f'.card[data-version="{thin["short"]}"]').click()
        check(v.locator('[data-action="go-back"]').count() == 0 and v.locator(".thinnote").count() == 1,
              "thinned version: no go-back button, a note instead")

        v.locator(".card[data-version]").first.focus()
        page.keyboard.press("ArrowDown")
        check(v.locator(".card:focus").get_attribute("data-version") == sample["versions"][1]["short"], "arrow keys move between cards")
        page.keyboard.press("Escape")
        check(v.locator("#app").get_attribute("data-view") == "list", "Escape closes the detail panel")

        v.locator("#older").click()
        v.locator(f'.card[data-version="{full["versions"][-1]["short"]}"]').wait_for(timeout=5000)
        tl = sent(page, "tools/call", "project_timeline")
        check(len(tl) == 1 and tl[0]["params"]["arguments"]["limit"] > len(sample["versions"]), "Load older calls project_timeline with a higher limit")
        check(v.locator(".card[data-version]").count() == len(full["versions"]), "older versions rendered")

        v.locator("#autoT").click()
        check(v.locator(".row.auto").count() == 0, "automatic versions can be hidden")
        v.locator("#autoT").click()

        page.locator("#theme").click()
        page.wait_for_timeout(200)
        check(v.locator("html").get_attribute("data-theme") == "dark", "host-context-changed theme applies")
        page.locator("#lang").click()
        page.wait_for_timeout(200)
        check(v.locator("html").get_attribute("dir") == "rtl", "host-context-changed locale he-IL turns the screen RTL")

        called = {m["params"]["name"] for m in sent(page, "tools/call")}
        check(called <= READ_TOOLS and "project_versions" not in called, f"only read tools were called: {sorted(called)}")
        check(not errors, f"no console errors ({errors})")
        page.close()

        print("older server without drawing compare")
        page, errors = open_page(browser, base, w=980, cmp="0")
        v = preview.view(page)
        preview.wait_cards(page, 3)
        v.locator(".row:not(.auto) .card").first.click()
        v.locator('[data-action="compare"]').click()
        v.locator("#cmpres .fl").wait_for(timeout=5000)
        page.wait_for_timeout(700)
        check(v.locator("#cmpres .fl li").count() >= 1 and v.locator(".dw").count() == 0,
              "a failing project_compare keeps the plain file list")
        check(not errors, f"no console errors ({errors})")
        page.close()

        print("fullscreen request")
        page, errors = open_page(browser, base, w=980)
        v = preview.view(page)
        preview.wait_cards(page, 3)
        v.locator("#fullT").click()
        page.wait_for_timeout(300)
        check(sent(page, "ui/request-display-mode")[0]["params"] == {"mode": "fullscreen"}, "Full screen asks ui/request-display-mode")
        check(v.locator("html").evaluate("e => e.classList.contains('fixed')"), "fullscreen switches to the fixed-height layout")
        page.close()

        print("host without tools or messages")
        page, errors = open_page(browser, base, w=980, tools="0", msg="0")
        v = preview.view(page)
        preview.wait_cards(page, 3)
        preview.wait_quiet(page, 800)
        check(v.locator(".thumb.none").count() >= 1 and v.locator(".thumb img").count() == 0, "pictures fall back when tools/call is refused")
        v.locator(".card[data-version]").first.click()
        v.locator('[data-action="go-back"]').click()
        page.wait_for_timeout(300)
        n = v.locator("#dnotice")
        check("err" in (n.get_attribute("class") or "") and sample["versions"][0]["short"] in n.inner_text(),
              "a refused ui/message shows the text to type instead")
        v.locator('[data-action="compare"]').click()
        page.wait_for_timeout(400)
        check(v.locator(".sec h3").first.inner_text() != "", "a refused compare shows a message")
        check(not errors, f"no console errors ({errors})")
        page.close()

        print("Hebrew project, narrow")
        page, errors = open_page(browser, base, width=380, w=380, data="he")
        v = preview.view(page)
        preview.wait_cards(page, 3)
        check(v.locator("html").get_attribute("dir") == "rtl", "Hebrew locale renders RTL")
        v.locator(".row:not(.auto) .card").first.click()
        check(v.locator("#list").is_hidden() and v.locator("#detail").is_visible(), "narrow: detail replaces the list")
        v.locator("#back").click()
        check(v.locator("#list").is_visible(), "narrow: back to timeline")
        check(not errors, f"no console errors ({errors})")
        page.close()

        print("combined versions (Phase 5)")
        page, errors = open_page(browser, base, w=980)
        v = preview.view(page)
        preview.wait_cards(page, 3)
        preview.wait_quiet(page, 600)
        comb = next(x for x in sample["versions"] if len(x["parents"]) == 2)
        row = v.locator(f'li.row[data-s="{comb["short"]}"]')
        check(row.locator(".comb").inner_text().strip() == f'Combined from {comb["combined_from"]["option"]}',
              "a combined version shows which option it was combined from")
        check(v.locator(f'#graph path[data-join="{comb["short"]}"]').count() == 1, "one line joins into the combined version")
        btn = v.locator('#detail [data-action="combine"]')
        check(btn.count() == 1 and btn.get_attribute("data-option") == "Extra storey",
              "Combine into the current option only for options not already part of it")
        btn.click()
        page.wait_for_timeout(300)
        um = sent(page, "ui/message")
        check(len(um) == 1 and um[0]["params"]["content"][0]["text"] ==
              f'Combine option "Extra storey" into the current option "{sample["option"]}" of {sample["project"]}.',
              "Combine sends a ui/message to the chat")
        check(not sent(page, "tools/call", "project_combine"), "the screen never calls project_combine")
        check(not errors, f"no console errors ({errors})")
        page.close()

        print("Phase 6a: git-like graph, compare two, merge requests")
        merge = json.loads((HERE / "sample_merge.json").read_text(encoding="utf-8"))
        page, errors = open_page(browser, base, w=980, data="merge")
        v = preview.view(page)
        preview.wait_cards(page, 3)
        preview.wait_quiet(page, 600)
        dots = v.locator("#graph circle[data-v]").evaluate_all("cs => cs.map(c => [c.dataset.v, +c.getAttribute('cx'), +c.dataset.col])")
        lane = {x["short"]: x["lane"] for x in merge["versions"]}
        cols = {}
        for s_, x, c in dots:
            cols.setdefault(lane[s_], set()).add(x)
        check(all(len(x) == 1 for x in cols.values()) and len({min(x) for x in cols.values()}) == len(cols), "one graph column per option")
        check(min(cols[0]) == min(min(x) for x in cols.values()), "main is the first column (left in English)")
        archived = next(o for o in merge["options"] if o.get("archived"))
        check(archived["lane"] not in cols and v.locator("#archT").count() == 1, "the archived option is hidden behind Show archived")
        check(v.locator("#graph circle[data-merge]").count() == sum(len(x["parents"]) > 1 for x in merge["versions"]), "every merge has its mark")
        garden = next(o for o in merge["options"] if o["name"] == "גינה")
        chips = v.locator('#detail li[data-opt="גינה"] .chip').all_inner_texts()
        check(chips == [f'{garden["ahead"]} not in main', f'{garden["behind"]} behind main'], f"ahead/behind chips ({chips})")
        check(v.locator('#detail li[data-opt="בריכה"] .chip[data-chip=merged]').inner_text() == "Merged into main", "merged badge")
        v.locator("#pairT").click()
        a, b = merge["versions"][0], merge["versions"][6]
        v.locator(f'.card[data-version="{a["short"]}"]').click()
        v.locator(f'.card[data-version="{b["short"]}"]').click()
        v.locator("#pairres .dw").first.wait_for(timeout=5000)
        pc = sent(page, "tools/call", "project_compare")
        check(pc[-1]["params"]["arguments"] == {"path": merge["root"], "old": b["short"], "new": a["short"]}, "Compare two versions: old = older, new = newer")
        v.locator("#ba img").nth(1).wait_for(timeout=5000)
        check(v.locator("#ba img").count() == 2, "before/after slider with both pictures")
        page.keyboard.press("Escape")
        v.locator('#reqs [data-req="m2"]').click()
        v.locator("#req").wait_for(timeout=5000)
        check(v.locator("#mergeB").is_disabled() and v.locator('#checks li[data-ok="false"]').count() == 2, "open request: merge waits for the checks")
        v.locator('[data-action="decide"][data-choice="theirs"]').first.click()
        page.wait_for_timeout(600)
        v.locator('[data-action="decide"][data-choice="both"]').click()
        page.wait_for_timeout(600)
        v.locator('[data-action="acknowledge"]').click()
        page.wait_for_timeout(600)
        check(v.locator("#mergeB").is_enabled(), "all decided and checked: Merge is enabled")
        v.locator("#mergeB").click()
        check(v.locator("#confirm").count() == 1 and not [m for m in sent(page, "tools/call", "project_combine")
                                                          if m["params"]["arguments"]["action"] == "merge"], "Merge asks inside the screen first")
        n_tl = len(sent(page, "tools/call", "project_timeline"))
        v.locator("#yesMerge").click()
        v.locator(".card[aria-current=true] .mreq").wait_for(timeout=5000)
        check(len(sent(page, "tools/call", "project_timeline")) > n_tl, "after merging the timeline is loaded again")
        check("Merged" in v.locator("#dnotice").inner_text(), "the merge version is selected with a notice")
        acts = [m["params"]["arguments"]["action"] for m in sent(page, "tools/call", "project_combine")]
        check(acts == ["request", "decide", "decide", "decide", "merge"], f"project_combine actions {acts}")
        called = {m["params"]["name"] for m in sent(page, "tools/call")}
        check(called - {"project_combine"} <= READ_TOOLS, f"no other write tool ({sorted(called)})")
        check(not errors, f"no console errors ({errors})")
        page.close()

        for auto in ("save", "request"):
            page, errors = open_page(browser, base, w=980, data="merge_he", auto=auto)
            v = preview.view(page)
            (v.locator("#req") if auto == "request" else v.locator(".card[aria-current=true]")).wait_for(timeout=8000)
            check(sent(page, "tools/call", "project_timeline") and v.locator("html").get_attribute("dir") == "rtl",
                  f"auto={auto}: the screen loads the timeline itself (Hebrew, RTL)")
            if auto == "save":
                he = json.loads((HERE / "sample_merge_he.json").read_text(encoding="utf-8"))
                check(v.locator(".card[aria-current=true]").get_attribute("data-version") == he["versions"][0]["short"],
                      "auto=save selects the saved version")
            check(not errors, f"no console errors ({errors})")
            page.close()

        print("empty project")
        page, errors = open_page(browser, base, w=740, data="empty")
        v = preview.view(page)
        v.locator(".state h2").wait_for()
        check(v.locator(".card").count() == 0, "empty project shows the empty state")
        v.locator("#saveFirst").click()
        page.wait_for_timeout(300)
        check(len(sent(page, "ui/message")) == 1, "empty state can ask the chat to save a first version")
        check(not errors, f"no console errors ({errors})")
        page.close()
        browser.close()
    print(f"all {ok_count} checks passed")


if __name__ == "__main__":
    main()
