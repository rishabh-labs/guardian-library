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
    # Filled from sources verified one by one; see the --check output.
}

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
