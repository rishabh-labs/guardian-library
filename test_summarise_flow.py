"""End-to-end check of the summarise path, with no network and no model.

Everything real is exercised - the schema, the transcript store, the
orchestration in summarise_item, the status and error handling - against a
temporary database and a stand-in provider. What is faked is only the two
things that cost money or depend on YouTube being in a good mood: the caption
download and the model call.

The case that matters most is the long Hindi one. It is sized at the figure
measured off this library - 101,421 characters, 258,000 UTF-8 bytes for a
113-minute interview - because that is the transcript the ported portal cut by
30%. Here it has to arrive at the model entire.

Run: .venv/Scripts/python.exe test_summarise_flow.py
"""
import os
import sys
import tempfile

import config

# A scratch database, pointed at before anything opens the real one.
_tmp = tempfile.mkdtemp(prefix="guardian-test-")
config.DATA_DIR = _tmp
config.DB_PATH = os.path.join(_tmp, "test.db")

import db           # noqa: E402
import providers    # noqa: E402
import transcript as tr   # noqa: E402
import video_summary as vs  # noqa: E402

failures = []
sent = []           # every prompt the fake provider was handed


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, wanted {want!r}")
    print(f"  {'ok  ' if ok else 'FAIL'} {label}")


def section(name):
    print(f"\n{name}")


REPLY = {
    "fund_manager": "Kenneth Andrade", "amc": "Old Bridge",
    "headline": "Earnings, not re-rating, will carry returns",
    "market_stance": "constructive", "stance_reason": "Balance sheets are clean.",
    "macro": {"read": "supportive", "points": ["Rate cuts are behind us."]},
    "earnings": {"read": "improving", "points": ["12-14% growth expected."]},
    "valuation": {"read": "mixed", "points": []},
    "sectors": [{"sector": "Capital goods", "view": "positive", "why": "Order books."}],
    "companies": [], "tags": ["earnings"],
    "ending": {"summary": "Stay invested, expect less.", "risks": [],
               "changed_view": "", "client_talking_point": "", "quote": ""},
}


def fake_provider(prompt):
    sent.append(prompt)
    return dict(REPLY)


def seed_item(title, secs, house="Old Bridge"):
    """A fund and one video on it, returned as get_item would give them."""
    conn = db.connect()
    with conn:
        fund = conn.execute(
            "INSERT INTO funds (name, house, managers, created_at) "
            "VALUES (?,?,?,?)",
            (f"{house} {title[:12]}", house, "Kenneth Andrade", db.now_iso())
        ).lastrowid
        item = conn.execute(
            """INSERT INTO items (fund_id, kind, title, url, canonical_url,
                                  fetched_at, duration_secs)
               VALUES (?,'video',?,?,?,?,?)""",
            (fund, title, f"https://www.youtube.com/watch?v=aaaaaaaaaa{fund}",
             f"c{fund}", db.now_iso(), secs)).lastrowid
    return db.get_item(item)


def put_transcript(item_id, text, coverage=1.0, lang="en"):
    tr.save(item_id, {"text": text, "lang": lang, "generated": True,
                      "chars": len(text), "bytes": len(text.encode("utf-8")),
                      "coverage": coverage,
                      "last_caption_secs": 0}, tracks_seen=2)


db.init()
providers.summarise_json = fake_provider

# ------------------------------------------------------------------ English

section("an ordinary English interview")
item = seed_item("Andrade on markets", 4800)
put_transcript(item["id"],
               "\n".join("0:12 Markets are fairly valued."
                         for _ in range(300)))
check("summarise_item reports done", vs.summarise_item(item), "done")

row = vs.get(item["id"])
check("status stored", row["status"], "done")
check("headline lifted out", row["headline"],
      "Earnings, not re-rating, will carry returns")
check("stance lifted out", row["stance"], "constructive")
check("one model call", row["parts"], 1)
check("marked complete", row["transcript_complete"], 1)
check("payload parsed back", row["summary"]["macro"]["points"],
      ["Rate cuts are behind us."])
check("sector view normalised", row["summary"]["sectors"][0]["view"], "positive")
check("timestamps were stripped before the model saw it",
      "0:12" in sent[-1], False)
check("the transcript reached the prompt",
      "Markets are fairly valued." in sent[-1], True)

# ------------------------------------------------------------- the real test

section("the 113-minute Hindi interview that used to lose 30%")
sent.clear()
hindi_line = "बाजार अभी महँगा है। "
hindi = hindi_line * 5100                      # ~101,000 chars, ~258,000 bytes
big = seed_item("Marcellus in Hindi", 6780, house="Marcellus")
put_transcript(big["id"], hindi, lang="hi")

stored = tr.get(big["id"])
check("stored at the measured size",
      95000 < stored["chars"] < 115000, True)
check("and past the old byte cap", stored["bytes"] > 180000, True)

check("summarised", vs.summarise_item(big), "done")
prompt = sent[-1]
check("one call, not a truncation", vs.get(big["id"])["parts"], 1)
# The decisive check: the tail of the transcript has to be in the prompt. The
# old 180,000-byte cap stopped at roughly character 60,000 of this text.
tail = vs.clean(hindi)[-200:]
check("the END of the transcript reached the model", tail in prompt, True)
check("so did the middle", vs.clean(hindi)[50000:50200] in prompt, True)
cleaned = vs.clean(hindi)
in_prompt = prompt.split('Transcript:\n"""\n', 1)[1].rsplit('\n"""', 1)[0]
check("the prompt holds the cleaned transcript exactly, to the character",
      len(in_prompt), len(cleaned))
check("and it is the same text", in_prompt == cleaned, True)
check("prompt carries the whole thing",
      len(prompt) > 100000, True)
check("recorded character count matches what was read",
      vs.get(big["id"])["transcript_chars"] > 95000, True)

# ------------------------------------------------------- captions stop early

section("captions that stop early are flagged, not hidden")
short = seed_item("Half-captioned talk", 3600)
put_transcript(short["id"], "He said something. " * 200, coverage=0.42)
check("still summarised", vs.summarise_item(short), "done")
check("but marked incomplete", vs.get(short["id"])["transcript_complete"], 0)

# -------------------------------------------------------------- the failures

section("a video with no captions")
none_item = seed_item("No captions here", 3600)
tr.save_failure(none_item["id"], "This video has no captions.")
check("reported as no_transcript", vs.summarise_item(none_item), "no_transcript")
check("and the reason kept",
      "no captions" in vs.get(none_item["id"])["error"].lower(), True)

section("the provider failing")
broken = seed_item("Provider will fail", 3600)
put_transcript(broken["id"], "Some content here. " * 200)


def angry(prompt):
    raise providers.ProviderError("Claude Code is not signed in.")


providers.summarise_json = angry
check("reported as failed", vs.summarise_item(broken), "failed")
check("with the provider's own words",
      "not signed in" in vs.get(broken["id"])["error"], True)

section("a hollow reply is not published as a summary")
hollow = seed_item("Nothing came back", 3600)
put_transcript(hollow["id"], "Content. " * 200)
providers.summarise_json = lambda p: {"market_stance": "neutral"}
check("caught as failed", vs.summarise_item(hollow), "failed")
check("and says why",
      "empty" in vs.get(hollow["id"])["error"], True)

section("a reply that is not even a dict")
junk = seed_item("Junk reply", 3600)
put_transcript(junk["id"], "Content. " * 200)
providers.summarise_json = lambda p: "I am sorry, I cannot do that"
check("does not crash the run", vs.summarise_item(junk), "failed")

# ------------------------------------------------------------- the two-pass

section("a transcript too long for one call is split, never cut")
providers.summarise_json = fake_provider
sent.clear()
vs.SINGLE_CALL_CHARS, vs.PART_CHARS = 5000, 2000      # forced, to exercise it
huge = seed_item("Six-hour AGM", 21600)
body = "This is a sentence about the portfolio. " * 400   # ~16,000 chars
put_transcript(huge["id"], body)
check("summarised", vs.summarise_item(huge), "done")
row = vs.get(huge["id"])
check("took several parts", row["parts"] > 1, True)
check("one call per part, plus the merge", len(sent), row["parts"] + 1)
check("each part prompt says which part it is",
      all("part " in p and " of " in p for p in sent[:-1]), True)
check("the last call is the merge", "Merge them" in sent[-1], True)
joined = "".join(sent[:-1])
check("every part of the text was sent",
      vs.clean(body)[-120:].replace(" ", "") in joined.replace(" ", ""), True)

# -------------------------------------------------------------- counts/ids

section("what the static build will publish")
ids = vs.done_ids()
check("only the finished ones",
      set(ids) == {item["id"], big["id"], short["id"], huge["id"]}, True)
tally = vs.counts()
check("counted by status", tally["done"], 4)
check("failures counted apart", tally["failed"], 3)

# ------------------------------------------------------- before publishing

section("transcripts are not published (the repository is public)")
probe = "Markets are fairly valued."
import sqlite3  # noqa: E402
import fm_store  # noqa: E402
before = tr.get(item["id"])
check("text is there for the portal", probe in before["text"], True)
pub = sqlite3.connect(config.DB_PATH).execute(
    "SELECT COUNT(*) FROM transcripts WHERE text != ''").fetchone()[0]
check("but none of it in the published database", pub, 0)
check("it lives in the private file instead",
      os.path.basename(fm_store.private_path()), "private.db")
check("which git never sees", "data/" in open(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), ".gitignore"),
    encoding="utf-8").read(), True)
check("forget_text has nothing to clear", tr.forget_text(), 0)
after = tr.get(item["id"])
check("measurements kept", (after["chars"], after["coverage"], after["complete"]),
      (before["chars"], before["coverage"], before["complete"]))
check("summary untouched", vs.get(item["id"])["status"], "done")
raw = open(config.DB_PATH, "rb").read()
try:
    raw += open(config.DB_PATH + "-wal", "rb").read()
except FileNotFoundError:
    pass
check("not anywhere in the published file's bytes", probe.encode() in raw, False)

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  " + f)
    sys.exit(1)
print("the whole path works end to end")
