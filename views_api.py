"""The Manager views page and the endpoints behind it (spec Appendix B).

Sarthak's localhost server.py, rebuilt on the Guardian Library: the page's
documents live in fm_store, Claude runs through providers.complete (Claude
Code on this PC, on the subscription), and transcripts come from transcript.py
- the whole transcript, the best caption track by coverage.

Reading is open to whoever can open the portal. Anything that changes data,
calls Claude or reaches out to YouTube or the web is for this PC only (or an
admin session), because the portal listens on the office network and those
calls spend this PC's Claude allowance. The spec's server refused anything
but localhost for the same reason.
"""
import ipaddress
import os
import re
from urllib.parse import urlparse

import requests
from flask import Blueprint, Response, jsonify, request, send_from_directory, session

import config
import fm_store
import providers
import transcript

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE_DIR = os.path.join(HERE, "views_page")
MAX_FETCH_BYTES = 40 * 1024 * 1024
MAX_BODY_BYTES = 60 * 1024 * 1024

bp = Blueprint("views", __name__, url_prefix="/views")


def err(status, code, message=""):
    return jsonify({"error": {"code": code, "message": message or code}}), status


# ------------------------------------------------------------------ guards

def _local_request():
    try:
        return ipaddress.ip_address(request.remote_addr or "").is_loopback
    except ValueError:
        return False


def _same_origin():
    """A browser sends Origin on POST/DELETE; it must be this portal."""
    origin = request.headers.get("Origin")
    if not origin or origin == "null":
        return True
    return urlparse(origin).netloc == request.host


def _may_change():
    return (_local_request() or session.get("admin")) and _same_origin()


def _guard_change():
    if not _may_change():
        return err(403, "forbidden",
                   "Open the portal on the office PC to make changes.")
    return None


# ------------------------------------------------------------------- page

@bp.route("/")
def page():
    return send_from_directory(PAGE_DIR, "index.html")


@bp.route("/claude-shim.js")
def shim():
    return send_from_directory(PAGE_DIR, "claude-shim.js",
                               mimetype="text/javascript")


@bp.route("/api/status")
def status():
    ok, why = providers.available()
    try:
        import youtube_transcript_api  # noqa: F401
        have_yt = True
    except ImportError:
        have_yt = False
    may = bool(_may_change())
    return jsonify({"apiKey": bool(ok and may), "transcripts": have_yt and may,
                    "provider": why if may else "", "readOnly": not may})


# --------------------------------------------------------------- documents

@bp.route("/api/db/<col>")
def collection(col):
    try:
        rev, docs = fm_store.collection(col)
    except fm_store.StoreError as e:
        return err(e.status, e.code, e.message)
    if request.args.get("rev") == str(rev):
        return jsonify({"unchanged": True, "rev": rev})
    return jsonify({"rev": rev, "docs": docs})


@bp.route("/api/db/<col>/<doc_id>", methods=["GET", "POST", "DELETE"])
def document(col, doc_id):
    try:
        if request.method == "GET":
            d = fm_store.get(col, doc_id)
            return jsonify({"exists": d is not None, "data": d})
        refused = _guard_change()
        if refused:
            return refused
        if request.method == "DELETE":
            rev = fm_store.write(col, doc_id, "delete")
        else:
            body = request.get_json(silent=True) or {}
            rev = fm_store.write(col, doc_id, body.get("op"), body.get("data"))
        return jsonify({"ok": True, "rev": rev})
    except fm_store.StoreError as e:
        return err(e.status, e.code, e.message)


@bp.route("/api/import", methods=["POST"])
def import_backup():
    refused = _guard_change()
    if refused:
        return refused
    body = request.get_json(silent=True) or {}
    try:
        counts = fm_store.import_all(body.get("collections"))
    except fm_store.StoreError as e:
        return err(e.status, e.code, e.message)
    return jsonify({"ok": True, "counts": counts})


# ----------------------------------------------------------------- Claude

@bp.route("/api/claude", methods=["POST"])
def claude():
    refused = _guard_change()
    if refused:
        return refused
    if (request.content_length or 0) > MAX_BODY_BYTES:
        return err(413, "prompt_too_large", "That is too much to send at once.")
    body = request.get_json(silent=True) or {}
    prompt = body.get("input")
    if not prompt:
        return err(400, "invalid_request", "Nothing to send.")
    images = [im for im in (body.get("images") or [])
              if isinstance(im, dict) and im.get("data")][:8]
    tier = "quick" if body.get("modelTier") == "quick" else ""
    try:
        out = providers.complete(prompt, images=images, tier=tier)
    except providers.ProviderError as e:
        status = 429 if e.code == "rate_limited" else 502
        payload = {"code": e.code, "message": str(e)}
        if e.reason:
            payload["reason"] = e.reason
        return jsonify({"error": payload}), status
    return jsonify(out)


# ------------------------------------------------------------- transcripts

YT_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


@bp.route("/api/transcript")
def fetch_transcript():
    refused = _guard_change()
    if refused:
        return refused
    vid = request.args.get("v", "")
    if not YT_ID.match(vid):
        return err(400, "invalid_request", "That isn’t a YouTube video id.")
    item = fm_store._item_for(vid)
    url = f"https://www.youtube.com/watch?v={vid}"
    try:
        got = transcript.fetch(url, (item or {}).get("duration_secs"))
    except transcript.Blocked as e:
        return err(429, "yt_blocked", str(e))
    except transcript.NoCaptions as e:
        code = "video_unavailable" if "private" in str(e) else "no_captions"
        return err(404, code, str(e))
    except transcript.TranscriptError as e:
        return err(502, "transcript_failed", str(e))
    chosen = got["chosen"]
    if item:
        # Keep the library's own record of the input in step: the shelf's
        # summary page reports coverage from here.
        transcript.save(item["id"], chosen, got["offered"])
    lang = chosen["lang"] or ""
    return jsonify({
        "text": chosen["text"],
        "language": "hi" if lang.startswith("hi") else lang,
        "title": (item or {}).get("title", ""),
        "channel": (item or {}).get("author", ""),
        "coverage": chosen["coverage"],
        "generated": chosen["generated"],
    })


# ---------------------------------------------------------- factsheet fetch

def _public_host(host):
    """Refuse addresses inside the office network - this is for factsheets."""
    import socket
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast):
            return False
    return True


@bp.route("/api/fetch")
def fetch_file():
    refused = _guard_change()
    if refused:
        return refused
    url = request.args.get("url", "")
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        return err(400, "bad_url", "Give a full http(s) link.")
    if not _public_host(p.hostname):
        return err(400, "bad_url", "That address isn’t on the public internet.")
    try:
        # Redirects are followed by hand so each hop gets the same check - a
        # public link must not bounce the portal onto the office network.
        for _hop in range(5):
            r = requests.get(url, timeout=config.HTTP_TIMEOUT, stream=True,
                             headers={"User-Agent": "Mozilla/5.0 (Guardian Library)"},
                             allow_redirects=False)
            if r.status_code not in (301, 302, 303, 307, 308):
                break
            url = requests.compat.urljoin(url, r.headers.get("location", ""))
            nxt = urlparse(url)
            if nxt.scheme not in ("http", "https") or not _public_host(nxt.hostname or ""):
                return err(400, "bad_url", "That link redirects somewhere it shouldn’t.")
        else:
            return err(502, "fetch_failed", "Too many redirects.")
        r.raise_for_status()
        data = b""
        for chunk in r.iter_content(64 * 1024):
            data += chunk
            if len(data) > MAX_FETCH_BYTES:
                return err(413, "fetch_failed", "That file is too large.")
    except requests.RequestException as e:
        return err(502, "fetch_failed", str(e)[:200])
    return Response(data, mimetype=r.headers.get("content-type",
                                                  "application/octet-stream"))
