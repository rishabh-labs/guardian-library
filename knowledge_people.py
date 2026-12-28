"""Fund managers followed on the Knowledge Centre shelf, added by name.

Each person gets an entry of their own on the shelf (as Nilesh Shah and
Prashant Jain have) and a YouTube name search, which is what finds their
interviews on CNBC-TV18, ET Now, podcasts and their own house's channel. The
shelf's usual filters still apply: English, over ten minutes, and the person
actually speaking.

Runs in the daily GitHub Action, so adding someone is an edit to this file.

    python knowledge_people.py
"""
import sys

# person -> where they work, for the record and the shelf's subtitle
PEOPLE = {
    "Niket Shah": "Motilal Oswal AMC",
    "Vikas Khemani": "Carnelian Asset Management",
}

# Namesakes to keep out, matched against title, description and channel.
EXCLUDE = {
    "Niket Shah": r"Niket Shah Plus|solar",
}


def apply():
    sys.path.insert(0, ".")
    import db
    db.init()
    for person, firm in PEOPLE.items():
        fid = db.upsert_fund(person, house=person, managers=person,
                             category=firm, bucket="knowledge")
        db.add_source(fid, "youtube_search", person, f"{person} on YouTube",
                      exclude_re=EXCLUDE.get(person, ""))
    print(f"knowledge centre: {len(PEOPLE)} named manager(s) in place")


if __name__ == "__main__":
    apply()
