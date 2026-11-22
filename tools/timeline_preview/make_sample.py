"""Generate sample timeline data for the preview host (no dependencies).

Writes, next to this file:
  sample.json      English project, 3 options, newest 25 of 34 versions (more: true); the newest
                   two show Phase 5: a version that took one change from another option, and a
                   combined version (two parents) that brought in the Courtyard option
  sample_full.json the same project with all 31 versions (what "Load older" returns)
  sample_he.json   a Hebrew project (Hebrew option names and messages)
  empty.json       a project with no versions yet
  sample_merge.json / sample_merge_he.json  Phase 6a: options main, בריכה, גינה, בריכה + גינה (and an
                   archived one), ahead/behind/merged_into, a merged and an open merge request
  requests_merge.json  {"en"|"he": {id: merge_requests.view() result}} answered by host.html
  pictures.json    {"<short>|<file>": base64 PNG}: small generated plan drawings
  compare_pictures.json  {"plan" | "massing" | "pix": base64 PNG}: what project_compare_picture
                   draws (green/orange/red plan overlays, and the old | new | changes panels for DWG)
The data follows the contract in server/src/arch_apps_mcp/timeline.py.
Dates are relative to a fixed point; host.html shifts them so the newest is ~2 hours old.
"""
from __future__ import annotations

import base64
import hashlib
import json
import random
import struct
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
TZ = timezone(timedelta(hours=2))
END = datetime(2026, 11, 20, 9, 30, tzinfo=TZ)


# ------------------------------------------------------------------ tiny PNG drawing
def png(w: int, h: int, px: bytearray) -> bytes:
    raw = b"".join(b"\x00" + bytes(px[y * w:(y + 1) * w]) for y in range(h))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def plan(seed: int, w: int = 240, h: int = 160, variant: str = "plan") -> bytes:
    """A schematic floor plan: outer walls, a few rooms, a stair, door gaps. Seed varies it."""
    r = random.Random(seed)
    px = bytearray([250] * (w * h))

    def rect(x0, y0, x1, y1, c=40):
        for y in range(max(0, y0), min(h, y1)):
            for x in range(max(0, x0), min(w, x1)):
                px[y * w + x] = c

    def clear(x0, y0, x1, y1):
        rect(x0, y0, x1, y1, 250)

    m, t = 14, 4
    rect(m, m, w - m, m + t); rect(m, h - m - t, w - m, h - m)
    rect(m, m, m + t, h - m); rect(w - m - t, m, w - m, h - m)
    vx = r.randint(70, 140)
    rect(vx, m, vx + 2, h - m)
    hy = r.randint(55, 82)
    rect(m, hy, vx, hy + 2)
    hx2 = r.randint(vx + 30, w - 50)
    rect(hx2, hy - 20, hx2 + 2, h - m)
    rect(vx, hy - 20, w - m, hy - 18)
    clear(vx - 1, hy + 14, vx + 3, hy + 30)          # doors
    clear(m + 20, hy - 1, m + 40, hy + 3)
    clear(hx2 - 1, hy + 10, hx2 + 3, hy + 24)
    sx, sy = r.randint(m + 10, vx - 40), r.randint(hy + 12, h - m - 40)  # stair
    for i in range(7):
        rect(sx, sy + i * 4, sx + 26, sy + i * 4 + 1, 110)
    rect(sx, sy, sx + 1, sy + 26, 110); rect(sx + 26, sy, sx + 27, sy + 27, 110)
    if variant == "section":
        for x in range(m, w - m, 6):                    # ground hatch
            for k in range(6):
                if 0 <= h - m + 2 + k < h and x + k < w:
                    px[(h - m + 2 + k) * w + x + k] = 120
    for _ in range(r.randint(1, 3)):                   # furniture blocks
        fx, fy = r.randint(vx + 10, w - m - 40), r.randint(m + 6, max(m + 6, hy - 36))
        rect(fx, fy, fx + r.randint(14, 30), fy + r.randint(8, 14), 170)
    return png(w, h, px)


# ------------------------------------------------------------------ colour pictures for drawing compare
ADD, DEL, GREY, BG = (22, 163, 74), (220, 38, 38), (176, 176, 176), (255, 255, 255)
CHANGED = (234, 88, 12)  # orange: changed in place (compare_picture.CHANGED)


class Canvas:
    """An RGB canvas with thick (optionally dashed) lines, like compare_picture draws."""

    def __init__(self, w, h):
        self.w, self.h, self.px = w, h, [list(BG) for _ in range(w * h)]

    def dot(self, x, y, c, a=1.0):
        if 0 <= x < self.w and 0 <= y < self.h:
            p = self.px[y * self.w + x]
            for i in range(3):
                p[i] = round(p[i] * (1 - a) + c[i] * a)

    def rect(self, x0, y0, x1, y1, c, a=1.0):
        for y in range(y0, y1):
            for x in range(x0, x1):
                self.dot(x, y, c, a)

    def line(self, x0, y0, x1, y1, c, width=1, dash=0):
        n = max(abs(x1 - x0), abs(y1 - y0), 1)
        for i in range(n + 1):
            if dash and (i // dash) % 2:
                continue
            x, y = round(x0 + (x1 - x0) * i / n), round(y0 + (y1 - y0) * i / n)
            for dx in range(width):
                for dy in range(width):
                    self.dot(x + dx, y + dy, c)

    def poly(self, pts, c, width=1, dash=0, closed=False):
        pts = pts + [pts[0]] if closed else pts
        for (a, b), (cc, d) in zip(pts, pts[1:]):
            self.line(a, b, cc, d, c, width, dash)

    def arc(self, cx, cy, r, a0, a1, c, width=1, dash=0):
        import math
        pts = [(round(cx + r * math.cos(math.radians(a))), round(cy + r * math.sin(math.radians(a))))
               for a in range(a0, a1 + 1, 6)]
        self.poly(pts, c, width, dash)

    def png(self):
        raw = b"".join(b"\x00" + bytes(v for p in self.px[y * self.w:(y + 1) * self.w] for v in p) for y in range(self.h))
        def chunk(t, d):
            return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", self.w, self.h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def _walls(cv, ox=0, oy=0, k=1.0, c=GREY, width=1, door_x=150):
    """A small apartment plan in grey (scaled by k, offset by ox/oy)."""
    def L(*pts):
        cv.poly([(round(ox + x * k), round(oy + y * k)) for x, y in pts], c, width)
    L((30, 30), (450, 30), (450, 290), (30, 290), (30, 30))
    L((30, 34), (450, 34)); L((30, 286), (450, 286)); L((34, 30), (34, 290)); L((446, 30), (446, 290))
    L((200, 30), (200, 130)); L((200, 170), (200, 290))
    L((30, 160), (door_x - 20, 160)); L((door_x + 20, 160), (200, 160))
    L((320, 30), (320, 200)); L((320, 240), (320, 290))
    for i in range(8):                                   # stair
        L((230 + i * 10, 220), (230 + i * 10, 270))
    L((230, 220), (300, 220)); L((230, 270), (300, 270))
    L((360, 60), (420, 60), (420, 100), (360, 100), (360, 60))   # kitchen island


def compare_plan() -> bytes:
    cv = Canvas(480, 320)
    cv.rect(94, 126, 156, 196, ADD, 0.15)                # halos
    cv.rect(124, 126, 186, 196, DEL, 0.15)
    cv.rect(320, 104, 452, 120, ADD, 0.15)
    _walls(cv, door_x=150)
    cv.rect(131, 157, 171, 164, BG)                      # the door's old gap is drawn by the change
    cv.line(30, 160, 130, 160, GREY); cv.line(170, 160, 200, 160, GREY)
    cv.line(150, 160, 150, 190, DEL, 2, 4); cv.arc(150, 160, 30, 0, 90, DEL, 2, 4)   # old door
    cv.line(120, 160, 120, 190, ADD, 2); cv.arc(120, 160, 30, 0, 90, ADD, 2)         # door, new place
    cv.line(100, 160, 100, 161, GREY)
    cv.line(322, 110, 446, 110, ADD, 2); cv.line(322, 114, 446, 114, ADD, 2)         # new wall
    cv.poly([(360, 60), (420, 60), (420, 100), (360, 100)], DEL, 2, 4, closed=True)  # island removed
    cv.rect(224, 214, 306, 276, CHANGED, 0.13)                                        # stair changed in place
    cv.line(230, 220, 300, 220, CHANGED, 2); cv.line(230, 270, 300, 270, CHANGED, 2)
    for i in range(8):
        cv.line(230 + i * 10, 220, 230 + i * 10, 270, CHANGED, 1)
    cv.line(230, 245, 296, 245, CHANGED, 2); cv.line(288, 239, 298, 245, CHANGED, 2); cv.line(288, 251, 298, 245, CHANGED, 2)
    return cv.png()


def compare_massing() -> bytes:
    cv = Canvas(480, 320)
    cv.rect(260, 40, 444, 150, ADD, 0.13)
    for b in ((40, 60, 250, 280), (250, 150, 440, 280)):
        cv.poly([(b[0], b[1]), (b[2], b[1]), (b[2], b[3]), (b[0], b[3])], GREY, 1, closed=True)
    for x in range(60, 250, 30):
        cv.line(x, 60, x, 280, (205, 205, 205))
    cv.poly([(250, 70), (420, 70), (420, 150)], DEL, 2, 4)                          # old terrace edge
    cv.poly([(266, 46), (438, 46), (438, 150), (266, 150)], ADD, 2, closed=True)    # pergola
    for x in range(286, 438, 18):
        cv.line(x, 46, x, 150, ADD, 1)
    cv.rect(54, 196, 186, 244, CHANGED, 0.13)                                        # roof light changed in place
    cv.poly([(60, 200), (180, 200), (180, 240), (60, 240)], CHANGED, 2, closed=True)
    return cv.png()


def compare_pix() -> bytes:
    """old | new | changes, like compare_picture.pixel_diff for a DWG."""
    pw, ph, m = 220, 148, 10
    cv = Canvas(3 * pw + 4 * m, ph + 2 * m)
    k = pw / 480
    for i, door in enumerate((150, 120, 120)):
        ox = m + i * (pw + m)
        c = (230, 230, 230) if i == 2 else (40, 40, 40)
        _walls(cv, ox, m, k, c, 1, door)
        if i == 1:
            cv.line(ox + round(322 * k), m + round(112 * k), ox + round(446 * k), m + round(112 * k), (40, 40, 40))
    ox = m + 2 * (pw + m)
    for x0, y0, x1, y1 in ((112, 160, 132, 192), (140, 160, 162, 192), (322, 108, 446, 116)):
        cv.rect(ox + round(x0 * k), m + round(y0 * k), ox + round(x1 * k), m + round(y1 * k), DEL, 0.85)
    return cv.png()


# ------------------------------------------------------------------ versions
def sid(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()


EN = {
    "project": "Kfar Saba Residence",
    "root": "/Users/noa/Projects/Kfar Saba Residence",
    "options": ["Main scheme", "Courtyard", "Extra storey"],
    "author": "Noa Levi",
    "main": [
        "Site survey and existing walls traced",
        "Ground floor layout, first pass",
        "Kitchen opened to the living room",
        "Concept presented to client",
        "תוספת ממ\"ד בצד המזרחי",
        "Stair moved to the north wall",
        "Bedrooms reshuffled after client call",
        "Window schedule started",
        "חזיתות: פתחים בחזית הדרומית",
        "Structural grid aligned with engineer",
        "Bathroom fixtures updated",
        "Permit drawings, sheet set A-100 to A-104",
        "Parking layout and gate",
        "Section A-A redrawn with new slab heights",
    ],
    "courtyard": [
        "Courtyard option: central void",
        "Living wraps the courtyard",
        "חצר פנימית עם עץ זית",
        "Glazing study around the courtyard",
        "Courtyard roof overhang",
    ],
    "storey": [
        "Extra storey: massing",
        "Second floor bedrooms",
        "Roof terrace and pergola",
        "קומה שנייה: חדר עבודה",
    ],
    "approvals": {"main:3": ("Concept approved", "Client signed off the concept"),
                  "main:11": ("Permit submission", "Submitted to the municipality"),
                  "courtyard:3": ("Courtyard for review", "")},
    "files": ["plans/ground-floor.dwg", "plans/first-floor.dwg", "sections/section-aa.dwg",
              "elevations/south.dwg", "model/massing.3dm", "sheets/permit-set.indd"],
}

HE = {
    "project": "בית משפחת כהן, רעננה",
    "root": "/Users/noam/פרויקטים/בית כהן",
    "options": ["ראשי", "חצר פנימית", "קומה נוספת"],
    "author": "נועם אשכנזי",  # versions carry the person's full name
    "main": [
        "מדידה וקירות קיימים", "קומת קרקע, סקיצה ראשונה", "מטבח פתוח לסלון", "הצגה ללקוח",
        "תוספת ממ\"ד בצד המזרחי", "מדרגות הועברו לקיר הצפוני", "חדרי שינה אחרי שיחה עם הלקוחות",
        "רשימת חלונות", "חזיתות: פתחים בחזית הדרומית", "תיאום רשת קונסטרוקציה עם המהנדס",
        "עדכון כלים סניטריים", "תוכניות להיתר, גיליונות A-100 עד A-104", "חניה ושער",
        "חתך א-א מחדש עם גובהי תקרה",
    ],
    "courtyard": ["חלופת חצר: חלל מרכזי", "הסלון סביב החצר", "חצר עם עץ זית", "בדיקת זיגוג סביב החצר",
                  "גגון מעל החצר"],
    "storey": ["קומה נוספת: נפחים", "חדרי שינה בקומה השנייה", "מרפסת גג ופרגולה", "חדר עבודה בקומה העליונה"],
    "approvals": {"main:3": ("אישור קונספט", "הלקוחות אישרו את הקונספט"),
                  "main:11": ("הגשה להיתר", "הוגש לעירייה"),
                  "courtyard:3": ("חצר לבדיקה", "")},
    "files": ["תוכניות/קומת-קרקע.dwg", "תוכניות/קומה-א.dwg", "חתכים/חתך-אא.dwg", "חזיתות/דרום.dwg",
              "מודל/נפחים.3dm", "גיליונות/היתר.indd"],
}


def build(spec: dict, total_main_extra: int = 6):
    """-> (versions newest first, options, approvals). main gets `total_main_extra` older versions."""
    files = spec["files"]
    extra_old = [f"Early sketch {i + 1}" if spec is EN else f"סקיצה מוקדמת {i + 1}"
                 for i in range(total_main_extra)]
    main_msgs = extra_old + spec["main"]
    rows = []  # (lane, key, message, parent_key)
    t = END - timedelta(days=46)
    seq = []
    for i, m in enumerate(main_msgs):
        seq.append(("main", i, m))
    # interleave: courtyard branches from main index 6+4, storey from main 6+8
    branch_c, branch_s = len(extra_old) + 4, len(extra_old) + 8
    order = []
    ci = si = 0
    for lane, i, m in seq:
        order.append((lane, i, m))
        if i > branch_c and ci < len(spec["courtyard"]) and i % 1 == 0:
            order.append(("courtyard", ci, spec["courtyard"][ci])); ci += 1
        if i > branch_s and si < len(spec["storey"]):
            order.append(("storey", si, spec["storey"][si])); si += 1
    while ci < len(spec["courtyard"]):
        order.append(("courtyard", ci, spec["courtyard"][ci])); ci += 1
    while si < len(spec["storey"]):
        order.append(("storey", si, spec["storey"][si])); si += 1

    # automatic versions before some of Claude's edits
    autos = {("main", len(extra_old) + 6), ("main", len(extra_old) + 12), ("courtyard", 2), ("storey", 2)}
    lane_no = {"main": 0, "courtyard": 1, "storey": 2}
    last = {}
    versions = []
    r = random.Random(7)
    prev_files = {"main": set(), "courtyard": None, "storey": None}
    for n, (lane, i, m) in enumerate(order):
        if (lane, i) in autos:
            t += timedelta(minutes=r.randint(20, 300))
            key = f"{lane}:auto{i}"
            parent = last[lane]
            versions.append(dict(key=key, lane=lane, msg="Before Claude's changes",
                                 author="Claude (automatic)", automatic=True, date=t, parent=parent,
                                 pics=False))
            last[lane] = key
        t += timedelta(hours=r.randint(3, 40))
        if lane == "main":
            parent = last.get("main")
        elif lane not in last:
            parent = f"main:{branch_c if lane == 'courtyard' else branch_s}"
        else:
            parent = last[lane]
        key = f"{lane}:{i}"
        versions.append(dict(key=key, lane=lane, msg=m, author=spec["author"], automatic=False, date=t,
                             parent=parent, pics=True))
        last[lane] = key

    # file changes and pictures
    known: dict[str, set] = {}
    for v in versions:
        before = set(known.get(v["parent"], set())) if v["parent"] else set()
        after = set(before)
        added, changed, deleted = [], [], []
        if not before:
            added = files[:2]
        else:
            k = r.randint(1, 3)
            pool = [f for f in files if f in before]
            changed = sorted(r.sample(pool, min(k, len(pool))))
            if r.random() < 0.35:
                cand = [f for f in files if f not in before]
                if cand:
                    added = [cand[0]]
            if r.random() < 0.08 and len(pool) > 3:
                deleted = [pool[-1]]
        after |= set(added); after -= set(deleted)
        if v["automatic"]:
            added, deleted = [], []
        known[v["key"]] = after
        v["added"], v["changed"], v["deleted"] = sorted(added), sorted(changed), sorted(deleted)
        pf = [f for f in (changed + added) if f.endswith((".dwg", ".3dm"))][:2]
        if v["pics"] and pf and r.random() < 0.88:
            v["pictures"] = [{"file": f, "app": "rhino" if f.endswith(".3dm") else "autocad",
                              "width": 240, "height": 160} for f in pf]
        else:
            v["pictures"] = []

    ids = {v["key"]: sid(spec["project"] + v["key"]) for v in versions}
    approvals = []
    out = []
    thinned_keys = {f"main:{len(extra_old) + 5}", f"main:{len(extra_old) + 1}", f"main:{len(extra_old) + 2}", f"main:{len(extra_old) - 2}"}
    heads = {}
    for v in versions:
        heads[v["lane"]] = v["key"]
    for v in versions:
        lane = v["lane"]
        apv = spec["approvals"].get(_ap_key(v["key"], len(extra_old)))
        thin = v["key"] in thinned_keys
        if thin:
            v["pictures"] = []
        rec = {
            "id": ids[v["key"]], "short": ids[v["key"]][:7], "message": v["msg"],
            "date": v["date"].isoformat(), "author": v["author"], "lane": lane_no[lane],
            "parents": [ids[v["parent"]][:7]] if v["parent"] else [],
            "heads": [spec["options"][lane_no[lane]]] if heads[lane] == v["key"] else [],
            "approvals": [apv[0]] if apv else [], "automatic": v["automatic"], "thinned": thin,
            "added": v["added"], "changed": v["changed"], "deleted": v["deleted"],
            "pictures": v["pictures"],
        }
        if apv:
            approvals.append({"name": apv[0], "version": rec["short"], "message": apv[1]})
        out.append(rec)
    out.sort(key=lambda x: x["date"], reverse=True)
    approvals.sort(key=lambda a: next(x["date"] for x in out if x["short"] == a["version"]), reverse=True)
    options = [{"name": spec["options"][i], "head": next(x["short"] for x in out if x["lane"] == i),
                "current": i == 0, "lane": i} for i in range(3)]
    return out, options, approvals, versions


def _ap_key(key: str, offset: int) -> str:
    lane, _, i = key.partition(":")
    if lane == "main" and i.isdigit():
        return f"main:{int(i) - offset}"
    return key


def combine(spec, versions, options):
    """Phase 5 (project_combine): on the main option, a version that took one change from
    "Extra storey" (one parent, message 'Took "..."') and then a combined version that brought in
    "Courtyard" (two parents: [main's last, Courtyard's last]). Adds "combined_from" and
    "included" (timeline.py) to every version and "included" to every option."""
    by = {v["short"]: v for v in versions}
    head = {o["lane"]: by[o["head"]] for o in options}
    main, court, storey = head[0], head[1], head[2]
    took_from = next(v for v in versions if v["lane"] == 2 and ("pergola" in v["message"] or "פרגולה" in v["message"]))
    t0 = max(datetime.fromisoformat(v["date"]) for v in versions)
    en = spec is EN
    took_id, comb_id = sid(spec["project"] + "took"), sid(spec["project"] + "combined")
    took = {"id": took_id, "short": took_id[:7],
            "message": (f'Took "{took_from["message"]}" from option "{spec["options"][2]}"' if en else
                        f'נלקח "{took_from["message"]}" מהחלופה "{spec["options"][2]}"'),
            "date": (t0 + timedelta(hours=3)).isoformat(), "author": spec["author"], "lane": 0,
            "parents": [main["short"]], "heads": [], "approvals": [], "automatic": False, "thinned": False,
            "added": [], "changed": [spec["files"][4]], "deleted": [], "pictures": []}
    comb = {"id": comb_id, "short": comb_id[:7],
            "message": (f'Combined option "{spec["options"][1]}" into "{spec["options"][0]}"' if en else
                        f'שולבה החלופה "{spec["options"][1]}" בחלופה "{spec["options"][0]}"'),
            "date": (t0 + timedelta(hours=5)).isoformat(), "author": spec["author"], "lane": 0,
            "parents": [took["short"], court["short"]], "heads": [spec["options"][0]], "approvals": [],
            "automatic": False, "thinned": False, "added": [], "changed": [spec["files"][0], spec["files"][4]],
            "deleted": [], "pictures": [{"file": spec["files"][0], "app": "autocad", "width": 240, "height": 160}]}
    main["heads"] = [h for h in main["heads"] if h != spec["options"][0]]
    options[0]["head"] = comb["short"]
    versions[:0] = [comb, took]
    by = {v["short"]: v for v in versions}
    reach, todo = set(), [comb["short"]]
    while todo:
        s = todo.pop()
        if s in reach or s not in by:
            continue
        reach.add(s)
        todo += by[s]["parents"]
    for v in versions:
        v["combined_from"] = None
        v["included"] = v["short"] in reach
    comb["combined_from"] = {"option": spec["options"][1], "lane": 1, "version": court["short"]}
    for o in options:
        o["included"] = o["head"] in reach
    assert storey["short"] not in reach and court["short"] in reach


def payload(spec, versions, options, approvals, limit, files_now):
    shown = versions[:limit]
    return {
        "project": spec["project"], "root": spec["root"], "option": spec["options"][0],
        "uncommitted": files_now, "options": options, "approvals": approvals,
        "versions": shown, "more": len(versions) > limit,
        "storage": {"history_bytes": 48_300_000, "versions": len(versions)},
    }


# ------------------------------------------------------------------ Phase 6a: git-like options, merge requests
MERGE_TEXT = {
    "en": {"project": "Herzliya Villa", "root": "/Users/noa/Projects/Herzliya Villa", "author": "Noa Levi",
           "a": ["Site survey and existing walls", "Ground floor layout", "Kitchen opened to the garden",
                 "Stairs moved to the north wall", "Window schedule", None, "Permit sheets updated"],
           "p": ["Pool outline", "Pool deck and steps", "Pool fence"],
           "g": ["Garden paths", "Olive tree and lawn", "Garden pergola"],
           "q": ["Pool next to the lawn", None, "Shade over the pool deck"],
           "r": ["Green roof study", "Roof planting"],
           "approval": ("Client approved concept", "Signed at the site meeting"),
           "m3": "Try the green roof on main"},
    "he": {"project": "וילה בהרצליה", "root": "/Users/noam/פרויקטים/וילה הרצליה", "author": "נועם אשכנזי",
           "a": ["מדידה וקירות קיימים", "תוכנית קומת קרקע", "מטבח פתוח לגינה", "מדרגות הועברו לקיר הצפוני",
                 "רשימת חלונות", None, "עדכון גיליונות להיתר"],
           "p": ["קו מתאר לבריכה", "דק ומדרגות לבריכה", "גדר לבריכה"],
           "g": ["שבילים בגינה", "עץ זית ומדשאה", "פרגולה בגינה"],
           "q": ["הבריכה ליד המדשאה", None, "הצללה מעל דק הבריכה"],
           "r": ["בדיקת גג ירוק", "שתילה על הגג"],
           "approval": ("הלקוחות אישרו את הקונספט", "נחתם בפגישה באתר"),
           "m3": "לנסות את הגג הירוק בראשי"},
}
M_OPTS = ["main", "בריכה", "בריכה + גינה", "גג ירוק", "גינה"]  # lane order: current first, then by name
M_FILES = ["plans/site.dxf", "model/house.3dm", "sheets/permit.pdf"]


def merge_sample(lang: str):
    """-> (timeline payload, {id: view}). Dates count back from END."""
    T = MERGE_TEXT[lang]
    L = {name: i for i, name in enumerate(M_OPTS)}
    rows = []  # key, lane name, message, parents, days ago, extra

    def v(key, opt, msg, parents, days, **kw):
        rows.append(dict(key=key, opt=opt, msg=msg, parents=parents, days=days, **kw))
    a, pp, g, q, r = T["a"], T["p"], T["g"], T["q"], T["r"]
    v("a1", "main", a[0], [], 21); v("a2", "main", a[1], ["a1"], 19); v("a3", "main", a[2], ["a2"], 16)
    v("r1", "גג ירוק", r[0], ["a3"], 15); v("p1", "בריכה", pp[0], ["a3"], 14.5)
    v("a4", "main", a[3], ["a3"], 13, approval=True); v("r2", "גג ירוק", r[1], ["r1"], 12.6)
    v("p2", "בריכה", pp[1], ["p1"], 11.5); v("g1", "גינה", g[0], ["a4"], 10.5)
    v("q1", "בריכה + גינה", q[0], ["p2"], 9.4); v("x1", "main", "Before Claude's changes", ["a4"], 8.3, auto=True)
    v("a5", "main", a[4], ["x1"], 8); v("p3", "בריכה", pp[2], ["p2"], 7); v("g2", "גינה", g[1], ["g1"], 6)
    v("a6", "main", f'Merge request m1: "בריכה" into "main"', ["a5", "p3"], 5, request="m1")
    v("q2", "בריכה + גינה", f'Combined option "גינה" into "בריכה + גינה"', ["q1", "g2"], 4)
    v("q3", "בריכה + גינה", q[2], ["q2"], 3); v("a7", "main", a[6], ["a6"], 2); v("g3", "גינה", g[2], ["g2"], 0.4)
    ids = {x["key"]: sid(T["project"] + x["key"]) for x in rows}
    sh = {k: i[:7] for k, i in ids.items()}
    by = {x["key"]: x for x in rows}
    heads = {}
    for x in rows:
        heads[x["opt"]] = x["key"]

    def reach(k):
        out, todo = set(), [k]
        while todo:
            c = todo.pop()
            if c not in out:
                out.add(c); todo += by[c]["parents"]
        return out
    main_set = reach(heads["main"])
    rnd = random.Random(61)
    versions = []
    for x in sorted(rows, key=lambda x: x["days"]):
        date = END - timedelta(days=x["days"])
        ch = [] if x["parents"] else []
        added = M_FILES[:2] if not x["parents"] else []
        changed = [] if not x["parents"] else sorted(rnd.sample(M_FILES[:2], rnd.randint(1, 2)))
        pics = [] if x.get("auto") else [{"file": f, "app": "rhino" if f.endswith(".3dm") else "autocad", "width": 240, "height": 160}
                                         for f in (changed or added) if f.endswith((".dxf", ".3dm"))][:2]
        two = len(x["parents"]) > 1
        cf = {"option": by[x["parents"][1]]["opt"], "lane": L[by[x["parents"][1]]["opt"]], "version": sh[x["parents"][1]]} if two else None
        versions.append({
            "id": ids[x["key"]], "short": sh[x["key"]], "message": x["msg"], "date": date.isoformat(),
            "author": "Claude (automatic)" if x.get("auto") else T["author"], "lane": L[x["opt"]],
            "parents": [sh[p] for p in x["parents"]], "heads": [o for o, k in heads.items() if k == x["key"]],
            "combined_from": cf, "included": x["key"] in main_set,
            "approvals": [T["approval"][0]] if x.get("approval") else [], "automatic": bool(x.get("auto")),
            "thinned": False, "added": added, "changed": changed, "deleted": [], "pictures": pics,
            "request": x.get("request")})
    options = []
    for o in M_OPTS:
        s_ = reach(heads[o])
        options.append({"name": o, "head": sh[heads[o]], "current": o == "main", "lane": L[o],
                        "included": heads[o] in main_set,
                        "ahead": 0 if o == "main" else len(s_ - main_set),
                        "behind": 0 if o == "main" else len(main_set - s_),
                        "merged_into": None if o == "main" else ("main" if s_ <= main_set else None),
                        "archived": o == "גג ירוק", "requests": ["m2"] if o == "גינה" else []})
    vd = {x["short"]: x for x in versions}
    mini = lambda k: {kk: vd[sh[k]][kk] for kk in ("short", "message", "date", "author")}
    created = lambda days: (END - timedelta(days=days)).isoformat()
    ok = lambda key, text: {"key": key, "ok": True, "text": text}
    no = lambda key, text: {"key": key, "ok": False, "text": text}
    overlap = {"key": "overlap:plans/site.dxf#4F2A|9C11", "file": "plans/site.dxf",
               "ours": {"id": "4F2A", "type": "polyline", "layer": "POOL", "name": ""},
               "theirs": {"id": "9C11", "type": "hatch", "layer": "GARDEN", "name": ""},
               "description": 'Polyline on POOL (this option) overlaps hatch on GARDEN (option "גינה").'}
    conflict = {"key": "model/house.3dm#c1", "file": "model/house.3dm", "level": "object",
                "description": "Polysurface on TERRACE: moved in this option, changed in the other.",
                "options": ["ours", "theirs"], "note": None, "what": "object", "ours": "moved", "theirs": "changed", "type": "polysurface",
                "layer": "TERRACE", "name": "Terrace steps"}
    fconf = {"key": "sheets/permit.pdf", "file": "sheets/permit.pdf", "level": "file", "options": ["ours", "theirs", "both"],
             "description": "sheets/permit.pdf: changed in this option, changed in the other option.", "note": None}
    views = {
        "m2": {"id": "m2", "title": 'Merge "גינה" into "main"', "from": "גינה", "into": "main", "state": "open",
               "created": created(0.3), "author": T["author"], "merged_version": None, "closed": None,
               "choices": {}, "acknowledged": [],
               "versions": {"from": [mini(k) for k in ("g3", "g2", "g1")], "into": [mini(k) for k in ("a7", "a6", "p3", "p2", "p1", "a5")]},
               "plan": {"token": "5be0c9a1f2d3", "mode": "option", "into": "main",
                        "from": {"name": "גינה", "version": sh["g3"], "message": g[2]}, "base": sh["a4"], "already_included": False,
                        "take": ["sheets/garden-planting.pdf"], "merged": [{"file": "plans/site.dxf", "applied": 7, "layers": []}],
                        "conflicts": [conflict, fconf],
                        "summary": ['Combining option "גינה" into "main": 1 file comes in, 1 drawing combined object by object, 2 things to decide.']},
               "plan_note": None, "overlaps": [overlap],
               "checks": [ok("on_target", "You're on option 'main'."),
                          no("conflicts", "2 things both options changed need a decision."),
                          no("overlaps", "1 overlap in the plan needs a look."),
                          ok("open_documents", "No project drawing is open with unsaved changes.")],
               "can_merge": False, "needs": ["Decide the 2 things both options changed.", "Look at the 1 overlap in the plan."]},
        "m1": {"id": "m1", "title": 'Merge "בריכה" into "main"', "from": "בריכה", "into": "main", "state": "merged",
               "created": created(5.4), "author": T["author"], "merged_version": sh["a6"], "closed": None,
               "choices": {}, "acknowledged": [], "versions": {"from": [], "into": []}, "plan": None, "plan_note": None,
               "overlaps": [], "checks": [], "can_merge": False, "needs": []},
        "m3": {"id": "m3", "title": T["m3"], "from": "גג ירוק", "into": "main", "state": "closed",
               "created": created(11), "author": T["author"], "merged_version": None, "closed": created(10),
               "choices": {}, "acknowledged": [], "versions": {"from": [], "into": []}, "plan": None, "plan_note": None,
               "overlaps": [], "checks": [], "can_merge": False, "needs": []},
    }
    reqs = [{k: views[i][k] for k in ("id", "title", "from", "into", "state", "created", "merged_version")} for i in ("m3", "m2", "m1")]
    reqs.sort(key=lambda x: x["created"], reverse=True)
    versions.sort(key=lambda x: x["date"], reverse=True)
    payload = {"project": T["project"], "root": T["root"], "option": "main",
               "uncommitted": {"added": [], "changed": ["model/house.3dm"], "deleted": []},
               "options": options, "approvals": [{"name": T["approval"][0], "version": sh["a4"], "message": T["approval"][1]}],
               "versions": versions, "more": False, "requests": reqs,
               "storage": {"history_bytes": 21_400_000, "versions": len(versions)}}
    return payload, views


def main():
    pics = {}
    for spec, name in ((EN, "sample"), (HE, "sample_he")):
        versions, options, approvals, raw = build(spec)
        now = {"added": [], "changed": [spec["files"][0], spec["files"][2], spec["files"][4]], "deleted": []}
        # a version on a deleted option that an approval still reaches: lane = len(options), no options entry
        base = next(x for x in versions if x["lane"] == 0 and x["message"].startswith(("Structural", "תיאום")))
        when = datetime.fromisoformat(base["date"]) + timedelta(hours=5)
        orphan_id = sid(spec["project"] + "orphan")
        versions.append({
            "id": orphan_id, "short": orphan_id[:7],
            "message": "Glass pavilion study" if spec is EN else "בדיקת ביתן זכוכית",
            "date": when.isoformat(), "author": spec["author"], "lane": len(options),
            "parents": [base["short"]], "heads": [], "automatic": False, "thinned": False,
            "approvals": ["Pavilion kept for later" if spec is EN else "ביתן לשמירה"],
            "added": ["model/pavilion.3dm"], "changed": [], "deleted": [], "pictures": [],
        })
        approvals.append({"name": versions[-1]["approvals"][0], "version": orphan_id[:7], "message": ""})
        versions.sort(key=lambda x: x["date"], reverse=True)
        approvals.sort(key=lambda a: next(x["date"] for x in versions if x["short"] == a["version"]), reverse=True)
        combine(spec, versions, options)
        if name == "sample":
            (HERE / "sample.json").write_text(json.dumps(payload(spec, versions, options, approvals, 25, now),
                                                         ensure_ascii=False, indent=1), encoding="utf-8")
            (HERE / "sample_full.json").write_text(json.dumps(payload(spec, versions, options, approvals, 60, now),
                                                              ensure_ascii=False, indent=1), encoding="utf-8")
        else:
            (HERE / "sample_he.json").write_text(json.dumps(payload(spec, versions, options, approvals, 60, now),
                                                            ensure_ascii=False, indent=1), encoding="utf-8")
        for v in versions:
            for k, p in enumerate(v["pictures"]):
                seed = int(v["id"][:6], 16) // 7 if k == 0 else int(v["id"][:6], 16)
                variant = "section" if "section" in p["file"] or "חתך" in p["file"] else "plan"
                pics[f'{v["short"]}|{p["file"]}'] = base64.b64encode(plan(seed, variant=variant)).decode()
    views = {}
    for lang, name in (("en", "sample_merge"), ("he", "sample_merge_he")):
        data, views[lang] = merge_sample(lang)
        (HERE / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        for v in data["versions"]:
            for k, p in enumerate(v["pictures"]):
                pics[f'{v["short"]}|{p["file"]}'] = base64.b64encode(plan(int(v["id"][:6], 16) // (7 if k == 0 else 1))).decode()
    (HERE / "requests_merge.json").write_text(json.dumps(views, ensure_ascii=False, indent=1), encoding="utf-8")
    (HERE / "pictures.json").write_text(json.dumps(pics), encoding="utf-8")
    cmp = {"plan": compare_plan(), "massing": compare_massing(), "pix": compare_pix()}
    (HERE / "compare_pictures.json").write_text(json.dumps({k: base64.b64encode(v).decode() for k, v in cmp.items()}),
                                                encoding="utf-8")
    empty = {"project": "New library extension", "root": "/Users/noa/Projects/Library", "option": "Main scheme",
             "uncommitted": {"added": ["plans/site.dwg"], "changed": [], "deleted": []},
             "options": [{"name": "Main scheme", "head": None, "current": True, "lane": 0}],
             "approvals": [], "versions": [], "more": False, "storage": {"history_bytes": 0, "versions": 0}}
    (HERE / "empty.json").write_text(json.dumps(empty, indent=1), encoding="utf-8")
    print("pictures:", len(pics), "bytes:", (HERE / "pictures.json").stat().st_size)


if __name__ == "__main__":
    main()
