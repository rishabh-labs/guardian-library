"""Turn a fund manager interview into a structured read.

The prompt, the JSON shape and the normaliser below are ported from Sarthak's
portal (Appendix A of the build spec) rather than rewritten. They took many
rounds to settle and the whole point of the exercise is that a summary here
reads like a summary there, so they are copied field for field, enum for enum.

The one deliberate departure is what happens to a long transcript. That portal
cut the text to 180,000 UTF-8 bytes and set a 'transcriptCut' flag - a limit
inherited from its storage, where one document may not exceed 256 KiB. Applied
to the model's input, and counting bytes rather than characters, it quietly
removed a third of every long Hindi interview, because Devanagari costs three
bytes a character against Latin's one. Nothing is cut here: the whole
transcript goes to the model in one call, and in the extraordinary case of a
transcript too large even for that, it is summarised in parts and the parts
merged - never truncated. See transcript.py for the measurements.
"""
import json
import logging
import re

import config
import db
import providers
import transcript as tr

log = logging.getLogger("video_summary")

# A transcript longer than this goes through the two-pass path. It is set well
# above anything this library holds - the longest interview in it is a
# 113-minute Hindi one at about 101,000 characters - so in practice every
# video is summarised in a single call with its transcript entire. The ceiling
# exists so that a six-hour AGM recording degrades into two careful passes
# instead of losing its second half.
SINGLE_CALL_CHARS = 600_000

# Where one part ends when the two-pass path does run.
PART_CHARS = 400_000


class SummaryError(RuntimeError):
    """The summary could not be produced."""


# ---------------------------------------------------------------- the prompt
# Ported verbatim from SCHEMA in Appendix A. The model is told to write "not
# discussed" rather than pad a section; normalise() maps that back to ''.

SCHEMA = """{
  "fund_manager": "full name of the main speaker, or \\"\\"",
  "amc": "their fund house or firm, or \\"\\"",
  "role": "their title, e.g. CIO - Equity, or \\"\\"",
  "source": "channel or show, only if stated, or \\"\\"",
  "interview_date": "YYYY-MM-DD only if the date is stated in the transcript, else \\"\\"",
  "headline": "the bottom line for an investor in one sentence, max 30 words",
  "market_stance": "constructive | neutral | cautious  (their overall view on Indian equities)",
  "stance_reason": "one sentence on why",
  "cap_view": {"large": "favour | neutral | avoid | not discussed", "mid": "same choices", "small": "same choices", "note": "one line, or \\"\\""},
  "intro": "2-3 sentences: who is speaking, the occasion (e.g. after results season, post-Budget, after a market fall) and what the conversation mainly covered",
  "macro": {"read": "supportive | mixed | headwind | not discussed", "points": ["..."]},
  "earnings": {"read": "improving | stable | slowing | not discussed", "points": ["..."]},
  "valuation": {"read": "cheap | fair | mixed | expensive | not discussed", "points": ["..."]},
  "sectors": [{"sector": "name", "view": "positive | neutral | negative", "why": "short reason in their terms"}],
  "companies": [{"name": "company or stock as named", "view": "positive | neutral | negative | mentioned", "why": "what they said about it"}],
  "ending": {
    "summary": "3-4 sentences tying it together: what the speaker expects and what they want investors to do, including any equity / debt / gold allocation advice",
    "risks": ["risks or worries they flagged"],
    "changed_view": "anything they said they changed their mind on, or \\"\\"",
    "client_talking_point": "1-2 sentences an advisor could say to a client, faithful to the speaker and attributed to them",
    "quote": "one striking line verbatim from the transcript, max 25 words, or \\"\\""
  },
  "tags": ["3 to 6 short lowercase tags"]
}"""

INSTRUCTIONS = """You are summarising a YouTube interview or talk featuring an Indian mutual fund or PMS fund manager. The reader is a wealth manager who advises clients. Extract what is investable and decision-relevant, not a general recap.

Rules:
- Use only what is in the transcript. Never add views, numbers, names or dates that are not there.
- Attribute views to the fund manager, not the anchor or host. Ignore ads, intros, disclaimers and the anchor's own opinions.
- Auto-generated transcripts mishear names and numbers. Fix an obvious company, index or fund name only when you are sure; otherwise keep it as heard.
- The transcript may be in Hindi or Hinglish. Write everything in English.
- Keep numbers, index levels, time horizons and conditions exactly as said.
- Each point is a full, specific sentence with the speaker's reasoning: "positive on private banks because credit growth is steady and valuations are below their 10-year average" beats "positive on financials".

Sort every point into exactly one section, and never repeat a point across sections:
- Macro: the economy and policy. Growth, inflation, interest rates and the RBI or Fed, the rupee, liquidity, FII/DII/SIP flows, government spending, elections, global events.
- Earnings: the profit outlook for the market or a sector. Earnings growth expectations, margins, upgrades or downgrades, results-season takeaways.
- Valuation: prices relative to fundamentals for the market, a market-cap segment or a sector. P/E, P/B, index levels, comparison with history, where they see value or froth.
- Sectors: their view on a sector as a whole, and why.
- Companies: anything about a named company or stock, including its own earnings or valuation. Use "mentioned" when a company is named without a view.
- When the speaker links topics (e.g. rate cuts helping bank earnings), file the point where its conclusion lies.
- If a section was not discussed, set its read to "not discussed" and leave its list empty. Do not pad a section to fill it."""


def build_prompt(text, hints, part=None, of=None):
    """The summary prompt. `part`/`of` are set only on the two-pass path."""
    where = ""
    if part and of and of > 1:
        where = (
            f"\n\nThis is part {part} of {of} of one long transcript, split "
            "only because of its length. Summarise this part on its own "
            "terms. Do not guess at what the other parts contain, and do not "
            "describe the conversation as beginning or ending here unless "
            "this part genuinely holds its opening or its close."
        )
    return (
        f"{INSTRUCTIONS}{where}\n\n"
        "Details the user already knows (prefer these over your own reading):\n"
        f"Fund manager: {hints.get('manager') or '(not given)'}\n"
        f"Fund house: {hints.get('amc') or '(not given)'}\n"
        f"Video title: {hints.get('title') or '(not given)'}\n\n"
        "Reply with only one JSON object of this shape:\n"
        f"{SCHEMA}\n\n"
        f"Transcript:\n\"\"\"\n{text}\n\"\"\""
    )


def build_merge_prompt(parts, hints):
    """Fold several part-summaries into one.

    Not from the spec - that portal truncates instead of splitting, so it
    never needed this. It only runs for a transcript past SINGLE_CALL_CHARS.
    """
    blocks = "\n\n".join(
        f"--- summary of part {i + 1} ---\n{json.dumps(p, ensure_ascii=False, indent=1)}"
        for i, p in enumerate(parts))
    return (
        f"{INSTRUCTIONS}\n\n"
        "You are given the summaries of consecutive parts of ONE interview, "
        "each produced from its own slice of the transcript. Merge them into a "
        "single summary of the whole conversation.\n\n"
        "- Keep every distinct point. Drop only genuine duplicates, and where "
        "two parts make the same point differently, keep the fuller wording.\n"
        "- Where the parts disagree on the speaker's stance or on a section's "
        "read, judge from the weight of the points, and prefer what the "
        "speaker said later in the conversation.\n"
        "- Never invent a point that appears in none of the parts.\n"
        "- The intro should describe the whole conversation, and the ending "
        "should close it.\n\n"
        "Details the user already knows (prefer these over your own reading):\n"
        f"Fund manager: {hints.get('manager') or '(not given)'}\n"
        f"Fund house: {hints.get('amc') or '(not given)'}\n"
        f"Video title: {hints.get('title') or '(not given)'}\n\n"
        "Reply with only one JSON object of this shape:\n"
        f"{SCHEMA}\n\n"
        f"{blocks}"
    )


# ---------------------------------------------------------------- cleaning

_CUE = re.compile(r"^\s*\d{1,2}:\d{2}(?::\d{2})?\s*")
_ELAPSED = re.compile(
    r"^\d+\s+(seconds?|minutes?|hours?)(,\s*\d+\s+(seconds?|minutes?))*$", re.I)
_NOISE = re.compile(r"^\[(music|applause|laughter|foreign|inaudible)\]$", re.I)
_SPACES = re.compile(r"\s+")


def clean(raw):
    """Strip timestamps, elapsed-time lines and caption noise.

    Ported from cleanTranscript() in Appendix A.
    """
    lines = []
    for line in str(raw or "").splitlines():
        line = _CUE.sub("", line).strip()
        if not line or _ELAPSED.match(line) or _NOISE.match(line):
            continue
        lines.append(line)
    return _SPACES.sub(" ", " ".join(lines)).strip()


# Sentence ends, Devanagari danda included - the split points chunkText() uses.
_BREAKS = "।.?!"


def chunk(text, size=PART_CHARS):
    """Split a transcript into parts of at most `size`, at sentence ends.

    Ported from chunkText() in Appendix A, which splits for translation. The
    break is sought backwards from the limit so a part never ends mid-sentence
    unless the text gives it nowhere to break.
    """
    text = str(text or "")
    if len(text) <= size:
        return [text] if text else []
    parts, start = [], 0
    while start < len(text):
        if len(text) - start <= size:
            parts.append(text[start:])
            break
        window = text[start:start + size]
        cut = max(window.rfind(c) for c in _BREAKS)
        if cut < size // 2:
            cut = window.rfind(" ")
        if cut < size // 2:
            cut = size - 1
        parts.append(text[start:start + cut + 1])
        start += cut + 1
    return [p.strip() for p in parts if p.strip()]


# ---------------------------------------------------------------- normalising
# Every function below is a port of its namesake in Appendix A. The enums are
# forced rather than trusted, so a model that answers "bullish" or "overweight"
# still lands on a value the page can render.

_NONE = re.compile(r"^(not discussed|not mentioned|none|n/?a|nil|-|—)\.?$", re.I)
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_QUOTE_EDGE = re.compile(r'^["“]+|["”]+$')


def _s(v):
    return v.strip() if isinstance(v, str) else ("" if v is None else str(v))


def _txt(v):
    out = _s(v)
    return "" if _NONE.match(out) else out


def _obj(v):
    return v if isinstance(v, dict) else {}


def _arr(v):
    return v if isinstance(v, list) else []


def _list(v, limit):
    out = [_txt(x) for x in _arr(v)]
    return [x for x in out if x][:limit]


def norm_stance(v):
    v = _s(v).lower()
    if re.match(r"^(constr|bull|posit|optim)", v):
        return "constructive"
    if re.match(r"^(caut|bear|negat|pessim)", v):
        return "cautious"
    return "neutral"


def norm_sector_view(v):
    """positive | neutral | negative, read generously.

    A deliberate departure from the port. normSectorView() in Appendix A
    matches only "pos" and "neg", so a model answering "bullish on private
    banks" has its view filed as neutral - a real view quietly turned into no
    view. Its sibling normCompanyView() in the same file already reads
    bull/buy/overweight, so this is the spec made consistent with itself
    rather than overruled.
    """
    v = _s(v).lower()
    if re.match(r"^(pos|bull|buy|like|favour|favor|overweight|constructive)", v):
        return "positive"
    if re.match(r"^(neg|bear|sell|avoid|underweight|cautious)", v):
        return "negative"
    return "neutral"


def norm_company_view(v):
    v = _s(v).lower()
    if re.match(r"^(pos|bull|buy|like|favour|favor|overweight)", v):
        return "positive"
    if re.match(r"^(neg|bear|sell|avoid|underweight|cautious)", v):
        return "negative"
    if v.startswith("neu"):
        return "neutral"
    return "mentioned"


def norm_cap(v):
    v = _s(v).lower()
    if re.match(r"^(fav|over|pos|prefer)", v):
        return "favour"
    if re.match(r"^(avoid|under|neg)", v):
        return "avoid"
    if v.startswith("neut"):
        return "neutral"
    return ""


READ_SYN = {
    "macro": {
        "supportive": ["support", "tailwind", "positive", "favourable",
                       "favorable", "strong", "benign"],
        "headwind": ["headwind", "negative", "weak", "adverse", "challeng",
                     "tough"],
        "mixed": ["mix", "neutral", "balanced", "stable"],
    },
    "earnings": {
        "improving": ["improv", "accelerat", "strong", "positive", "upgrad",
                      "recover", "pick"],
        "slowing": ["weak", "slow", "decelerat", "downgrad", "negative",
                    "moderat", "soft"],
        "stable": ["stable", "steady", "neutral", "in line", "mixed", "flat"],
    },
    "valuation": {
        "expensive": ["expensive", "rich", "stretch", "overvalued", "froth",
                      "high", "elevated"],
        "cheap": ["cheap", "attractive", "undervalued", "low", "discount"],
        "fair": ["fair", "reasonable", "neutral", "in line"],
        "mixed": ["mix", "pocket", "selective", "divergen"],
    },
}

# Which way each read leans, for the coloured chip on the page.
READ_TONE = {"supportive": "up", "improving": "up", "cheap": "up",
             "mixed": "flat", "stable": "flat", "fair": "flat",
             "headwind": "down", "slowing": "down", "expensive": "down"}


def norm_read(kind, v):
    v = _s(v).lower()
    if not v or re.match(r"^not (discussed|mentioned|covered)", v) or _NONE.match(v):
        return ""
    for key, synonyms in READ_SYN[kind].items():
        if any(syn in v for syn in synonyms):
            return key
    return ""


def normalise(raw):
    """Force a model reply into the v2 shape, every field and enum."""
    r = _obj(raw)
    cap, mac = _obj(r.get("cap_view")), _obj(r.get("macro"))
    ern, val = _obj(r.get("earnings")), _obj(r.get("valuation"))
    end = _obj(r.get("ending"))
    date = _s(r.get("interview_date"))
    return {
        "version": 2,
        "fund_manager": _txt(r.get("fund_manager")),
        "amc": _txt(r.get("amc")),
        "role": _txt(r.get("role")),
        "source": _txt(r.get("source")),
        "interview_date": date if _DATE.match(date) else "",
        "headline": _txt(r.get("headline")),
        "market_stance": norm_stance(r.get("market_stance")),
        "stance_reason": _txt(r.get("stance_reason")),
        "cap_view": {
            "large": norm_cap(cap.get("large")),
            "mid": norm_cap(cap.get("mid")),
            "small": norm_cap(cap.get("small")),
            "note": _txt(cap.get("note")),
        },
        "intro": _txt(r.get("intro")),
        "macro": {"read": norm_read("macro", mac.get("read")),
                  "points": _list(mac.get("points"), 12)},
        "earnings": {"read": norm_read("earnings", ern.get("read")),
                     "points": _list(ern.get("points"), 12)},
        "valuation": {"read": norm_read("valuation", val.get("read")),
                      "points": _list(val.get("points"), 12)},
        "sectors": [
            {"sector": _txt(x.get("sector")),
             "view": norm_sector_view(x.get("view")),
             "why": _txt(x.get("why"))}
            for x in _arr(r.get("sectors"))
            if isinstance(x, dict) and _txt(x.get("sector"))
        ][:15],
        "companies": [
            {"name": _txt(x.get("name")),
             "view": norm_company_view(x.get("view")),
             "why": _txt(x.get("why"))}
            for x in _arr(r.get("companies"))
            if isinstance(x, dict) and _txt(x.get("name"))
        ][:25],
        "ending": {
            "summary": _txt(end.get("summary")),
            "risks": _list(end.get("risks"), 10),
            "changed_view": _txt(end.get("changed_view")),
            "client_talking_point": _txt(end.get("client_talking_point")),
            "quote": _QUOTE_EDGE.sub("", _txt(end.get("quote"))),
        },
        "tags": [t for t in (_txt(x).lower() for x in _arr(r.get("tags")))
                 if t][:8],
    }


def is_empty(summary):
    """Did the model actually find anything? Guards against a hollow reply."""
    body = (summary.get("macro", {}).get("points", [])
            + summary.get("earnings", {}).get("points", [])
            + summary.get("valuation", {}).get("points", []))
    return not (summary.get("headline") or body
                or summary.get("sectors") or summary.get("companies")
                or summary.get("ending", {}).get("summary"))


# ---------------------------------------------------------------- running

def _ask(prompt):
    """One model call, returning the parsed JSON object.

    Both providers go through the same JSON-reply path rather than a forced
    tool call. That is what the spec does (sample.json), it keeps the CLI and
    the API on one code path, and it sidesteps the forced tool_choice that
    current models reject.
    """
    return providers.summarise_json(prompt)


def model_label():
    if config.ANALYSIS_PROVIDER == "claude_code":
        return "claude-code:" + (config.CLAUDE_CLI_MODEL or "default")
    return config.VIDEO_SUMMARY_MODEL


def summarise_text(text, hints):
    """(summary, parts) for a transcript of any length. Never truncates."""
    text = clean(text)
    if not text:
        raise SummaryError("the transcript was empty after cleaning")

    if len(text) <= SINGLE_CALL_CHARS:
        return normalise(_ask(build_prompt(text, hints))), 1

    pieces = chunk(text, PART_CHARS)
    log.info("transcript is %d chars: summarising in %d parts",
             len(text), len(pieces))
    parts = []
    for i, piece in enumerate(pieces, 1):
        parts.append(normalise(
            _ask(build_prompt(piece, hints, part=i, of=len(pieces)))))
    if len(parts) == 1:
        return parts[0], 1
    return normalise(_ask(build_merge_prompt(parts, hints))), len(parts)


def summarise_item(item, refetch=False):
    """Fetch the transcript if needed, summarise it, store the result.

    Returns the status written: 'done', 'no_transcript' or 'failed'.
    """
    item_id = item["id"]
    try:
        text = tr.ensure(item, refetch=refetch)
    except tr.TranscriptError as exc:
        tr.save_failure(item_id, str(exc))
        _store(item_id, "no_transcript", {}, 0, 0, 0, str(exc))
        return "no_transcript"

    hints = {
        "manager": item.get("speaker_name") or item.get("managers") or "",
        "amc": item.get("house") or "",
        "title": item.get("title") or "",
    }
    try:
        summary, parts = summarise_text(text["text"], hints)
    except (providers.ProviderError, SummaryError) as exc:
        _store(item_id, "failed", {}, text["chars"], text["complete"], 0,
               str(exc))
        return "failed"
    except (ValueError, KeyError, TypeError) as exc:
        _store(item_id, "failed", {}, text["chars"], text["complete"], 0,
               f"could not read the reply: {exc}")
        return "failed"

    if is_empty(summary):
        _store(item_id, "failed", summary, text["chars"], text["complete"],
               parts, "the model returned an empty summary")
        return "failed"

    _store(item_id, "done", summary, text["chars"], text["complete"], parts, "")
    return "done"


def store_from_page(item_id, summary):
    """A summary written on the Manager views page, for a collected video.

    The page normalises the reply itself (the spec's normalizeSummary), so it
    is stored as given. The transcript's measurements are kept from the last
    fetch, since the page sends only the summary.
    """
    old = get(item_id) or {}
    _store(item_id, "done", summary, old.get("transcript_chars") or 0,
           old.get("transcript_complete", 1) if old else 1,
           old.get("parts") or 1, "")


def remove(item_id):
    """Deleted on the page: hide the summary and keep the batch from redoing it.

    The row stays, marked 'removed', because a missing row is exactly what
    the overnight run looks for - deleting it outright would bring the
    summary straight back. Summarize on the shelf card still works.
    """
    conn = db.connect()
    with conn:
        conn.execute("UPDATE video_summaries SET status = 'removed' "
                     "WHERE item_id = ?", (item_id,))
    conn.close()


def _store(item_id, status, summary, chars, complete, parts, error):
    conn = db.connect()
    with conn:
        conn.execute(
            """INSERT INTO video_summaries
                 (item_id, status, payload, headline, stance, manager, amc,
                  transcript_chars, transcript_complete, parts, model, error,
                  created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(item_id) DO UPDATE SET
                 status=excluded.status, payload=excluded.payload,
                 headline=excluded.headline, stance=excluded.stance,
                 manager=excluded.manager, amc=excluded.amc,
                 transcript_chars=excluded.transcript_chars,
                 transcript_complete=excluded.transcript_complete,
                 parts=excluded.parts, model=excluded.model,
                 error=excluded.error, created_at=excluded.created_at""",
            (item_id, status,
             json.dumps(summary, ensure_ascii=False),
             summary.get("headline", ""),
             summary.get("market_stance", "") if summary else "",
             summary.get("fund_manager", "") if summary else "",
             summary.get("amc", "") if summary else "",
             chars, int(bool(complete)), parts, model_label(),
             error, db.now_iso()))


def get(item_id):
    """The stored summary for an item, payload already parsed, or None."""
    conn = db.connect()
    row = conn.execute("SELECT * FROM video_summaries WHERE item_id = ?",
                       (item_id,)).fetchone()
    conn.close()
    if not row:
        return None
    out = dict(row)
    try:
        out["summary"] = json.loads(out["payload"] or "{}")
    except json.JSONDecodeError:
        out["summary"] = {}
    return out


def get_many(item_ids):
    """{item_id: {'status':..., 'headline':...}} for a page of cards."""
    ids = [int(i) for i in item_ids]
    if not ids:
        return {}
    conn = db.connect()
    rows = conn.execute(
        "SELECT item_id, status, headline, stance, transcript_complete, error "
        f"FROM video_summaries WHERE item_id IN ({','.join('?' * len(ids))})",
        ids).fetchall()
    conn.close()
    return {r["item_id"]: dict(r) for r in rows}


def done_ids(skip_buckets=()):
    """Item ids with a finished summary, for the static build.

    Shelves left out of the published copy are left out here too, so the build
    does not write pages nothing links to.
    """
    sql = ("SELECT v.item_id FROM video_summaries v "
           "JOIN items i ON i.id = v.item_id "
           "JOIN funds f ON f.id = i.fund_id "
           "WHERE v.status = 'done'")
    args = []
    gone = []
    for shelf in skip_buckets:
        gone.extend(config.buckets_for(shelf))
    if gone:
        sql += f" AND f.bucket NOT IN ({','.join('?' * len(gone))})"
        args = gone
    sql += " ORDER BY v.item_id"
    conn = db.connect()
    rows = conn.execute(sql, args).fetchall()
    conn.close()
    return [r["item_id"] for r in rows]


def counts():
    """How many videos are summarised, by status."""
    conn = db.connect()
    rows = conn.execute(
        "SELECT status, COUNT(*) n FROM video_summaries GROUP BY status"
    ).fetchall()
    conn.close()
    return {r["status"]: r["n"] for r in rows}
