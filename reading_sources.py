"""What goes into the Weekly reads, and where it comes from.

The team presents one thing a day that upgraded its understanding of Indian
equity markets. This is the reading list for that: market letters and
outlooks from Indian mutual fund and PMS houses first, and a short list of
writers good enough to sit beside them. Not daily news.

LETTERS  fund houses -> their letter/outlook sources, the same shapes as
         newsletter_sources.py: (kind, url, label[, include_re, exclude_re,
         one_per_period]). A house we already track as a fund gets the source
         on that fund; any other house gets a fund row of its own in the
         'reading' bucket, which is no shelf - it exists only to hold sources.
FEEDS    writers and publishers -> (feed url, label, include_re, exclude_re).
         Their pieces arrive as 'article' items, kept to a teaser and a link.

Every entry here was fetched and read before it was added: a source that
returns nothing does not belong on the list.

This runs in the daily GitHub Action before collection, so editing this file
and pushing is all it takes to add or drop a source.

    python reading_sources.py            # apply to the database
    python reading_sources.py --check    # fetch each source and report
"""
import argparse
import sys

READING_BUCKET = "reading"

LETTERS = {
    # Each checked against the live site on 28 Dec 2026 with the real
    # collectors. PDFs wherever the house publishes one - the team downloads,
    # marks up and presents them. Houses that could not be read (HDFC, Kotak,
    # SBI CIO desk, Mirae, UTI, PPFAS, Carnelian ...) are left out on purpose.
    "Canara Robeco": [
        ("page_pdfs", "https://www.canararobeco.com/documents/news-insights/market-outlook/",
         "Canara Robeco market outlook", r"Outlook", r"Debt|Fixed", 1)],
    "Nippon India": [
        ("newsletter_pattern",
         "https://mf.nipponindiaim.com/LearnAndInvest/WhatsNew/Equity-Market-Outlook-{mon}-{yyyy}.pdf",
         "Nippon India equity market outlook")],
    "Tata": [
        ("page_pdfs", "https://www.tatamutualfund.com/expert-speak/equity-house-view",
         "Tata MF equity house view", r"Equity(%20|\s|_|-)View", "", 1)],
    "360 ONE": [
        ("page_pdfs", "https://www.360.one/asset/perspective/",
         "360 ONE Panorama", r"Panorama|Straight_to_8", "")],
    "Buoyant": [
        ("wp_media", "https://www.buoyantcap.com", "Buoyant CIO webinar summary",
         r"Webinar", "", 1)],
    "DSP": [
        ("page_pdfs_rel",
         "https://www.dspim.com/insights-and-downloads/literature-and-insights/market-insights/netra",
         "DSP Netra", r"netra", "", 1)],
    "Old Bridge": [
        ("page_pdfs_rel", "https://www.oldbridgemf.com/insights.html",
         "Old Bridge newsletter", r"Newsletter|Compass|Times", "")],
    "Ambit": [
        ("listing_then_pdf", "https://www.ambit.co/newsletter/", "Ambit newsletter",
         "", r"Disclaimer|Disclosure")],
    "Abakkus": [
        ("listing_then_pdf", "https://insights.abakkusinvest.com/tag/wwas-library/rss/",
         "Abakkus - What We Are Seeing", r"WWAS", "")],
    "Aditya Birla Sun Life": [
        ("pattern_get",
         "https://mutualfund.adityabirlacapital.com/-/media/knowledgecenter/pdf/market-outlook---{month}-{yyyy}.pdf",
         "ABSL market outlook")],
    "ICICI Prudential": [
        ("pattern_get",
         "https://www.icicipruamc.com/blob/knowledgecentre/general-material/market-outlook/monthly/"
         "Equity%20Market%20Outlook%20for%20{Mon}%20{yyyy}.pdf",
         "ICICI Pru equity market outlook")],
    "Axis": [
        ("pattern_get", "https://www.axismf.com/efactsheet/{Mon}-{yyyy}/Innerpage/equity-market.html",
         "Axis MF equity market commentary")],
    "2Point2 Capital": [
        ("rss", "https://2point2capital.com/blog/index.php/feed/", "2Point2 Capital letters")],
}

# One-off pieces with no month in their address, added once by hand.
# (house, title, url, published) - published is the month it came out.
MANUAL = [
    ("Motilal Oswal", "Motilal Oswal 31st Annual Wealth Creation Study",
     "https://www.motilaloswal.com/content/dam/mofsl-website-adobe/investor-relations/"
     "wealth-creation/wc31.pdf", "2026-12-01T00:00:00+00:00"),
]

# Fixes to sources that were already in the library, found while checking.
#   (url, change): change is "disable" or {"include_re": ...}
REPAIRS = [
    # Buoyant renamed its factsheet "Buoyant-Sep26-PMS.pdf" from Sep 2026.
    ("https://www.buoyantcap.com/our-factsheets/?bcembed=1",
     {"include_re": r"Buoyant-\w+\d\d-PMS\.pdf|[Ff]actsheet", "exclude_re": r"Offshore|Flyer|AIF"}),
    ("https://www.buoyantcap.com",
     {"include_re": r"Buoyant-\w+\d\d-PMS\.pdf|[Ff]actsheet", "exclude_re": r"Offshore|Flyer|AIF"}),
    # Replaced by the entries above: the old addresses no longer give letters.
    ("https://www.oldbridgecapital.com/newsletter", "disable"),
    ("https://www.ambit.co", "disable"),
    # 403 on every page, every day.
    ("https://www.hdfcfund.com/learn/macros-markets-more/market-review", "disable"),
    ("https://www.hdfcfund.com/learn/macros-markets-more/market-review?utm_source=chatgpt.com", "disable"),
    # Nothing comes back from these even over six months (checked 28 Dec 2026):
    # SBI's CIO desk loads from a script, Fident's insights page has no letters.
    ("https://www.sbimf.com/cio-desk", "disable"),
    ("https://fident.in/insights/", "disable"),
    ("https://fident.in", "disable"),
    # Abakkus stopped its "Market Outlook" in Aug 2026; WWAS replaces it.
    ("https://insights.abakkusinvest.com/", "disable"),
    # Buoyant's Sep-Nov factsheets and Oct webinar summary were missed under
    # the old filename rule; reach back once to collect them.
    ("https://www.buoyantcap.com/our-factsheets/?bcembed=1", "backfill"),
    ("https://www.buoyantcap.com", "backfill"),
    # A duplicate of the LIC source, with a tracking tag on the address.
    ("https://www.licmf.com/insights/market-update?utm_source=chatgpt.com", "disable"),
]

FEEDS = {
    "Value Research": (
        "https://www.valueresearchonline.com/rss/", "Value Research",
        "",
        # Their feed carries the AMCs' scheme notices alongside the analysis.
        r"(?i)income distribution|\bIDCW\b|\bNFO\b|record date|notice|"
        r"change in (fund manager|exit load|benchmark)|merger of|addendum"),
    "Deepak Shenoy (Capitalmind)": (
        "https://deepakshenoy.substack.com/feed", "Deepak Shenoy", "", ""),
    "Safal Niveshak": (
        "https://www.safalniveshak.com/feed/", "Safal Niveshak", "", ""),
    "Zerodha Daily Brief": (
        "https://thedailybrief.zerodha.com/feed", "The Daily Brief", "",
        r"(?i)meet the writer|we're hiring|announcement"),
}


def _fund_for(house, funds_by_house, kind_label):
    """The fund row that carries this house's reading sources."""
    import db
    if house in funds_by_house:
        return funds_by_house[house]
    return db.upsert_fund(f"{house} ({kind_label})", house=house,
                          category="Weekly reads", bucket=READING_BUCKET)


def _repair(db):
    conn = db.connect()
    with conn:
        for url, change in REPAIRS:
            # Buoyant's wp_media source shares its address with the new webinar
            # entry; only the factsheet one (include [Ff]actsheet) is repaired.
            if change == "disable":
                conn.execute("UPDATE sources SET enabled = 0 WHERE value = ?", (url,))
            elif change == "backfill":
                # Forget the last poll, so the next one reaches back six months.
                # Only while the source has nothing from Sep 2026 on: once the
                # backfill has landed, this does nothing.
                conn.execute(
                    "UPDATE sources SET last_checked = NULL WHERE value = ? AND enabled = 1 "
                    "AND NOT EXISTS (SELECT 1 FROM items i WHERE i.source_id = sources.id "
                    "AND i.published_at >= '2026-09-01')", (url,))
            else:
                conn.execute("UPDATE sources SET include_re = ?, exclude_re = ? "
                             "WHERE value = ? AND include_re LIKE '%actsheet%'",
                             (change["include_re"], change["exclude_re"], url))
    conn.close()


def apply():
    sys.path.insert(0, ".")
    import db
    db.init()
    funds_by_house = {}
    for f in db.list_funds():
        if f["bucket"] != READING_BUCKET:
            funds_by_house.setdefault(f["house"] or f["name"], f["id"])
    n = 0
    for house, entries in LETTERS.items():
        fid = _fund_for(house, funds_by_house, "letters")
        for e in entries:
            db.add_source(fid, e[0], e[1], e[2],
                          e[3] if len(e) > 3 else "",
                          e[4] if len(e) > 4 else "",
                          e[5] if len(e) > 5 else 0)
            n += 1
    _repair(db)
    for house, title, url, published in MANUAL:
        fid = _fund_for(house, funds_by_house, "letters")
        db.insert_items([{"fund_id": fid, "source_id": None, "kind": "document",
                          "title": title, "url": url, "canonical_url": url,
                          "thumbnail": "", "author": house, "summary": "",
                          "published_at": published}])
    for name, (url, label, inc, exc) in FEEDS.items():
        fid = db.upsert_fund(name, house=name, category="Weekly reads",
                             bucket=READING_BUCKET)
        db.add_source(fid, "reading_feed", url, label, inc, exc, 0)
        n += 1
    print(f"weekly reads: {n} source(s) in place "
          f"({len(LETTERS)} fund houses, {len(FEEDS)} writers)")


def check():
    sys.path.insert(0, ".")
    from collectors import REGISTRY
    rows = [(h, e[0], e[1], e[2], e[3] if len(e) > 3 else "",
             e[4] if len(e) > 4 else "", e[5] if len(e) > 5 else 0)
            for h, es in LETTERS.items() for e in es]
    rows += [(n, "reading_feed", u, l, i, x, 0) for n, (u, l, i, x) in FEEDS.items()]
    for house, kind, url, label, inc, exc, one in rows:
        src = {"fund_id": 0, "id": 0, "value": url, "label": label,
               "last_checked": None, "include_re": inc, "exclude_re": exc,
               "one_per_period": one, "kind": kind}
        try:
            got = REGISTRY[kind][0](src)
        except Exception as exc_:
            print(f"  FAIL  {house[:30]:32} {type(exc_).__name__}: {str(exc_)[:50]}")
            continue
        newest = max((i.get("published_at") or "" for i in got), default="")
        print(f"  {'OK  ' if got else 'NONE'}  {house[:30]:32} {len(got):>3} items, "
              f"newest {newest[:10] or '?'}  {got[0]['title'][:40] if got else ''}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    check() if args.check else apply()
