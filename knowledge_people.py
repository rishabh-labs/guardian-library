"""Fund managers added by name, each with a YouTube name search.

The search is what finds their interviews on CNBC-TV18, ET Now, podcasts and
their own house's channel. The shelf's usual filters still apply: English,
over ten minutes, and the person actually speaking.

Both started on the Knowledge Centre (2026-12-28) and moved to Strategies the
same day: GCIA is invested in both funds. A row that already exists - under
the fund name or under the person's own name, as first created - is renamed
and moved, so the videos already collected come with it.

Runs in the daily GitHub Action, so a change is an edit to this file.

    python knowledge_people.py
"""
import sys

# person -> (fund name on the shelf, fund house, shelf bucket)
#   bucket: "active" = Strategies (held), "knowledge" = Knowledge Centre
PEOPLE = {
    "Niket Shah": ("Compounding Asset Partners", "Compounding Asset Partners", "active"),
    "Vikas Khemani": ("Carnelian", "Carnelian", "active"),
}

# Namesakes to keep out, matched against title, description and channel.
EXCLUDE = {
    "Niket Shah": r"Niket Shah Plus|solar",
}


def apply():
    sys.path.insert(0, ".")
    import db
    db.init()
    conn = db.connect()
    for person, (fund, house, bucket) in PEOPLE.items():
        row = conn.execute("SELECT id FROM funds WHERE name = ?", (fund,)).fetchone() \
            or conn.execute("SELECT id FROM funds WHERE name = ?", (person,)).fetchone()
        fid = db.upsert_fund(fund, house=house, managers=person, bucket=bucket,
                             fund_id=row["id"] if row else None)
        db.add_source(fid, "youtube_search", person, f"{person} on YouTube",
                      exclude_re=EXCLUDE.get(person, ""))
    conn.close()
    print(f"named managers: {len(PEOPLE)} in place")


if __name__ == "__main__":
    apply()
