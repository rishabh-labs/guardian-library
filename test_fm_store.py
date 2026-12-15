"""The Manager views document store and its endpoints, on a throwaway database.

Run:  .venv/Scripts/python.exe test_fm_store.py
"""
import json
import os
import sys
import tempfile

import config

_tmp = tempfile.mkdtemp(prefix="guardian-views-")
config.DATA_DIR = _tmp
config.DB_PATH = os.path.join(_tmp, "test.db")
config.VIEWER_PASSWORD = ""

import db             # noqa: E402
import fm_store       # noqa: E402
import providers      # noqa: E402
import transcript as tr  # noqa: E402
import video_summary as vs  # noqa: E402

failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, wanted {want!r}")
    print(f"  {'ok  ' if ok else 'FAIL'} {label}")


def section(name):
    print(f"\n{name}")


db.init()
conn = db.connect()
with conn:
    fund = conn.execute(
        "INSERT INTO funds (name, house, managers, bucket, active, created_at) "
        "VALUES (?,?,?,?,1,?)",
        ("Tata Flexi Cap", "Tata", "Rahul Singh, Chandraprakash Padiyar",
         "active", db.now_iso())).lastrowid
    item = conn.execute(
        """INSERT INTO items (fund_id, kind, title, url, canonical_url,
                              fetched_at, published_at, duration_secs)
           VALUES (?,'video',?,?,?,?,?,?)""",
        (fund, "Rahul Singh on banks", "https://www.youtube.com/watch?v=AbCdEfGhIjK",
         "c1", db.now_iso(), "2026-12-01T10:00:00Z", 3600)).lastrowid
conn.close()

SUMMARY = {"fund_manager": "Rahul Singh", "amc": "Tata Mutual Fund",
           "headline": "Banks look cheap again", "market_stance": "bullish",
           "interview_date": "2026-11-28",
           "sectors": [{"sector": "Banks", "view": "positive", "why": "Credit costs."}]}
vs._store(item, "done", SUMMARY, 50000, 1, 1, "")

# ------------------------------------------------------------- videos

section("the library's summaries appear as the page's videos")
rev, docs = fm_store.collection("videos")
check("keyed by YouTube id", list(docs), ["AbCdEfGhIjK"])
v = docs["AbCdEfGhIjK"]
check("manager from the summary", v["manager"], "Rahul Singh")
check("interview date preferred", v["date"], "2026-11-28")
check("stance", v["stance"], "bullish")
check("sectors carried for the sector grid", v["summary"]["sectors"][0]["sector"], "Banks")
check("never flagged as cut", v["transcriptCut"], False)
check("unchanged rev reads the same", fm_store.rev("videos"), rev)

section("an edit on the page")
fm_store.write("videos", "AbCdEfGhIjK", "update", {"manager": "Rahul Singh (CIO)"})
v = fm_store.get("videos", "AbCdEfGhIjK")
check("overlay wins on details", v["manager"], "Rahul Singh (CIO)")
check("rev moved", fm_store.rev("videos") != rev, True)

section("Summarize again writes back into the library")
s2 = dict(SUMMARY, headline="Banks, again")
fm_store.write("videos", "AbCdEfGhIjK", "update", {"summary": s2})
check("video_summaries updated", vs.get(item)["headline"], "Banks, again")
check("the shelf card sees it too", vs.get_many([item])[item]["headline"], "Banks, again")

section("a batch summary changes the rev without going through the store")
rev = fm_store.rev("videos")
vs._store(item, "done", dict(SUMMARY, headline="From the overnight run"), 50000, 1, 1, "")
check("rev moved", fm_store.rev("videos") != rev, True)

section("a video added on the page that the collectors never found")
fm_store.write("videos", "ZZZZZZZZZZZ", "set",
               {"videoId": "ZZZZZZZZZZZ", "manager": "Samir Arora", "summary": SUMMARY})
check("stored as its own document", fm_store.get("videos", "ZZZZZZZZZZZ")["manager"], "Samir Arora")
check("two videos now", len(fm_store.collection("videos")[1]), 2)

section("delete")
fm_store.write("videos", "AbCdEfGhIjK", "delete")
check("gone from the page", "AbCdEfGhIjK" in fm_store.collection("videos")[1], False)
check("kept as 'removed' so the batch won't redo it", vs.get(item)["status"], "removed")

# --------------------------------------------------------- watchlist

section("watchlist starts as the shelves' managers")
wl = fm_store.get("config", "watchlist")
check("both managers, split", [m["name"] for m in wl["managers"]],
      ["Rahul Singh", "Chandraprakash Padiyar"])
check("with the fund house", wl["managers"][0]["firm"], "Tata")
fm_store.write("config", "watchlist", "set", {"managers": [{"name": "Kenneth Andrade"}]})
check("an edit replaces it", [m["name"] for m in fm_store.get("config", "watchlist")["managers"]],
      ["Kenneth Andrade"])

# ----------------------------------------------------- private things

section("transcripts and translations stay out of the published database")
fm_store.write("transcripts", "ZZZZZZZZZZZ", "set", {"text": "PRIVATE-PROBE words", "lang": "en"})
fm_store.write("translations", "ZZZZZZZZZZZ", "set", {"text": "PRIVATE-PROBE english"})
check("readable through the store", fm_store.get("transcripts", "ZZZZZZZZZZZ")["lang"], "en")
pub = open(config.DB_PATH, "rb").read()
try:
    pub += open(config.DB_PATH + "-wal", "rb").read()
except FileNotFoundError:
    pass
check("not in the published file", b"PRIVATE-PROBE" in pub, False)
check("in the private one", os.path.exists(fm_store.private_path()), True)
check("export leaves them out", sorted(fm_store.export_public()),
      ["checks", "config", "portfolios", "videos"])

section("bad requests")
for label, call in [("unknown collection", lambda: fm_store.collection("secrets")),
                    ("bad id", lambda: fm_store.write("checks", "../x", "set", {})),
                    ("bad op", lambda: fm_store.write("checks", "a", "nuke", {})),
                    ("update of nothing", lambda: fm_store.write("checks", "nope", "update", {"a": 1}))]:
    try:
        call()
        check(label, "accepted", "refused")
    except fm_store.StoreError:
        check(label, "refused", "refused")

section("import")
counts = fm_store.import_all({"portfolios": {"a__b__2026-11-30": {"holdings": []}},
                             "checks": {"a__b__2026-11-30": {"verdict": "matches"}}})
check("counted", counts, {"portfolios": 1, "checks": 1})
check("backups taken first", any(n.startswith("before-import-")
                                 for n in os.listdir(os.path.join(_tmp, "backups"))), True)

# ------------------------------------------------------------ endpoints

section("endpoints")
import app as flask_app   # noqa: E402
client = flask_app.app.test_client()
local = {"REMOTE_ADDR": "127.0.0.1"}
remote = {"REMOTE_ADDR": "192.168.1.40"}

r = client.get("/views/", environ_base=local)
check("page served", r.status_code, 200)
check("with the bridge", b'src="claude-shim.js"' in r.data, True)
check("bridge served", client.get("/views/claude-shim.js").status_code, 200)

j = client.get("/views/api/db/videos", environ_base=local).get_json()
check("collection read", "ZZZZZZZZZZZ" in j["docs"], True)
j2 = client.get(f"/views/api/db/videos?rev={j['rev']}", environ_base=local).get_json()
check("unchanged short-circuit", j2.get("unchanged"), True)

r = client.post("/views/api/db/checks/x1", json={"op": "set", "data": {"a": 1}},
                environ_base=local)
check("write from this PC", r.status_code, 200)
r = client.post("/views/api/db/checks/x2", json={"op": "set", "data": {"a": 1}},
                environ_base=remote)
check("write from the office network refused", r.status_code, 403)
r = client.post("/views/api/db/checks/x3", json={"op": "set", "data": {"a": 1}},
                environ_base=local, headers={"Origin": "https://evil.example"})
check("write from another site refused", r.status_code, 403)
check("reads still open to the network",
      client.get("/views/api/db/checks", environ_base=remote).status_code, 200)
st = client.get("/views/api/status", environ_base=remote).get_json()
check("network sees it read-only", (st["apiKey"], st["readOnly"]), (False, True))
check("claude refused from the network",
      client.post("/views/api/claude", json={"input": "hi"}, environ_base=remote).status_code, 403)
check("fetch refuses the office network",
      client.get("/views/api/fetch?url=http://127.0.0.1:5055/", environ_base=local).status_code, 400)
check("transcript wants a real id",
      client.get("/views/api/transcript?v=bad", environ_base=local).status_code, 400)

sent = {}


def fake_complete(prompt, images=None, tier=""):
    sent.update(prompt=prompt, images=images, tier=tier)
    return {"text": '{"ok": true}', "truncated": False}


providers.complete = fake_complete
r = client.post("/views/api/claude", environ_base=local,
                json={"input": "x", "modelTier": "quick",
                      "images": [{"media_type": "image/png", "data": "AAAA"}]})
check("claude call relayed", r.get_json()["text"], '{"ok": true}')
check("tier and images passed on", (sent["tier"], len(sent["images"])), ("quick", 1))


def failing(prompt, images=None, tier=""):
    raise providers.ProviderError("Claude Code is not signed in.", "no_api_key")


providers.complete = failing
r = client.post("/views/api/claude", json={"input": "x"}, environ_base=local)
check("failure carries the page's code", r.get_json()["error"]["code"], "no_api_key")

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  " + f)
    sys.exit(1)
print("all checks passed")
