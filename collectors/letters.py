"""Letter collectors for sites the older kinds could not read.

collect_page_pdfs_rel - like collect_page_pdfs, but also picks up PDF paths
written RELATIVE to the site (DSP keeps its whole library in embedded JSON as
"raw_file":"cms-content/insights_and_downloads/..._dspnetra-july-26.pdf",
ICICI as "/blob/knowledgecentre/...pdf"), and reads the month out of
filenames the strict regexes miss ("dspnetra-5thnov26.pdf").
"""
import re
from urllib.parse import urljoin, urlparse, unquote

from . import util
from .newsletters import (_source_filters, _passes_filters,
    _title_from_slug, COMPLIANCE_DOC, period_from_text, period_from_month_only,
    period_to_date, url_ok, _one_per_period, MONTHS)

ANY_PDF = re.compile(r'''["'(=]\s*((?:https?:)?[^"'\s<>()]*?\.pdf)\b''', re.I)
MONTH_RE = "|".join(sorted(MONTHS, key=len, reverse=True))
# Looser than newsletters.PERIOD_WORD_SHORT: "dspnetra-5thnov26" has a
# letter right before the month. Only used on filenames, already unquoted.
LOOSE = re.compile(rf"({MONTH_RE})[\s\-_]*((?:20)?2\d)(?!\d)", re.I)


def loose_period(text):
    for m in LOOSE.finditer(text or ""):
        y = int(m.group(2)); y = y if y > 100 else 2000 + y
        if 2015 <= y <= 2030:
            return f"{y:04d}-{MONTHS[m.group(1).lower()]:02d}"
    return None


def _get(url, **kw):
    # Certificates are always checked. A site whose certificate chain is
    # broken (dea.gov.in) is left out rather than read without verification.
    return util.fetch(url, **kw)


def _pdf_ok(url, _cache={}):
    """Downloadable AND not an HTML soft-404 (url_ok accepts any 200)."""
    if url not in _cache:
        try:
            r = _get(url, stream=True, timeout=25)
            ctype = r.headers.get("content-type", "").lower()
            head = next(r.iter_content(8), b"")
            r.close()
            # RBI serves real PDFs as text/html, so sniff the bytes too.
            _cache[url] = head.startswith(b"%PDF") or "html" not in ctype
        except Exception:
            _cache[url] = False
    return _cache[url]


_FULL_MONTHS = ["January", "February", "March", "April", "May", "June", "July",
                "August", "September", "October", "November", "December"]


def _month_name(period):
    """'2026-12' -> 'December 2026'."""
    y, m = period.split("-")
    return f"{_FULL_MONTHS[int(m) - 1]} {y}"


def collect_page_pdfs_rel(source):
    base = source["value"]
    html = _get(base).text.replace(r"\/", "/")
    window = util.window_days(source)
    include_re, exclude_re = _source_filters(source)
    p = urlparse(base)
    # Paths inside embedded JSON ("cms-content/...") are site-root relative.
    root = source.get("pdf_base") or f"{p.scheme}://{p.netloc}/"
    seen, out = set(), []
    for m in ANY_PDF.finditer(html):
        raw = m.group(1)
        url = urljoin(root if not raw.startswith("/") else base, raw)
        if url in seen:
            continue
        seen.add(url)
        filename = unquote(urlparse(url).path.rsplit("/", 1)[-1])
        if not _passes_filters(filename, include_re, exclude_re):
            continue
        title = _title_from_slug(url)
        if COMPLIANCE_DOC.search(title):
            continue
        period = (period_from_text(filename) or loose_period(filename)
                  or period_from_month_only(filename))
        if period and source.get("label"):
            title = f"{source['label']} {_month_name(period)}"
        if not period and (source.get("include_re") or "").strip():
            # RBI names the bulletin 0BUL24122026<hash>.PDF; the month is in
            # the text printed beside the link instead.
            near = re.sub(r"<[^>]+>", " ", html[max(0, m.start() - 800):m.end() + 800])
            period = period_from_text(near)
            if period:
                title = f"{source.get('label') or ''} {_month_name(period)}".strip()
        if not period:
            continue
        published = period_to_date(period)
        if util.too_old(published, window):
            continue
        if not _pdf_ok(url):
            continue
        out.append({"fund_id": source["fund_id"], "source_id": source["id"],
                    "kind": "newsletter", "title": title[:300], "url": url,
                    "canonical_url": util.canonicalise(url), "thumbnail": "",
                    "author": source.get("label") or urlparse(base).netloc,
                    "summary": "", "published_at": published, "period": period})
    if source.get("one_per_period"):
        out = _one_per_period(out)
    return out


PDF_ABS = re.compile(r'''https?://[^"'\s<>]+?\.pdf''', re.I)


def collect_listing_then_pdf(source):
    """Listing page of HTML posts, each of which carries the letter as a PDF.

    Runs the ordinary newsletter_page scrape (so the title and month come from
    the listing, which is where they are reliable), then opens each post and
    swaps its URL for the first PDF on it whose filename passes include_re /
    exclude_re. Posts with no PDF are kept as HTML unless source['pdf_only'].
    Ambit /newsletter/ and Abakkus WWAS work this way.
    """
    from .newsletters import collect_newsletter_page
    if re.search(r"/(rss|feed)/?$", source["value"]):
        from .news import collect_rss
        # Fetched here, with a timeout: feedparser left to itself has none,
        # and one slow feed held a whole run for minutes.
        body = util.fetch(source["value"]).content
        items = collect_rss(dict(source, value=body))   # dates come from the feed
        for it in items:
            it["kind"] = "newsletter"
            it["period"] = (it.get("published_at") or "")[:7]
    else:
        items = collect_newsletter_page(source)
    include_re, exclude_re = _source_filters(source)
    out = []
    for item in items:
        if item["url"].lower().endswith(".pdf"):
            out.append(item)
            continue
        try:
            page = util.fetch(item["url"]).text.replace(r"\/", "/")
        except Exception:
            continue
        pdf = None
        for m in PDF_ABS.finditer(page):
            name = unquote(urlparse(m.group(0)).path.rsplit("/", 1)[-1])
            if _passes_filters(name, include_re, exclude_re) and \
                    not COMPLIANCE_DOC.search(name):
                pdf = m.group(0)
                break
        if pdf:
            item = dict(item, url=pdf, canonical_url=util.canonicalise(pdf))
        elif source.get("pdf_only"):
            continue
        out.append(item)
    return out


def collect_pattern_get(source):
    """newsletter_pattern, but (a) falls back to a streamed GET when HEAD is
    refused - ABSL's CDN answers HEAD with 404 for files that GET serves - and
    (b) accepts {Mon}/{Month} for case-sensitive hosts. Only months inside the
    window are tried, so a weekly run makes ~3 requests per source."""
    from datetime import datetime, timezone
    import requests
    template = source["value"]
    window = util.window_days(source)
    now = datetime.now(timezone.utc)
    names = ["", "january", "february", "march", "april", "may", "june", "july",
             "august", "september", "october", "november", "december"]
    out = []
    for back in range(max(1, window // 30) + 1):
        month, year = now.month - back, now.year
        while month <= 0:
            month += 12
            year -= 1
        n = names[month]
        url = template.format(month=n, mon=n[:3], Month=n.title(),
                              Mon=n[:3].title(), mm=f"{month:02d}", yyyy=year,
                              yy=f"{year % 100:02d}")
        ok = False
        try:
            r = util.SESSION.head(url, timeout=20, allow_redirects=True)
            ok = r.status_code == 200 and ("html" not in r.headers.get("content-type", "") or not url.lower().endswith(".pdf"))
            if not ok:
                r = util.SESSION.get(url, timeout=25, stream=True)
                ok = r.status_code == 200 and ("html" not in r.headers.get("content-type", "") or not url.lower().endswith(".pdf"))
                r.close()
        except requests.RequestException:
            ok = False
        if not ok:
            continue
        period = f"{year:04d}-{month:02d}"
        out.append({"fund_id": source["fund_id"], "source_id": source["id"],
                    "kind": "newsletter",
                    "title": f"{source.get('label') or 'Newsletter'} — {n.title()} {year}",
                    "url": url, "canonical_url": util.canonicalise(url),
                    "thumbnail": "", "author": source.get("label") or urlparse(url).netloc,
                    "summary": "", "published_at": period_to_date(period), "period": period})
    return out
