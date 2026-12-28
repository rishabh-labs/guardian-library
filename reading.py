"""The Weekly reads: everything worth reading, filed into weekly editions.

An edition is a Monday-to-Sunday week (India time). An essay goes into the week
it was published. A fund letter goes into the week it reached the library,
because its date is usually just the month - a December letter stamped
"1 Dec" but released on the 6th belongs with the week it turned up.
The exception is a back catalogue: when a new source is added, its last six
months arrive on one day, and filing all of that under this week would bury
the week's real reading. A letter that arrives more than three weeks after
its own date goes to the week of that date instead.
"""
from datetime import date, datetime, timedelta, timezone

import config
import db

IST = timezone(timedelta(hours=5, minutes=30))
# The first edition. The Weekly reads start here and run forward: the user
# asked for no back catalogue, only last week and every week after it. Older
# letters stay where they always were, on the Newsletters tab.
FIRST_EDITION = date(2026, 12, 21)
LATE_AFTER = timedelta(days=21)
LATE_MONTH_ONLY = timedelta(days=45)
FACTSHEET = ("factsheet", "fact sheet", "portfolio snapshot")


def _day(iso):
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(IST).date()


def week_of(d):
    """The Monday that starts d's week."""
    return d - timedelta(days=d.weekday())


def edition_of(published_at, fetched_at, exact_date=False):
    """The Monday of the edition a piece belongs to.

    exact_date is for essays and articles, whose feeds stamp the day they
    went out: those are filed by that day. A fund letter's date is usually
    just its month ("1 Dec"), so a letter is filed by when it arrived.
    """
    got = _day(fetched_at)
    pub = _day(published_at)
    if exact_date and pub:
        return week_of(pub)
    if got is None:
        return week_of(pub) if pub else None
    # A date that is only the month ("2026-12-01T00:00") says nothing about
    # the day the letter came out - a December letter can appear on the 24th.
    # Only a letter well past its month is back catalogue.
    month_only = bool(published_at) and published_at[8:19] == "01T00:00:00"
    late = LATE_MONTH_ONLY if month_only else LATE_AFTER
    if pub and pub <= got and got - pub > late:
        return week_of(pub)
    return week_of(got)


def label(monday):
    sunday = monday + timedelta(days=6)
    if monday.month == sunday.month:
        return f"{monday.day}–{sunday.day} {sunday:%b %Y}"
    if monday.year == sunday.year:
        return f"{monday.day} {monday:%b} – {sunday.day} {sunday:%b %Y}"
    return f"{monday.day} {monday:%b %Y} – {sunday.day} {sunday:%b %Y}"


def _rows():
    conn = db.connect()
    q = ("SELECT i.id, i.kind, i.title, i.url, i.canonical_url, i.author, "
         "i.summary, i.published_at, i.fetched_at, i.period, "
         "f.name AS fund_name, f.house, f.bucket "
         "FROM items i JOIN funds f ON f.id = i.fund_id "
         "WHERE i.kind IN ('newsletter', 'document', 'article')")
    if config.STATIC_EXPORT and not config.PUBLISH_UPLOADS:
        # Same rule as the Newsletters tab: what a house sent us privately
        # stays off the public site.
        q += " AND i.canonical_url NOT LIKE 'upload:%'"
    rows = [dict(r) for r in conn.execute(q).fetchall()]
    conn.close()
    letters = db._one_newsletter_per_file(
        [r for r in rows if r["kind"] != "article"])
    return letters + [r for r in rows if r["kind"] == "article"]


def _sort_key(r):
    return (r.get("published_at") or r.get("fetched_at") or "")


def editions():
    """{monday: {'letters': [...], 'factsheets': [...], 'articles': [...]}}."""
    out = {}
    for r in _rows():
        wk = edition_of(r["published_at"], r["fetched_at"],
                        exact_date=r["kind"] == "article")
        if wk is None or wk < FIRST_EDITION:
            continue
        r["source"] = r["house"] or r["fund_name"]
        r["is_pdf"] = is_pdf(r)
        if r["kind"] == "article":
            part = "articles"
        elif any(w in r["title"].lower() for w in FACTSHEET):
            # A factsheet carries a page of commentary at best; it stays in
            # the edition, after the letters, so it is there for whoever
            # wants the numbers.
            part = "factsheets"
        else:
            part = "letters"
        e = out.setdefault(wk, {"letters": [], "factsheets": [], "articles": []})
        e[part].append(r)
    for e in out.values():
        for part in e.values():
            part.sort(key=_sort_key, reverse=True)
            # The team downloads a PDF letter, marks it up and presents it, so
            # within a week those come first. (sort is stable: newest first
            # still holds inside each group.)
            part.sort(key=lambda r: not r["is_pdf"])
    return out


def is_pdf(r):
    """Whether the link is the PDF itself, ready to download and present."""
    url = (r.get("url") or "").split("?")[0].split("#")[0].lower()
    return r.get("kind") == "document" or url.endswith(".pdf")


def this_week():
    return week_of(datetime.now(IST).date())


# How many pieces the current week needs before the page opens on it.
READY = 4


def default_week(weeks, eds=None):
    """The edition the page opens on.

    The current week once it has a handful of pieces - a batch of month-end
    letters arriving on a Monday is what the team wants to see that day.
    Until then, the last finished week: on a Monday the new week usually
    holds almost nothing, and it stays one click away.
    """
    current = this_week()
    if eds and current in eds and sum(len(v) for v in eds[current].values()) >= READY:
        return current
    done = [w for w in weeks if w < current]
    return max(done) if done else (max(weeks) if weeks else None)


def week_id(monday):
    return monday.isoformat()


def parse_week(text):
    try:
        d = date.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return week_of(d)
