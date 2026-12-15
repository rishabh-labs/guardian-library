"""The document store behind the Manager views page.

Sarthak's page (the spec's Appendix A) was written against a document
database: collections of JSON documents keyed by id, read whole and written
one document at a time. Its own server kept them in a single JSON file. Here
they map onto the Guardian Library's database instead, so the page and the
rest of the portal see the same facts:

  videos        Every finished video summary the library already holds, keyed
                by YouTube id, built from `video_summaries` + `items`. A video
                added on the page that the collectors never found is kept as a
                document of its own. Writing a video the library does know
                writes its summary back into `video_summaries`, so the shelf
                card and its summary page change with it.
  portfolios    Plain documents (factsheet extractions for Say vs hold).
  checks        Plain documents (the Say vs hold verdicts).
  config        Plain documents; `watchlist` starts as the managers of the
                funds on the Strategies and Knowledge Centre shelves until it
                is edited on the page.
  transcripts   Kept in data/private.db, which is never committed. The words
  translations  of an interview are someone else's speech, verbatim, and the
                repository is public; the summary is what gets published.

The page polls each collection every three seconds with the revision it last
saw, so `rev()` has to be cheap and has to change whenever anything the page
would show changes - including a summary written by the overnight batch,
which never goes through this module at all.
"""
import json
import os
import re
import sqlite3
import zlib
from datetime import datetime

import config
import db

PUBLIC = ("videos", "portfolios", "checks", "config")
PRIVATE = ("transcripts", "translations")
COLLECTIONS = PUBLIC + PRIVATE
NAME_RE = re.compile(r"^[A-Za-z0-9_\-.~:@+]{1,200}$")

DOC_TABLES = """
CREATE TABLE IF NOT EXISTS fm_docs (
    col TEXT NOT NULL,
    id TEXT NOT NULL,
    data TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (col, id)
);
CREATE TABLE IF NOT EXISTS fm_revs (
    col TEXT PRIMARY KEY,
    rev INTEGER NOT NULL DEFAULT 0
);
"""


class StoreError(Exception):
    """A request the store refuses; `code` matches the page's error codes."""

    def __init__(self, status, code, message=""):
        super().__init__(message or code)
        self.status, self.code, self.message = status, code, message or code


# ------------------------------------------------------------- connections

def private_path():
    return os.path.join(config.DATA_DIR, "private.db")


def _private():
    os.makedirs(config.DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(private_path(), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript(DOC_TABLES)
    return conn


def _conn(col):
    return db.connect() if col in PUBLIC else _private()


def _check(col, doc_id=None):
    if col not in COLLECTIONS:
        raise StoreError(400, "invalid_request", f"Unknown collection {col!r}.")
    if doc_id is not None and not NAME_RE.match(str(doc_id)):
        raise StoreError(400, "invalid_request", "Bad name.")


# --------------------------------------------------------------- raw docs

def _raw_all(col):
    conn = _conn(col)
    rows = conn.execute("SELECT id, data FROM fm_docs WHERE col = ?",
                        (col,)).fetchall()
    conn.close()
    return {r["id"]: json.loads(r["data"]) for r in rows}


def _raw_get(col, doc_id):
    conn = _conn(col)
    row = conn.execute("SELECT data FROM fm_docs WHERE col = ? AND id = ?",
                       (col, doc_id)).fetchone()
    conn.close()
    return json.loads(row["data"]) if row else None


def _raw_put(col, doc_id, data):
    conn = _conn(col)
    with conn:
        conn.execute(
            "INSERT INTO fm_docs (col, id, data, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(col, id) DO UPDATE SET data = excluded.data, "
            "updated_at = excluded.updated_at",
            (col, doc_id, json.dumps(data, ensure_ascii=False), db.now_iso()))
    conn.close()


def _raw_delete(col, doc_id):
    conn = _conn(col)
    with conn:
        conn.execute("DELETE FROM fm_docs WHERE col = ? AND id = ?",
                     (col, doc_id))
    conn.close()


def _bump(col):
    conn = _conn(col)
    with conn:
        conn.execute("INSERT INTO fm_revs (col, rev) VALUES (?, 1) "
                     "ON CONFLICT(col) DO UPDATE SET rev = rev + 1", (col,))
    conn.close()


def _counter(col):
    conn = _conn(col)
    row = conn.execute("SELECT rev FROM fm_revs WHERE col = ?",
                       (col,)).fetchone()
    conn.close()
    return row["rev"] if row else 0


# ----------------------------------------------------------- the library

def _video_id(url):
    import transcript
    return transcript.video_id(url or "")


def _item_for(ytid):
    """The collected item for a YouTube id, or None."""
    conn = db.connect()
    rows = conn.execute(
        "SELECT * FROM items WHERE kind IN ('video', 'podcast') "
        "AND url LIKE ?", (f"%{ytid}%",)).fetchall()
    conn.close()
    for r in rows:
        if _video_id(r["url"]) == ytid:
            return dict(r)
    return None


_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _library_videos():
    """{ytid: doc} for every finished summary the library holds."""
    conn = db.connect()
    rows = conn.execute(
        """SELECT v.*, i.url, i.title, i.published_at, i.author,
                  f.house, t.lang, t.chars AS t_chars, t.fetched_at AS t_at
             FROM video_summaries v
             JOIN items i ON i.id = v.item_id
             LEFT JOIN funds f ON f.id = i.fund_id
             LEFT JOIN transcripts t ON t.item_id = v.item_id
            WHERE v.status = 'done'""").fetchall()
    conn.close()
    out = {}
    for r in rows:
        ytid = _video_id(r["url"])
        if not ytid:
            continue
        try:
            summary = json.loads(r["payload"] or "{}")
        except ValueError:
            summary = {}
        idate = str(summary.get("interview_date") or "")
        lang = (r["lang"] or "").split("-")[0]
        doc = {
            "videoId": ytid,
            "url": r["url"],
            "title": r["title"] or "",
            "manager": summary.get("fund_manager") or r["manager"] or "",
            "amc": summary.get("amc") or r["amc"] or r["house"] or "",
            "date": idate if _DATE.match(idate) else (r["published_at"] or "")[:10],
            "stance": summary.get("market_stance") or r["stance"] or "",
            # The spec flags a transcript it had to cut. Nothing is cut here
            # any more; a transcript whose captions stop early is a different
            # thing, and the summary page says so in its own words.
            "transcriptCut": False,
            "addedAt": r["created_at"],
            "itemId": r["item_id"],
            "summary": summary,
        }
        if r["t_chars"]:
            doc["transcriptInfo"] = {
                "has": True, "lang": "hi" if lang == "hi" else (lang or "en"),
                "english": lang in ("en", ""),
                "words": int(r["t_chars"] / 6), "savedAt": r["t_at"] or ""}
        out[ytid] = doc
    return out


def _videos():
    docs = _library_videos()
    for ytid, extra in _raw_all("videos").items():
        if ytid in docs:
            # An edit made on the page: the corrected manager, date or title
            # wins over what the collector recorded. The summary itself lives
            # in video_summaries and is never overridden from here.
            extra = {k: v for k, v in extra.items() if k != "summary"}
            docs[ytid].update(extra)
        else:
            docs[ytid] = extra
    return docs


def _watchlist_from_funds():
    """The managers on our shelves, as the page's watchlist document.

    Strategies first (the products held and exited), then the Knowledge
    Centre (managers followed to learn from) - the same people the
    collectors already watch, so the list is right on day one.
    """
    conn = db.connect()
    rows = []
    for shelf in ("strategies", "knowledge"):
        buckets = config.buckets_for(shelf)
        rows += conn.execute(
            f"SELECT name, house, managers FROM funds WHERE active = 1 AND "
            f"bucket IN ({','.join('?' * len(buckets))}) ORDER BY house, name",
            buckets).fetchall()
    conn.close()
    seen, managers = set(), []
    for r in rows:
        for name in re.split(r"[,;/&]| and ", r["managers"] or ""):
            name = name.strip()
            key = re.sub(r"[^a-z]", "", name.lower())
            if not name or key in seen:
                continue
            seen.add(key)
            managers.append({"name": name, "firm": r["house"] or "",
                             "role": r["name"] or ""})
    return {"managers": managers, "updatedAt": "", "source": "shelves"}


def _config():
    docs = _raw_all("config")
    if "watchlist" not in docs:
        docs["watchlist"] = _watchlist_from_funds()
    return docs


def _fingerprint(col):
    """Something that changes whenever the virtual part of a collection does."""
    if col == "videos":
        conn = db.connect()
        r = conn.execute(
            "SELECT COUNT(*) n, MAX(created_at) m, SUM(LENGTH(payload)) s "
            "FROM video_summaries WHERE status = 'done'").fetchone()
        conn.close()
        return f"{r['n']}|{r['m']}|{r['s']}"
    if col == "config":
        conn = db.connect()
        r = conn.execute("SELECT COUNT(*) n, GROUP_CONCAT(managers) m "
                         "FROM funds WHERE active = 1").fetchone()
        conn.close()
        return f"{r['n']}|{zlib.crc32((r['m'] or '').encode())}"
    return ""


# ------------------------------------------------------------- public API

def rev(col):
    _check(col)
    return zlib.crc32(f"{_counter(col)}|{_fingerprint(col)}".encode())


def collection(col):
    """(rev, {id: doc}) - the whole collection, as the page reads it."""
    _check(col)
    if col == "videos":
        docs = _videos()
    elif col == "config":
        docs = _config()
    else:
        docs = _raw_all(col)
    return rev(col), docs


def get(col, doc_id):
    _check(col, doc_id)
    if col in ("videos", "config"):
        return collection(col)[1].get(doc_id)
    return _raw_get(col, doc_id)


def write(col, doc_id, op, data=None):
    """Apply a set, update or delete; returns the collection's new rev."""
    _check(col, doc_id)
    if op not in ("set", "update", "delete"):
        raise StoreError(400, "invalid_request", "Unknown change.")
    if op != "delete" and not isinstance(data, dict):
        raise StoreError(400, "invalid_request", "Bad change.")
    if op == "update":
        current = get(col, doc_id)
        if current is None:
            raise StoreError(404, "not_found", "That item no longer exists.")
        current.update(data)
        data = current
    if col == "videos":
        _write_video(doc_id, op, data)
    elif op == "delete":
        _raw_delete(col, doc_id)
    else:
        _raw_put(col, doc_id, data)
    _bump(col)
    return rev(col)


def _write_video(ytid, op, data):
    import video_summary
    item = _item_for(ytid)
    if op == "delete":
        _raw_delete("videos", ytid)
        if item:
            video_summary.remove(item["id"])
        return
    data = dict(data)
    data.pop("itemId", None)
    if item:
        summary = data.get("summary")
        if isinstance(summary, dict) and summary:
            video_summary.store_from_page(item["id"], summary)
        extra = {k: v for k, v in data.items() if k != "summary"}
        _raw_put("videos", ytid, extra)
    else:
        _raw_put("videos", ytid, data)


# ----------------------------------------------------------- backup/import

def export_public():
    """The collections the published page reads - nothing private."""
    return {col: collection(col)[1] for col in PUBLIC}


def import_all(collections):
    """Merge a backup in the spec's format; the backup's copy wins on a clash.

    Both databases are copied aside first, the same safety net the spec's
    server keeps (data/backups/before-import-*).
    """
    if not isinstance(collections, dict):
        raise StoreError(400, "invalid_request", "That isn't a library backup.")
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
    backups = os.path.join(config.DATA_DIR, "backups")
    os.makedirs(backups, exist_ok=True)
    for path in (config.DB_PATH, private_path()):
        if os.path.exists(path):
            src = sqlite3.connect(path)
            dst = sqlite3.connect(os.path.join(
                backups, f"before-import-{stamp}-{os.path.basename(path)}"))
            src.backup(dst)
            dst.close()
            src.close()
    counts = {}
    for col in COLLECTIONS:
        docs = collections.get(col)
        if not isinstance(docs, dict):
            continue
        n = 0
        for doc_id, doc in docs.items():
            if isinstance(doc, dict) and NAME_RE.match(str(doc_id)):
                write(col, str(doc_id), "set", doc)
                n += 1
        counts[col] = n
    return counts
