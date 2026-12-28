"""The front page: one look at what is new, and what the managers think.

Everything here is read from the library as it stands. The page is rendered
once per build on the published site, so nothing on it depends on a browser
fetching data.
"""
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

import config
import db

# The same grouping the Manager views sector grid uses (views_page/index.html,
# SECTOR_MAP), so "Banks" on the front page means what it means there. Summaries
# name sectors in their own words - "Private banks", "Banks / BFSI" - and this
# folds them into one row each.
SECTORS = [
    ("banks", "Banks", r"\bbank|\blender", None, None),
    ("nbfc", "NBFCs & microfinance", r"nbfc|microfinance|housing finance", None, None),
    ("capmkt", "Capital markets & AMCs",
     r"capital market|\bamcs?\b|brok(?:ing|erage)|wealth manag|financiali[sz]ation", None, None),
    ("fin", "Financials (broad)", r"financ|insurance", None, {"banks", "nbfc", "capmkt", "platforms"}),
    ("it", "IT services", r"\bit\b|software|information tech", None, None),
    ("platforms", "Platforms & fintech",
     r"platform|internet|consumer tech|fintech|new-age|food delivery|e-?commerce", None, None),
    ("fmcg", "FMCG & staples", r"fmcg|staples|consumer defensive|beverage", None, None),
    ("consumption", "Consumption", r"consum|discretionary|durable|retail|paint|hotel|leisure",
     r"consumer tech|consumer defensive", None),
    ("autos", "Autos & EVs", r"\bauto|\bevs?\b|vehicle|two-wheeler|\bcars?\b", None, None),
    ("mfg", "Manufacturing & cap goods",
     r"manufactur|capital goods|capex|engineering|forging|casting|industrial|picks-and-shovels|"
     r"import substitution", None, None),
    ("power", "Power & utilities", r"power|t&d|transformer|transmission|\bgrid|thermal|utilit", None, None),
    ("renew", "Renewables", r"renewable|solar|energy transition|\bwind\b|battery", None, None),
    ("oil", "Oil, gas & energy", r"\boil\b|\bgas\b|refin|petro|\blng\b|\bcgd\b|\benergy\b",
     None, {"renew", "power"}),
    ("pharma", "Healthcare & pharma", r"pharma|health|hospital|glp|generic|diagnostic", None, None),
    ("chem", "Chemicals & CDMO", r"chemical|cdmo", None, None),
    ("elec", "Electronics & EMS", r"electronic|\bems\b|semiconductor", None, None),
    ("dc", "AI & data centres", r"\bai\b|data cent|hyperscal", None, None),
    ("defence", "Defence", r"defen[cs]e|aerospace", None, None),
    ("metals", "Metals & materials", r"metal|steel|mining|alumin|cement|building material", None, None),
    ("realty", "Real estate", r"real estate|realty|reit|\bhousing\b", r"housing finance", None),
    ("telecom", "Telecom", r"telecom|tower", None, None),
]
_COMPILED = [(sid, name, re.compile(rx), re.compile(no) if no else None, unless)
             for sid, name, rx, no, unless in SECTORS]
NAMES = {sid: name for sid, name, *_ in SECTORS}

# The shelves the front page draws on: what we hold and who we learn from.
SHELVES = ["active", "inactive", "knowledge"]


def map_sector(label):
    """The sector rows a free-text sector name belongs to."""
    l = (label or "").lower()
    hit = {sid for sid, _n, rx, no, _u in _COMPILED if rx.search(l) and not (no and no.search(l))}
    for sid, _n, _rx, _no, unless in _COMPILED:
        if unless and sid in hit and unless & hit:
            hit.discard(sid)
    return [sid for sid, *_ in _COMPILED if sid in hit]


def _view(v):
    v = (v or "").lower()
    if v.startswith(("pos", "bull", "overweight", "constructive", "like", "favour", "favor")):
        return "pos"
    if v.startswith(("neg", "bear", "underweight", "cautious", "avoid", "sell")):
        return "neg"
    return "neu"


def _since(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def _summaries(days):
    """Finished summaries of videos published in the last `days`."""
    conn = db.connect()
    rows = conn.execute(
        "SELECT v.item_id, v.payload, v.stance, v.manager, v.headline, "
        "       i.title, i.published_at, f.name AS fund_name, f.house "
        "FROM video_summaries v JOIN items i ON i.id = v.item_id "
        "JOIN funds f ON f.id = i.fund_id "
        "WHERE v.status = 'done' AND COALESCE(i.published_at, i.fetched_at) >= ? "
        "ORDER BY i.published_at DESC", (_since(days),)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def mood(days=45):
    """How the managers read the Indian market: constructive / neutral / cautious."""
    c = Counter()
    for s in _summaries(days):
        st = (s["stance"] or "").lower()
        c[st if st in ("constructive", "neutral", "cautious") else "neutral"] += 1
    total = sum(c.values())
    parts = []
    for key, label in (("constructive", "Constructive"), ("neutral", "Neutral"),
                       ("cautious", "Cautious")):
        n = c.get(key, 0)
        parts.append({"key": key, "label": label, "n": n,
                      "pct": round(100 * n / total) if total else 0})
    return {"total": total, "parts": parts, "days": days}


def sector_pulse(days=60, top=9):
    """Sectors the managers talked about most, and which way they leaned."""
    rows = defaultdict(lambda: {"pos": 0, "neg": 0, "neu": 0, "who": set()})
    for s in _summaries(days):
        try:
            payload = json.loads(s["payload"] or "{}")
        except ValueError:
            continue
        who = s["manager"] or s["house"] or s["fund_name"]
        seen = set()
        for sec in payload.get("sectors") or []:
            for sid in map_sector(sec.get("sector")):
                if sid in seen:      # one vote per video per sector
                    continue
                seen.add(sid)
                rows[sid][_view(sec.get("view"))] += 1
                rows[sid]["who"].add(who)
    out = []
    for sid, r in rows.items():
        n = r["pos"] + r["neg"] + r["neu"]
        out.append({"id": sid, "name": NAMES[sid], "n": n, "pos": r["pos"],
                    "neg": r["neg"], "neu": r["neu"], "net": r["pos"] - r["neg"],
                    "who": sorted(r["who"])})
    out.sort(key=lambda r: (-r["n"], -r["net"], r["name"]))
    out = out[:top]
    peak = max((r["n"] for r in out), default=1)
    for r in out:
        r["w_pos"] = round(100 * r["pos"] / peak)
        r["w_neu"] = round(100 * r["neu"] / peak)
        r["w_neg"] = round(100 * r["neg"] / peak)
    return out


def latest_videos(n=8):
    """The newest manager videos, as the shelves would show them."""
    return db.query_items(kind=["video", "podcast"], include_promo=False,
                          min_duration=config.MIN_VIDEO_SECONDS,
                          english_only=config.ENGLISH_ONLY,
                          manager_only=config.MANAGER_ONLY,
                          bucket=SHELVES, limit=n)


def counts():
    """The numbers across the top of the page."""
    conn = db.connect()
    week = _since(7)
    q = conn.execute
    recent = [r for r in db.query_items(kind=["video", "podcast"], include_promo=False,
                                        min_duration=config.MIN_VIDEO_SECONDS,
                                        english_only=config.ENGLISH_ONLY,
                                        manager_only=config.MANAGER_ONLY,
                                        bucket=SHELVES, limit=400)
              if (r["published_at"] or "") >= week]
    out = {
        "videos_week": len(recent),
        "summaries": q("SELECT COUNT(*) FROM video_summaries WHERE status='done'").fetchone()[0],
        "managers": q("SELECT COUNT(*) FROM funds WHERE active=1 AND bucket IN "
                      "('active','inactive','knowledge')").fetchone()[0],
        "houses": q("SELECT COUNT(DISTINCT COALESCE(NULLIF(house,''), name)) FROM funds "
                    "WHERE active=1 AND bucket IN ('active','inactive','knowledge','reading')"
                    ).fetchone()[0],
    }
    conn.close()
    return out


def reads_preview(limit=6):
    """This week's reading list if it has started, else last week's."""
    import reading
    eds = reading.editions()
    if not eds:
        return None
    weeks = sorted(eds, reverse=True)
    cur = reading.this_week()
    # A week that has only just begun has one or two pieces; until it has a
    # handful, last week's full list is the more useful thing to show.
    n_cur = sum(len(v) for v in eds.get(cur, {}).values())
    monday = cur if n_cur >= 4 else reading.default_week(weeks)
    ed = eds.get(monday) or {"letters": [], "articles": [], "factsheets": []}
    picks = (ed["letters"] + ed["articles"])[:limit]
    return {"monday": monday, "label": reading.label(monday), "is_current": monday == cur,
            "items": picks, "n_letters": len(ed["letters"]), "n_articles": len(ed["articles"]),
            "n_pdf": sum(1 for r in ed["letters"] + ed["articles"] if r.get("is_pdf"))}
