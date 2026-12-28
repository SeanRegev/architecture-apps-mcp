"""Generate sample timeline data for the preview host (no dependencies).

Writes, next to this file:
  sample.json      English project, 3 options, newest 25 of 31 versions (more: true)
  sample_full.json the same project with all 31 versions (what "Load older" returns)
  sample_he.json   a Hebrew project (Hebrew option names and messages)
  empty.json       a project with no versions yet
  pictures.json    {"<short>|<file>": base64 PNG}: small generated plan drawings
The data follows the contract in server/src/arch_apps_mcp/versions/timeline.py.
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
    "root": "/Users/noa/פרויקטים/בית כהן",
    "options": ["ראשי", "חצר פנימית", "קומה נוספת"],
    "author": "נועה לוי",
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


def payload(spec, versions, options, approvals, limit, files_now):
    shown = versions[:limit]
    return {
        "project": spec["project"], "root": spec["root"], "option": spec["options"][0],
        "uncommitted": files_now, "options": options, "approvals": approvals,
        "versions": shown, "more": len(versions) > limit,
        "storage": {"history_bytes": 48_300_000, "versions": len(versions)},
    }


def main():
    pics = {}
    for spec, name in ((EN, "sample"), (HE, "sample_he")):
        versions, options, approvals, raw = build(spec)
        now = {"added": [], "changed": [spec["files"][0], spec["files"][2]], "deleted": []}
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
    (HERE / "pictures.json").write_text(json.dumps(pics), encoding="utf-8")
    empty = {"project": "New library extension", "root": "/Users/noa/Projects/Library", "option": "Main scheme",
             "uncommitted": {"added": ["plans/site.dwg"], "changed": [], "deleted": []},
             "options": [{"name": "Main scheme", "head": None, "current": True, "lane": 0}],
             "approvals": [], "versions": [], "more": False, "storage": {"history_bytes": 0, "versions": 0}}
    (HERE / "empty.json").write_text(json.dumps(empty, indent=1), encoding="utf-8")
    print("pictures:", len(pics), "bytes:", (HERE / "pictures.json").stat().st_size)


if __name__ == "__main__":
    main()
