"""Weekly reads: which week a piece is filed under, and the page itself.

Run:  .venv/Scripts/python.exe test_reading.py
"""
import os
import sys
import tempfile
from datetime import date

import config

_tmp = tempfile.mkdtemp(prefix="guardian-reading-")
config.DATA_DIR = _tmp
config.DB_PATH = os.path.join(_tmp, "test.db")
config.VIEWER_PASSWORD = ""

import db       # noqa: E402
import reading  # noqa: E402

failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, wanted {want!r}")
    print(f"  {'ok  ' if ok else 'FAIL'} {label}")


print("\nfiling rules")
mon = date(2026, 12, 21)
check("a Monday is its own week", reading.week_of(date(2026, 12, 21)), mon)
check("a Sunday belongs to the Monday before", reading.week_of(date(2026, 12, 27)), mon)
check("letter dated by month, arrived this week -> the week it arrived",
      reading.edition_of("2026-12-01T00:00:00+00:00", "2026-12-22T08:00:00+00:00"), mon)
check("letter from a new source's back catalogue -> its own month",
      reading.edition_of("2026-08-01T00:00:00+00:00", "2026-12-22T08:00:00+00:00"),
      date(2026, 7, 27))
check("month-stamped letter released late in its month -> the week it arrived",
      reading.edition_of("2026-12-01T00:00:00+00:00", "2026-12-24T08:00:00+00:00"), mon)
check("dated letter arriving a month late -> its own week",
      reading.edition_of("2026-11-10T09:00:00+00:00", "2026-12-22T08:00:00+00:00"),
      date(2026, 11, 9))
check("essay -> the week it was published, whenever it arrived",
      reading.edition_of("2026-12-15T10:00:00+00:00", "2026-12-22T08:00:00+00:00",
                         exact_date=True), date(2026, 12, 14))
check("late Sunday night UTC is Monday morning in India",
      reading.edition_of("2026-12-20T20:00:00+00:00", "2026-12-22T08:00:00+00:00",
                         exact_date=True), mon)
check("no date at all -> when it arrived",
      reading.edition_of(None, "2026-12-23T08:00:00+00:00"), mon)
check("label within a month", reading.label(mon), "21–27 Dec 2026")
check("label across a year", reading.label(date(2026, 12, 28)), "28 Dec 2026 – 3 Jan 2027")
check("opens on the last finished week",
      reading.default_week([reading.this_week(), reading.this_week() - (mon - date(2026, 12, 14))]),
      reading.this_week() - (mon - date(2026, 12, 14)))

print("\nthe page")
db.init()
conn = db.connect()
with conn:
    f = conn.execute("INSERT INTO funds (name, house, bucket, created_at) VALUES "
                     "('Marcellus (letters)', 'Marcellus', 'reading', ?)", (db.now_iso(),)).lastrowid
    w = conn.execute("INSERT INTO funds (name, house, bucket, created_at) VALUES "
                     "('Value Research', 'Value Research', 'reading', ?)", (db.now_iso(),)).lastrowid
    for fid, kind, title, url, pub in [
            (f, "newsletter", "Consistent Compounders: December letter", "https://m.in/a.pdf", "2026-12-01T00:00:00+00:00"),
            (f, "newsletter", "Buoyant PMS Factsheet Nov 2026", "https://m.in/f.pdf", "2026-12-01T00:00:00+00:00"),
            (w, "article", "Why a fast grower trades cheap", "https://vr.in/x", "2026-12-23T05:00:00+00:00")]:
        conn.execute("INSERT INTO items (fund_id, kind, title, url, canonical_url, summary, "
                     "published_at, fetched_at) VALUES (?,?,?,?,?,?,?,?)",
                     (fid, kind, title, url, url, "A teaser.", pub, "2026-12-22T03:00:00+00:00"))
conn.close()
eds = reading.editions()
e = eds[mon]
check("letter filed as a letter", [r["title"] for r in e["letters"]],
      ["Consistent Compounders: December letter"])
check("factsheet kept apart", len(e["factsheets"]), 1)
check("essay filed as an essay", len(e["articles"]), 1)

import app as flask_app  # noqa: E402
c = flask_app.app.test_client()
r = c.get("/reading/2026-12-21")
check("week page served", r.status_code, 200)
body = r.data.decode()
check("shows the letter", "Consistent Compounders" in body, True)
check("links to the original", 'href="https://vr.in/x"' in body, True)
check("a PDF letter gets a download button", "Download PDF" in body, True)
check("an essay gets a plain Read link", ">Read</a>" in body, True)
check("unknown week is a 404", c.get("/reading/2020-01-06").status_code, 404)

print("\nno back catalogue")
conn = db.connect()
with conn:
    conn.execute("INSERT INTO items (fund_id, kind, title, url, canonical_url, "
                 "published_at, fetched_at) VALUES (?,?,?,?,?,?,?)",
                 (w, "article", "An older essay", "https://vr.in/old", "https://vr.in/old",
                  "2026-12-15T05:00:00+00:00", "2026-12-22T03:00:00+00:00"))
conn.close()
eds = reading.editions()
check("nothing before the first edition", min(eds), reading.FIRST_EDITION)
check("an essay from the week before is left out",
      any(r["title"] == "An older essay" for e_ in eds.values() for p in e_.values() for r in p), False)
check("the week before has no page", c.get("/reading/2026-12-14").status_code, 404)
check("the default page serves", c.get("/reading").status_code, 200)
check("articles stay off the Newsletters tab",
      "fast grower" in c.get("/newsletters").data.decode(), False)

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f_ in failures:
        print("  " + f_)
    sys.exit(1)
print("all checks passed")
