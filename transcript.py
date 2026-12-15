"""Pull the whole transcript of a YouTube video, and prove that it is whole.

The portal this was ported from cut every transcript to 180,000 UTF-8 bytes
before the model ever saw it. That cap came from its storage - a claude.ai
artifact limits one document to 256 KiB - but it was applied to the model's
input, and it counts bytes rather than characters. Devanagari costs three
bytes a character where Latin costs one, so the same cap gave a Hindi
interview a third of the room: measured against this library, a 113-minute
Marcellus interview in Hindi lost 30% of what was said, a Helios one 17%, a
PPFAS one 14%, while a 168-minute English interview fitted with room to spare.
That is the "sometimes only part of it" Rishabh was seeing - not random, just
every Hindi transcript past about seventy minutes.

Nothing here truncates. SQLite has no 256 KiB document limit and the models
have a million tokens of context, so the whole transcript is stored and the
whole transcript is summarised. What this module does instead is *measure*:
it reads the last caption's end time, compares it with the video's real
length, and records the ratio. A transcript that genuinely stops early -
because the captions themselves stop early - then says so on the page rather
than passing for complete.
"""
import logging
import re

import config
import db

log = logging.getLogger("transcript")

# Which caption track to reach for first, all else being equal. English wins
# because the summary is written in English and a clean English source needs
# no translation step; Hindi and the regional languages follow because a fund
# manager interview in them is still worth reading. The prompt handles Hindi
# and Hinglish input directly, so a Hindi track is a good outcome, not a
# fallback - this order only breaks ties.
PREFERRED_LANGS = ["en", "en-IN", "en-US", "en-GB", "hi", "hi-IN",
                   "gu", "mr", "ta", "te", "kn", "bn"]

# Below this share of the video's length, the captions themselves stopped
# early and the summary should say so.
COMPLETE_ENOUGH = 0.90


class TranscriptError(RuntimeError):
    """No transcript could be had for this video."""


class NoCaptions(TranscriptError):
    """The video has no caption track at all. Not worth retrying."""


class Blocked(TranscriptError):
    """YouTube is refusing transcript downloads from this machine for now."""


def video_id(url):
    """The YouTube id in a watch, youtu.be or shorts URL, or '' if there is none."""
    if not url:
        return ""
    for pattern in (r"[?&]v=([A-Za-z0-9_-]{11})",
                    r"youtu\.be/([A-Za-z0-9_-]{11})",
                    r"/shorts/([A-Za-z0-9_-]{11})",
                    r"/embed/([A-Za-z0-9_-]{11})"):
        found = re.search(pattern, url)
        if found:
            return found.group(1)
    return ""


def _lang_rank(code):
    """Position in PREFERRED_LANGS, or one past the end for anything else."""
    code = (code or "").lower()
    if code in PREFERRED_LANGS:
        return PREFERRED_LANGS.index(code)
    # 'en-AU' should rank with 'en' rather than with the unknowns.
    base = code.split("-")[0]
    if base in PREFERRED_LANGS:
        return PREFERRED_LANGS.index(base)
    return len(PREFERRED_LANGS)


def measure(snippets, duration_secs):
    """Turn raw caption snippets into text plus a coverage reading.

    Coverage is the last caption's end time over the video's length. It is the
    only honest way to tell a transcript that covers the whole interview from
    one that stops at the twenty-minute mark, and it costs nothing to compute
    because the timings come with the captions.
    """
    parts = []
    end = 0.0
    for snip in snippets:
        if isinstance(snip, dict):
            text, start, dur = (snip.get("text", ""), snip.get("start", 0),
                                snip.get("duration", 0))
        else:
            text = getattr(snip, "text", "") or ""
            start = getattr(snip, "start", 0) or 0
            dur = getattr(snip, "duration", 0) or 0
        if text:
            parts.append(text.replace("\n", " ").strip())
        end = max(end, float(start) + float(dur))

    text = "\n".join(p for p in parts if p).strip()
    coverage = 0.0
    if duration_secs and end:
        # A caption can run a shade past the cut, so hold this at 1.0.
        coverage = min(1.0, end / float(duration_secs))
    return {
        "text": text,
        "chars": len(text),
        "bytes": len(text.encode("utf-8")),
        "last_caption_secs": int(end),
        "coverage": round(coverage, 4),
    }


def rank_candidates(listing):
    """Order the offered tracks by which is most likely to be the good one.

    Judged on metadata alone - language and whether it was machine-made -
    because each track costs a request to download and YouTube rate-limits
    hard. Measuring every track to compare them, which is what the first cut
    of this did, got this machine IP-blocked inside a single afternoon.
    """
    out = []
    for track in listing:
        code = getattr(track, "language_code", "") or ""
        out.append((_lang_rank(code),
                    bool(getattr(track, "is_generated", False)),
                    track))
    out.sort(key=lambda t: (t[0], t[1]))
    return [t[2] for t in out]


def choose(tracks):
    """The best of several already-measured tracks.

    Coverage first - a complete auto-generated track beats a manual one that
    covers only the opening titles, and channels really do upload partial
    captions - then human over machine, then language, then length. Rounding
    the coverage puts near-ties on the later keys instead of letting a
    half-percent decide.
    """
    if not tracks:
        return None
    return sorted(
        tracks,
        key=lambda t: (-round(t["coverage"], 2), t["generated"],
                       _lang_rank(t["lang"]), -t["chars"]),
    )[0]


def fetch(url, duration_secs=None, max_tracks=3):
    """The best transcript YouTube will give for this video, measured.

    Tracks are tried in the order rank_candidates puts them and the walk stops
    as soon as one covers the whole video, so the usual video costs two
    requests: one to list, one to download. A track that stops early sends it
    on to the next candidate, which is how a partial manual caption gets
    passed over for the complete machine one.

    Returns {'chosen': {...}, 'tracks': [...], 'offered': n}.
    """
    vid = video_id(url)
    if not vid:
        raise TranscriptError(f"not a YouTube video URL: {url!r}")

    try:
        import youtube_transcript_api as yta
    except ImportError:
        raise TranscriptError(
            "youtube-transcript-api is not installed. "
            "Run: .venv/Scripts/pip install youtube-transcript-api")

    def _errors(*names):
        return tuple(getattr(yta, n) for n in names if hasattr(yta, n))

    blocked = _errors("IpBlocked", "RequestBlocked", "TooManyRequests",
                      "PoTokenRequired")
    missing = _errors("NoTranscriptFound", "TranscriptsDisabled",
                      "NoTranscriptAvailable")
    gone = _errors("VideoUnavailable", "VideoUnplayable", "AgeRestricted",
                   "InvalidVideoId")

    def _blocked(exc):
        return Blocked(
            "YouTube is blocking transcript downloads from this machine for "
            f"now ({type(exc).__name__}). It lifts on its own - try later.")

    api = yta.YouTubeTranscriptApi()
    try:
        listing = list(api.list(vid))
    except blocked as exc:
        raise _blocked(exc)
    except missing:
        raise NoCaptions("This video has no captions.")
    except gone:
        raise NoCaptions("This video is private, removed or age-restricted.")
    except Exception as exc:
        raise TranscriptError(f"{type(exc).__name__}: {exc}")

    candidates = rank_candidates(listing)
    if not candidates:
        raise NoCaptions("This video has no captions.")

    measured = []
    for track in candidates[:max_tracks]:
        try:
            fetched = track.fetch()
        except blocked as exc:
            if measured:
                break          # keep what we have rather than lose the lot
            raise _blocked(exc)
        except Exception as exc:
            log.debug("track %s on %s would not fetch: %s",
                      getattr(track, "language_code", "?"), vid, exc)
            continue
        got = measure(getattr(fetched, "snippets", fetched), duration_secs)
        if not got["text"]:
            continue
        got.update({
            "lang": getattr(fetched, "language_code", track.language_code),
            "generated": bool(getattr(track, "is_generated", False)),
        })
        measured.append(got)
        # Good enough, and no reason to spend another request.
        if got["coverage"] >= COMPLETE_ENOUGH or not duration_secs:
            break

    if not measured:
        raise NoCaptions("This video has no readable captions.")

    return {"chosen": choose(measured), "tracks": measured,
            "offered": len(candidates)}


# ---------------------------------------------------------------- storage

def save(item_id, chosen, tracks_seen=1):
    """Keep the transcript whole, with the reading that says it is whole."""
    complete = (chosen["coverage"] >= COMPLETE_ENOUGH
                or not chosen["coverage"])   # unknown duration: don't cry wolf
    conn = db.connect()
    with conn:
        conn.execute(
            """INSERT INTO transcripts
                 (item_id, text, lang, generated, chars, bytes, coverage,
                  last_caption_secs, complete, tracks_seen, fetched_at, error)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,'')
               ON CONFLICT(item_id) DO UPDATE SET
                 text=excluded.text, lang=excluded.lang,
                 generated=excluded.generated, chars=excluded.chars,
                 bytes=excluded.bytes, coverage=excluded.coverage,
                 last_caption_secs=excluded.last_caption_secs,
                 complete=excluded.complete, tracks_seen=excluded.tracks_seen,
                 fetched_at=excluded.fetched_at, error=''""",
            # The words themselves are not kept in the published database:
            # they go to data/private.db below, which is never committed.
            (item_id, "", chosen["lang"],
             int(chosen["generated"]), chosen["chars"], chosen["bytes"],
             chosen["coverage"], chosen["last_caption_secs"],
             int(complete), tracks_seen, db.now_iso()))
    conn.close()
    _keep_private(item_id, chosen["text"], chosen["lang"])
    return complete


def _ytid_of(item_id):
    item = db.get_item(item_id)
    return video_id(item["url"]) if item else ""


def _keep_private(item_id, text, lang):
    """Store the words where the Manager views page's Transcripts tab reads them."""
    import fm_store
    ytid = _ytid_of(item_id)
    if ytid and text:
        fm_store.write("transcripts", ytid, "set", {
            "text": text, "lang": "hi" if lang.startswith("hi") else lang,
            "savedAt": db.now_iso(), "source": "youtube-captions"})


def private_text(item_id):
    """The words of a transcript, from the private store, or ''."""
    import fm_store
    ytid = _ytid_of(item_id)
    doc = fm_store.get("transcripts", ytid) if ytid else None
    return (doc or {}).get("text", "")


def save_failure(item_id, message):
    """Record why a video has no transcript, so it is not retried blindly."""
    conn = db.connect()
    with conn:
        conn.execute(
            """INSERT INTO transcripts
                 (item_id, text, lang, generated, chars, bytes, coverage,
                  last_caption_secs, complete, tracks_seen, fetched_at, error)
               VALUES (?,'','',0,0,0,0,0,0,0,?,?)
               ON CONFLICT(item_id) DO UPDATE SET
                 error=excluded.error, fetched_at=excluded.fetched_at""",
            (item_id, db.now_iso(), str(message)[:500]))


def get(item_id):
    """The stored transcript for an item, or None."""
    conn = db.connect()
    row = conn.execute("SELECT * FROM transcripts WHERE item_id = ?",
                       (item_id,)).fetchone()
    conn.close()
    if not row:
        return None
    out = dict(row)
    if not out["text"]:
        out["text"] = private_text(item_id)
    return out


def forget_text():
    """Drop the words of every stored transcript before anything is published.

    The database is committed to a public GitHub repository, and a transcript
    is someone else's speech, word for word, from someone else's channel. The
    summary is what the site needs; once it exists the text has done its job,
    and a transcript whose summary failed or was interrupted is no different -
    it gets fetched again on the retry.
    What is kept - language, length, coverage, whether it was complete - is
    the record of how good the input was, which is what the summary page
    shows. ensure() fetches the text again if a video is ever re-summarised.

    VACUUM matters as much as the UPDATE: SQLite leaves deleted text sitting
    in freed pages of the file, where anyone with the file can still read it.
    """
    conn = db.connect()
    n = conn.execute(
        "UPDATE transcripts SET text = '' WHERE text != ''").rowcount
    conn.commit()
    conn.close()
    if n:
        conn = db.connect()
        conn.isolation_level = None
        # VACUUM first, then checkpoint. In WAL mode VACUUM writes the clean
        # copy into the -wal file; the main file - the one git commits - keeps
        # the old pages, deleted text and all, until a checkpoint copies the
        # clean pages over them. Checkpointing first does nothing useful.
        conn.execute("VACUUM")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()
    return n


def ensure(item, refetch=False):
    """The transcript for an item, fetching it if we do not have it yet.

    Raises TranscriptError when there is nothing to be had, so the caller can
    record the reason against the video instead of silently summarising air.
    """
    have = get(item["id"])
    if have and have["text"] and not refetch:
        return have
    if have and have["error"] and not refetch:
        raise TranscriptError(have["error"])

    got = fetch(item["url"], item.get("duration_secs"))
    chosen = got["chosen"]
    save(item["id"], chosen, got["offered"])
    log.info("transcript for %s: %s%s, %d chars, %.0f%% of the video",
             item["id"], chosen["lang"],
             " (auto)" if chosen["generated"] else "",
             chosen["chars"], chosen["coverage"] * 100)
    return get(item["id"])
