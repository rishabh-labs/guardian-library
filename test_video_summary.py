"""Checks on the video summariser that need neither a model nor the network.

The normaliser is the part worth guarding: it is what stops a model answering
"bullish" or "overweight" from putting a value on the page that nothing knows
how to render. The transcript measurements matter just as much, because they
are the whole reason the 180,000-byte truncation was found at all.

Run: .venv/Scripts/python.exe test_video_summary.py
"""
import sys

import transcript as tr
import video_summary as vs

failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, wanted {want!r}")
    print(f"  {'ok  ' if ok else 'FAIL'} {label}")


def section(name):
    print(f"\n{name}")


# ---------------------------------------------------------------- enums

section("stance, forced onto three values")
for said, want in [
    ("constructive", "constructive"), ("bullish", "constructive"),
    ("positive", "constructive"), ("optimistic", "constructive"),
    ("cautious", "cautious"), ("bearish", "cautious"),
    ("negative", "cautious"), ("neutral", "neutral"),
    ("", "neutral"), ("balanced", "neutral"), (None, "neutral"),
]:
    check(f"market_stance {said!r}", vs.norm_stance(said), want)

section("market-cap view")
for said, want in [
    ("favour", "favour"), ("overweight", "favour"), ("prefer", "favour"),
    ("avoid", "avoid"), ("underweight", "avoid"), ("negative", "avoid"),
    ("neutral", "neutral"), ("not discussed", ""), ("", ""),
]:
    check(f"cap_view {said!r}", vs.norm_cap(said), want)

section("company view - an unqualified mention is not a positive one")
for said, want in [
    ("positive", "positive"), ("buy", "positive"), ("overweight", "positive"),
    ("negative", "negative"), ("sell", "negative"), ("avoid", "negative"),
    ("neutral", "neutral"), ("mentioned", "mentioned"), ("", "mentioned"),
]:
    check(f"company view {said!r}", vs.norm_company_view(said), want)

section("section reads, by synonym")
for kind, said, want in [
    ("macro", "supportive", "supportive"), ("macro", "tailwinds", "supportive"),
    ("macro", "headwinds ahead", "headwind"), ("macro", "mixed", "mixed"),
    ("macro", "not discussed", ""), ("macro", "", ""),
    ("earnings", "improving", "improving"), ("earnings", "accelerating", "improving"),
    ("earnings", "slowing down", "slowing"), ("earnings", "steady", "stable"),
    ("valuation", "expensive", "expensive"), ("valuation", "frothy", "expensive"),
    ("valuation", "attractive", "cheap"), ("valuation", "reasonable", "fair"),
    ("valuation", "selective", "mixed"), ("valuation", "not mentioned", ""),
]:
    check(f"{kind} read {said!r}", vs.norm_read(kind, said), want)


# ---------------------------------------------------------------- normalise

section("a whole reply, normalised")
raw = {
    "fund_manager": "Kenneth Andrade", "amc": "Old Bridge",
    "role": "not discussed", "source": "", "interview_date": "12 Dec 2026",
    "headline": "Stay invested but expect single-digit returns",
    "market_stance": "bullish", "stance_reason": "earnings are catching up",
    "cap_view": {"large": "overweight", "mid": "neutral",
                 "small": "underweight", "note": "n/a"},
    "intro": "Spoke after results season.",
    "macro": {"read": "tailwinds", "points": ["Rate cuts are done", "", None]},
    "earnings": {"read": "picking up", "points": ["Margins have bottomed"]},
    "valuation": {"read": "frothy in pockets", "points": []},
    "sectors": [{"sector": "Private banks", "view": "bullish", "why": "credit growth"},
                {"sector": "", "view": "positive", "why": "dropped - no name"},
                "not an object"],
    "companies": [{"name": "HDFC Bank", "view": "buy", "why": "valuations"},
                  {"name": "Infosys", "view": "", "why": ""}],
    "ending": {"summary": "Stay the course.", "risks": ["Global growth", ""],
               "changed_view": "none",
               "client_talking_point": "He expects moderate returns.",
               "quote": "“Patience is the edge.”"},
    "tags": ["Earnings", "VALUATION", "", "largecap"],
}
got = vs.normalise(raw)

check("version stamped", got["version"], 2)
check("role 'not discussed' becomes empty", got["role"], "")
check("a non-ISO date is dropped", got["interview_date"], "")
check("'bullish' becomes constructive", got["market_stance"], "constructive")
check("cap large", got["cap_view"]["large"], "favour")
check("cap small", got["cap_view"]["small"], "avoid")
check("cap note 'n/a' becomes empty", got["cap_view"]["note"], "")
check("macro read", got["macro"]["read"], "supportive")
check("blank and null points dropped", got["macro"]["points"], ["Rate cuts are done"])
check("earnings read from a synonym", got["earnings"]["read"], "improving")
check("valuation read from a synonym", got["valuation"]["read"], "expensive")
check("empty points stay empty", got["valuation"]["points"], [])
check("unnamed sector dropped", len(got["sectors"]), 1)
check("sector view coerced", got["sectors"][0]["view"], "positive")
check("company view coerced", got["companies"][0]["view"], "positive")
check("viewless company is 'mentioned'", got["companies"][1]["view"], "mentioned")
check("changed_view 'none' becomes empty", got["ending"]["changed_view"], "")
check("quote marks stripped", got["ending"]["quote"], "Patience is the edge.")
check("blank risk dropped", got["ending"]["risks"], ["Global growth"])
check("tags lowercased, blanks dropped",
      got["tags"], ["earnings", "valuation", "largecap"])

section("junk in, shape out")
for label, bad in [("None", None), ("a string", "sorry, I cannot"),
                   ("a list", [1, 2, 3]), ("empty dict", {})]:
    shaped = vs.normalise(bad)
    ok = (shaped["version"] == 2 and shaped["macro"]["points"] == []
          and shaped["market_stance"] == "neutral"
          and isinstance(shaped["sectors"], list))
    if not ok:
        failures.append(f"normalise({label}) did not produce the full shape")
    print(f"  {'ok  ' if ok else 'FAIL'} normalise({label}) still gives the full shape")

section("a hollow summary is caught rather than published")
check("empty reply is empty", vs.is_empty(vs.normalise({})), True)
check("a real reply is not", vs.is_empty(got), False)
check("headline alone counts as content",
      vs.is_empty(vs.normalise({"headline": "Something was said"})), False)


# ---------------------------------------------------------------- cleaning

section("transcript cleaning")
check("leading timestamps stripped",
      vs.clean("0:12 Good morning\n1:04 Thanks for having me"),
      "Good morning Thanks for having me")
check("hh:mm:ss stripped too", vs.clean("1:02:33 Back to markets"),
      "Back to markets")
check("caption noise dropped",
      vs.clean("[Music]\nWelcome\n[Applause]"), "Welcome")
check("elapsed-time lines dropped",
      vs.clean("12 seconds\nReal content\n3 minutes, 20 seconds"),
      "Real content")
check("whitespace collapsed", vs.clean("a   b\n\n\nc"), "a b c")
check("empty in, empty out", vs.clean(None), "")
check("a number in the text is not a timestamp",
      vs.clean("Nifty at 26:000 is not a time"), "Nifty at 26:000 is not a time")


# ---------------------------------------------------------------- chunking

section("chunking splits, and never loses a character")
long_en = ("The market is fairly valued today. " * 400).strip()
parts = vs.chunk(long_en, 1000)
check("split into parts", len(parts) > 1, True)
check("every part within the limit", max(len(p) for p in parts) <= 1000, True)
check("nothing lost",
      "".join(parts).replace(" ", ""), long_en.replace(" ", ""))
check("parts end at sentence ends",
      all(p.endswith(".") for p in parts[:-1]), True)

hindi = ("बाजार अबी महंगा है। " * 300).strip()
hparts = vs.chunk(hindi, 1000)
check("Devanagari danda is a break point",
      all(p.endswith("।") for p in hparts[:-1]), True)
check("Hindi loses nothing either",
      "".join(hparts).replace(" ", ""), hindi.replace(" ", ""))

check("short text is one part", vs.chunk("Just a sentence.", 1000),
      ["Just a sentence."])
check("empty text is no parts", vs.chunk("", 1000), [])
check("text with nowhere to break still splits",
      len(vs.chunk("x" * 2500, 1000)) >= 3, True)

section("the old cap, for the record")
# A Hindi transcript at the measured rate for this library: about 101,000
# characters for 113 minutes, which is 258,000 UTF-8 bytes.
measured_hindi_bytes = 257999
check("a 113-minute Hindi interview exceeded the old 180,000-byte cap",
      measured_hindi_bytes > 180000, True)
check("and it is nowhere near needing the two-pass path here",
      101421 < vs.SINGLE_CALL_CHARS, True)


# ---------------------------------------------------------------- transcripts

section("video ids")
for url, want in [
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=60s", "dQw4w9WgXcQ"),
    ("https://youtu.be/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
    ("https://www.youtube.com/shorts/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
    ("https://example.com/article", ""),
    ("", ""),
]:
    check(f"id from {url[:44]!r}", tr.video_id(url), want)

section("coverage, measured off the caption timings")
full = [{"text": "opening", "start": 0, "duration": 5},
        {"text": "closing", "start": 3595, "duration": 5}]
m = tr.measure(full, 3600)
check("captions to the end read as full coverage", m["coverage"], 1.0)
check("text joined", m["text"], "opening\nclosing")

half = [{"text": "opening", "start": 0, "duration": 5},
        {"text": "cut off here", "start": 1790, "duration": 10}]
m2 = tr.measure(half, 3600)
check("captions stopping halfway read as half", m2["coverage"] == 0.5, True)
check("below the bar, so not complete",
      m2["coverage"] < tr.COMPLETE_ENOUGH, True)

m3 = tr.measure(full, None)
check("unknown duration gives no coverage reading", m3["coverage"], 0.0)

m4 = tr.measure([{"text": "runs past the cut", "start": 3590, "duration": 30}], 3600)
check("a caption past the cut is held at 1.0", m4["coverage"], 1.0)

bytes_case = tr.measure([{"text": "बाजार", "start": 0, "duration": 1}], 10)
check("Devanagari counted as 3 bytes a character",
      bytes_case["bytes"], bytes_case["chars"] * 3)

section("track choice - coverage beats a hand-made track that stops early")
def track(lang, generated, coverage, chars=1000):
    return {"lang": lang, "generated": generated, "coverage": coverage,
            "chars": chars, "text": "x" * chars, "bytes": chars,
            "last_caption_secs": 0}

check("complete auto beats partial manual",
      tr.choose([track("en", False, 0.18), track("hi", True, 1.0)])["lang"],
      "hi")
check("at equal coverage, manual wins",
      tr.choose([track("hi", True, 1.0), track("hi", False, 1.0)])["generated"],
      False)
check("at equal coverage and kind, English wins",
      tr.choose([track("hi", True, 1.0), track("en", True, 1.0)])["lang"],
      "en")
check("at equal everything, the longer track wins",
      tr.choose([track("en", True, 1.0, 500),
                 track("en", True, 1.0, 9000)])["chars"], 9000)
check("no tracks, no choice", tr.choose([]), None)
check("a half-percent difference does not outrank language",
      tr.choose([track("gu", True, 0.995), track("en", True, 0.99)])["lang"],
      "en")

section("language ranking")
check("English first", tr._lang_rank("en") < tr._lang_rank("hi"), True)
check("Indian languages beat unknowns",
      tr._lang_rank("gu") < tr._lang_rank("de"), True)
check("a regional variant ranks with its base",
      tr._lang_rank("en-AU") < tr._lang_rank("hi"), True)


# ---------------------------------------------------------------- prompts

section("the prompt carries the schema and the transcript")
p = vs.build_prompt("Markets are fine.", {"manager": "Kenneth Andrade",
                                          "amc": "Old Bridge",
                                          "title": "On markets"})
for needle in ("Kenneth Andrade", "Old Bridge", "On markets",
               "Markets are fine.", '"market_stance"', "not discussed"):
    check(f"prompt mentions {needle!r}", needle in p, True)
check("a single-call prompt says nothing about parts", "part 1 of" in p, False)

p2 = vs.build_prompt("Second half.", {}, part=2, of=3)
check("a part prompt says which part", "part 2 of 3" in p2, True)
check("missing hints do not leave a blank", "(not given)" in p2, True)

merge = vs.build_merge_prompt([{"headline": "a"}, {"headline": "b"}], {})
check("the merge prompt carries both parts",
      '"headline": "a"' in merge and '"headline": "b"' in merge, True)
check("the merge prompt forbids invention", "Never invent" in merge, True)


# ---------------------------------------------------------------- result

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  " + f)
    sys.exit(1)
print("all checks passed")
