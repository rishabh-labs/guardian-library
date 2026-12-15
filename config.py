"""Configuration. Everything overridable by environment variable so the same
code runs locally and on the cloud host without edits."""
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_dotenv():
    """Read a local .env if present. Real environment variables always win, so
    the cloud host's settings are never overridden by a stray committed file."""
    path = os.path.join(BASE_DIR, ".env")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


_load_dotenv()

# On Render/Railway point DATA_DIR at the mounted persistent disk (e.g. /data)
# so the database survives redeploys.
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(BASE_DIR, "data"))
DB_PATH = os.path.join(DATA_DIR, "library.db")

# YouTube Data API key. Optional: without it, channel uploads still work (they
# come from free RSS feeds) but keyword searches for manager appearances on
# third-party channels are skipped.
YOUTUBE_API_KEY = os.environ.get("YOUTUBE_API_KEY", "")

# Password for /admin. Set ADMIN_PASSWORD in the cloud environment.
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "changeme")

# Shared read-only password for the team. Set this before the portal goes on
# the public internet: the library shows which products are held and which were
# exited, and carries the team's own written insights - none of which should be
# readable by anyone who guesses the URL. Empty means no gate, which is fine on
# a laptop and wrong on a server.
VIEWER_PASSWORD = os.environ.get("VIEWER_PASSWORD", "")

# Fund list used to seed a fresh deployment whose database is still empty.
SEED_XLSX = os.environ.get(
    "SEED_XLSX", os.path.join(os.path.dirname(os.path.abspath(__file__)), "Lists.xlsx"))

SECRET_KEY = os.environ.get("SECRET_KEY", "dev-secret-change-in-production")

# How often the background collector runs, in minutes.
POLL_MINUTES = int(os.environ.get("POLL_MINUTES", "30"))

# Run the in-process scheduler. Turn off if you drive collection by cron instead.
ENABLE_SCHEDULER = os.environ.get("ENABLE_SCHEDULER", "1") == "1"

# Two different windows, by design:
#   BACKFILL_DAYS    - how far back to reach the FIRST time a source is polled,
#                      i.e. when building the library. 6 months.
#   INCREMENTAL_DAYS - how far back on every refresh after that. 1 month, so a
#                      monthly refresh picks up the month just gone and nothing
#                      older gets re-surfaced.
# A source added later gets its own 6-month backfill on its first poll, which is
# what you want when a new fund is added mid-year.
BACKFILL_DAYS = int(os.environ.get("BACKFILL_DAYS", "180"))
INCREMENTAL_DAYS = int(os.environ.get("INCREMENTAL_DAYS", "30"))

# --- YouTube quota budget -----------------------------------------------
# A keyword search costs 100 units against a free allowance of 10,000/day.
# Channel feeds and newsletters are free, so only the searches need rationing.
#
# Running every source on every 30-minute cycle meant 24 searches x 48 cycles a
# day = 115,200 units, which exhausted the day's quota within about two hours
# and left every later poll returning 429. Searches now run at most once a day;
# the free sources keep their fast cadence.
SEARCH_MIN_HOURS = int(os.environ.get("SEARCH_MIN_HOURS", "20"))

# How many pages of search results to walk. Newest-first, so this only matters
# while filling the six-month backfill; paging stops early once results fall
# outside the window. Worst case 3 x 100 units per manager, so a full
# 24-manager backfill fits inside one day of free quota with room to spare.
SEARCH_MAX_PAGES = int(os.environ.get("SEARCH_MAX_PAGES", "3"))


# --- Analysis tab -------------------------------------------------------
# Claude API key. Without it the dashboard still works; the Analysis tab just
# shows "not configured" instead of summaries.
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
ANALYSIS_MODEL = os.environ.get("ANALYSIS_MODEL", "claude-sonnet-5")

# Video summaries. A fund manager interview is the thing this library exists
# for, so it goes to the strongest model rather than the cheapest: the
# transcript is long, the reasoning is nested (which point belongs in Macro
# and which in Earnings), and a summary nobody trusts is worth nothing.
VIDEO_SUMMARY_MODEL = os.environ.get("VIDEO_SUMMARY_MODEL", "claude-opus-5-5")

# A whole structured summary runs to a few thousand tokens. The headroom is
# so a long interview with many sectors and companies is never cut off
# mid-JSON - which would fail the parse and lose the whole call.
VIDEO_SUMMARY_MAX_TOKENS = int(
    os.environ.get("VIDEO_SUMMARY_MAX_TOKENS", "16000"))

# Promo-vs-research sorting is a small judgement call on a title and blurb, so
# it runs on a cheaper model than the summaries and only on ambiguous cases.
CLASSIFY_MODEL = os.environ.get("CLASSIFY_MODEL", "claude-haiku-4-5")

# Where summaries come from:
#   "api"          - the Anthropic API, billed per token against prepaid credit
#   "claude_code"  - the Claude Code CLI already signed in on this machine,
#                    which draws on the Claude subscription and costs nothing
#                    extra. Only works where Claude Code is installed and
#                    logged in, so: the laptop, not a cloud server.
ANALYSIS_PROVIDER = os.environ.get("ANALYSIS_PROVIDER", "api")

# Rendering the portal to flat HTML files for a static host. A static page
# cannot accept writes, so the controls that post back - insights, starring,
# mark-as-read, Summarise, the filter form - are left out rather than shipped
# as buttons that silently do nothing.
STATIC_EXPORT = os.environ.get("STATIC_EXPORT", "0") == "1"

# A GitHub Pages project site is served from a sub-path, not the domain root:
# https://user.github.io/guardian-library/ rather than https://user.github.io/.
# Every link and asset has to carry that prefix or the whole site 404s. The
# workflow derives it from the repository name.
def _base_path():
    """The sub-path the published site is served from, e.g. "/guardian-library".

    Normalised defensively: a shell can mangle a bare "/name" into a Windows
    path on the way in, so only the final segment is trusted.
    """
    raw = os.environ.get("STATIC_BASE_PATH", "").strip()
    if not raw:
        return ""
    raw = raw.replace("\\", "/").rstrip("/")
    segment = raw.rsplit("/", 1)[-1]
    return "/" + segment if segment else ""


STATIC_BASE_PATH = _base_path()

# --- Insights on the published site --------------------------------------
# The live portal stores insights in its own database. A published static
# page has nowhere to write, so there it uses GitHub Discussions instead,
# embedded with giscus: one thread per newsletter, anyone on the team can
# post, and everyone sees every note.
#
# Set up once: Settings -> General -> Features -> tick Discussions, install
# the giscus app at github.com/apps/giscus, then read the two ids off
# giscus.app and put them here.
GISCUS_REPO = os.environ.get("GISCUS_REPO", "rishabh-labs/guardian-library")
GISCUS_REPO_ID = os.environ.get("GISCUS_REPO_ID", "R_kgDOUEtusw")
GISCUS_CATEGORY = os.environ.get("GISCUS_CATEGORY", "Insights")
GISCUS_CATEGORY_ID = os.environ.get("GISCUS_CATEGORY_ID", "")


def giscus_ready():
    return bool(GISCUS_REPO and GISCUS_REPO_ID and GISCUS_CATEGORY_ID)

# --- Uploaded newsletters ------------------------------------------------
# Newsletters a fund house sends us directly and never publishes. They are
# stored here and served by the running portal, exactly like the in-house
# videos - never committed, never uploaded anywhere.
UPLOAD_DIR = os.environ.get("UPLOAD_DIR", os.path.join(BASE_DIR, "uploads"))

# Whether privately-supplied newsletters appear on the PUBLISHED copy of the
# site. Off by default and deliberately so: the published site is open to
# anyone with the link, and a document a fund house sent us in confidence has
# no business there. With this off the titles do not appear either.
PUBLISH_UPLOADS = os.environ.get("PUBLISH_UPLOADS", "0") == "1"

UPLOAD_EXTENSIONS = {".pdf", ".docx", ".doc", ".xlsx", ".xls", ".pptx",
                     ".png", ".jpg", ".jpeg"}
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "60"))

# --- Masthead -----------------------------------------------------------
SITE_NAME = os.environ.get("SITE_NAME", "Guardian Library")
SITE_TAGLINE = os.environ.get(
    "SITE_TAGLINE", "Only the research that moves your money.")

# Save the Guardian Capital logo into static/ as logo.png (or .jpg/.svg/.webp)
# and it appears in the masthead and as the tab icon. Without it the lettered
# tile is used instead, so a missing file never breaks the page.
LOGO_FILE = os.environ.get("LOGO_FILE", "")

_LOGO_NAMES = ["logo.png", "logo.svg", "logo.jpg", "logo.jpeg", "logo.webp",
               "guardian.png", "guardian-capital.png"]


def logo_file():
    """The logo's filename under static/, or "" when none has been saved.

    Several spellings are accepted because the file arrives by drag-and-drop
    and nobody should have to rename it to match a setting.
    """
    if LOGO_FILE:
        return LOGO_FILE if os.path.exists(
            os.path.join(BASE_DIR, "static", LOGO_FILE)) else ""
    for name in _LOGO_NAMES:
        if os.path.exists(os.path.join(BASE_DIR, "static", name)):
            return name
    return ""


def has_logo():
    return bool(logo_file())

# Full path to claude.exe. Left blank, the portal looks on PATH and then in the
# desktop app's versioned install directory.
CLAUDE_CLI_PATH = os.environ.get("CLAUDE_CLI_PATH", "")

# Blank means whatever model Claude Code is currently set to.
CLAUDE_CLI_MODEL = os.environ.get("CLAUDE_CLI_MODEL", "")
# The "quick" tier the Manager views page asks for when translating - the
# spec's Haiku-class model. An alias, so it follows whatever Haiku is current.
CLAUDE_CLI_QUICK_MODEL = os.environ.get("CLAUDE_CLI_QUICK_MODEL", "haiku")
# Reading a factsheet or answering across the whole library can think for a
# while on Opus; five minutes was set for one-video summaries.
CLAUDE_CLI_PAGE_TIMEOUT = int(os.environ.get("CLAUDE_CLI_PAGE_TIMEOUT", "900"))

# A newsletter takes well under a minute; the ceiling is for a stuck process.
CLAUDE_CLI_TIMEOUT = int(os.environ.get("CLAUDE_CLI_TIMEOUT", "300"))

# Hide promotional videos from the Library by default. The "Show promotional"
# toggle reveals them; nothing is ever deleted.
HIDE_PROMO = os.environ.get("HIDE_PROMO", "1") == "1"

# --- Video shelf filters -------------------------------------------------
# Anything shorter than this is a clip, not a discussion. Applies to videos
# only - podcast episodes are judged on their own merits.
MIN_VIDEO_SECONDS = int(os.environ.get("MIN_VIDEO_SECONDS", "600"))   # 10 min

# Keep the shelf to one language. Hindi, Telugu and the rest are still
# collected and still in the database - just hidden behind the toggle.
ENGLISH_ONLY = os.environ.get("ENGLISH_ONLY", "1") == "1"

# Keep only videos the fund manager is actually in. A reviewer's take on a
# fund we hold is a different thing from the manager's own commentary, and
# only the second is worth watching closely.
MANAGER_ONLY = os.environ.get("MANAGER_ONLY", "1") == "1"

# The video shelves, in nav order.
BUCKETS = [
    ("strategies", "Strategies", "Products we hold and have held"),
    ("knowledge", "Knowledge Centre", "Managers we follow to learn from"),
    ("inhouse", "Guardian Originals", "Videos we made for our clients"),
]

# A shelf can draw on more than one bucket of funds. Held and exited products
# share one, because what a manager said is worth reading either way and the
# split only made the fund-house filter choose between two short lists. The
# funds table still records which is which, so the two can be pulled apart
# again without going back through the history.
SHELF_MEMBERS = {"strategies": ["active", "inactive"]}

# Shelves that no longer exist, pointed at the one that replaced them, so a
# link somebody saved still lands somewhere.
RETIRED_SHELVES = {"active": "strategies", "inactive": "strategies"}


def buckets_for(shelf):
    """The fund buckets a shelf covers."""
    return SHELF_MEMBERS.get(shelf, [shelf])

# Our own videos live here and are streamed from disk by the portal - never
# uploaded anywhere. Anything dropped in is picked up by import_media.py.
MEDIA_DIR = os.environ.get("MEDIA_DIR", os.path.join(BASE_DIR, "media"))

# Off by default: nothing is summarised automatically. A newsletter is
# summarised only when you open it and ask, so the API bill is a function of
# what you actually read rather than what gets collected.
AUTO_ANALYSE = os.environ.get("AUTO_ANALYSE", "0") == "1"

# Only used if AUTO_ANALYSE is switched on.
MAX_ANALYSES_PER_RUN = int(os.environ.get("MAX_ANALYSES_PER_RUN", "25"))

# Item kinds that may be summarised. Videos are excluded: transcripts are long,
# so they cost far more per item than a newsletter does.
ANALYSABLE_KINDS = {"newsletter", "document"}

# Transcripts of long videos get truncated to keep cost predictable.
MAX_SOURCE_CHARS = int(os.environ.get("MAX_SOURCE_CHARS", "120000"))

# Skip summarising thin content (a 200-char news blurb isn't worth a call).
MIN_SOURCE_CHARS = int(os.environ.get("MIN_SOURCE_CHARS", "1200"))

# --- YouTube transcript proxy -------------------------------------------
# YouTube rate-limits transcript requests per IP and blocks most cloud-provider
# IP ranges outright. Symptom is IpBlocked / RequestBlocked on videos that play
# fine in a browser. Only transcripts are affected - collection keeps working.
#
# Two ways to fix it, both optional:
#   1. Webshare residential proxies (what the library recommends):
#        WEBSHARE_PROXY_USERNAME / WEBSHARE_PROXY_PASSWORD
#   2. Any generic HTTP proxy:
#        TRANSCRIPT_PROXY_HTTP / TRANSCRIPT_PROXY_HTTPS
WEBSHARE_PROXY_USERNAME = os.environ.get("WEBSHARE_PROXY_USERNAME", "")
WEBSHARE_PROXY_PASSWORD = os.environ.get("WEBSHARE_PROXY_PASSWORD", "")
TRANSCRIPT_PROXY_HTTP = os.environ.get("TRANSCRIPT_PROXY_HTTP", "")
TRANSCRIPT_PROXY_HTTPS = os.environ.get("TRANSCRIPT_PROXY_HTTPS", "")

HTTP_TIMEOUT = 20
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
