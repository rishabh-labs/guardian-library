"""Summarise the fund manager videos on a shelf.

Scoped to the Strategies shelf by default - the products we actually hold, so
that is where a summary earns its keep first. Pass --shelf knowledge to widen
it, or --item to do one video.

YouTube rate-limits transcript downloads hard, and it blocks the machine
rather than the request: once that happens every later video in the run would
fail too, so a block stops the run instead of grinding through 120 videos
collecting the same error. The pause between videos is there to stay under
that limit in the first place.

Run:
  .venv/Scripts/python.exe summarise_videos.py --dry-run
  .venv/Scripts/python.exe summarise_videos.py --limit 5
  .venv/Scripts/python.exe summarise_videos.py --shelf strategies
"""
import argparse
from datetime import datetime, timedelta, timezone
import logging
import sys
import time

import config
import db
import providers
import transcript as tr
import video_summary as vs

log = logging.getLogger("summarise_videos")

# Seconds between videos. Transcript downloads are what YouTube counts, and
# being blocked costs an hour, so the wait is cheap by comparison.
PAUSE_SECS = 4.0


def shelf_videos(shelf, redo=False, days=None):
    """The videos on a shelf that are visible on the site, newest first.

    The same filters the shelf page uses, so what gets summarised is exactly
    what a reader can see - no summaries for videos hidden as promos, too
    short, or someone else talking about the fund.
    """
    rows = db.query_items(
        kind=["video", "podcast"],
        bucket=config.buckets_for(shelf),
        include_promo=False,
        min_duration=config.MIN_VIDEO_SECONDS,
        english_only=config.ENGLISH_ONLY,
        manager_only=config.MANAGER_ONLY,
        limit=100000,
    )
    # Only videos published in the last N days, when asked. Judged on when
    # YouTube says the video went up, not when the collector found it: a
    # back-catalogue video discovered today is not "this week's" video.
    since = None
    if days:
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    out = []
    for row in rows:
        item = dict(row)
        if since and (item.get("published_at") or "") < since:
            continue
        if not tr.video_id(item.get("url") or ""):
            continue                      # not on YouTube: no captions to get
        have = vs.get(item["id"])
        if have and have["status"] == "done" and not redo:
            continue
        if have and have["status"] == "no_transcript" and not redo:
            continue                      # asked already; it has no captions
        if have and have["status"] == "removed" and not redo:
            continue                      # deleted on the Manager views page
        out.append(item)
    return out


def run(shelf="strategies", limit=None, redo=False, dry_run=False,
        item_id=None, pause=PAUSE_SECS, days=None):
    ok, why = providers.available()
    if not ok and not dry_run:
        print(f"No summariser configured: {why}")
        print("\nSet one of these in .env, then run again:")
        print("  ANALYSIS_PROVIDER=claude_code   (the Claude subscription on "
              "this machine; install the CLI and sign in once)")
        print("  ANALYSIS_PROVIDER=api + ANTHROPIC_API_KEY=...   (billed per "
              f"token, model {config.VIDEO_SUMMARY_MODEL})")
        return 1

    if item_id:
        conn = db.connect()
        row = conn.execute(
            """SELECT i.*, f.house, f.managers FROM items i
               JOIN funds f ON f.id = i.fund_id WHERE i.id = ?""",
            (item_id,)).fetchone()
        conn.close()
        if not row:
            print(f"No item {item_id}")
            return 1
        todo = [dict(row)]
    else:
        todo = shelf_videos(shelf, redo=redo, days=days)

    if limit:
        todo = todo[:limit]

    if not todo:
        print(f"Nothing to do on the {shelf} shelf - every video is summarised.")
        return 0

    mins = sum((t.get("duration_secs") or 0) for t in todo) // 60
    print(f"{len(todo)} video(s), {mins} minutes of speech, "
          f"via {config.ANALYSIS_PROVIDER} ({vs.model_label()})\n")

    if dry_run:
        for item in todo:
            have = vs.get(item["id"])
            state = have["status"] if have else "new"
            print(f"  [{state:>13}] {item.get('house', ''):<14} "
                  f"{(item.get('duration_secs') or 0) // 60:>4}m  "
                  f"{item['title'][:58]}")
        print(f"\nDry run - nothing was summarised.")
        return 0

    tally = {"done": 0, "failed": 0, "no_transcript": 0}
    for n, item in enumerate(todo, 1):
        label = f"[{n}/{len(todo)}] {item['title'][:52]}"
        try:
            status = vs.summarise_item(item, refetch=redo)
        except tr.Blocked as exc:
            print(f"  {label}\n      STOPPING: {exc}")
            print(f"\nStopped early. {tally['done']} summarised before the "
                  "block; run again later to pick up the rest.")
            return 2
        except KeyboardInterrupt:
            print(f"\nStopped by hand after {tally['done']} summaries.")
            return 130
        tally[status] = tally.get(status, 0) + 1

        got = vs.get(item["id"])
        if status == "done":
            note = "" if got["transcript_complete"] else "  (captions stop early)"
            print(f"  ok    {label}\n        {got['headline'][:72]}"
                  f"\n        {got['transcript_chars']:,} chars read"
                  f"{note}")
        else:
            print(f"  {status:<5} {label}\n        {got['error'][:90]}")

        if n < len(todo):
            time.sleep(pause)

    tr.forget_text()            # the repo is public; keep the summary, not the words
    print(f"\n{tally['done']} summarised, {tally['failed']} failed, "
          f"{tally['no_transcript']} without captions.")
    return 0


def main():
    logging.basicConfig(level=logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--shelf", default="strategies",
                    choices=[b[0] for b in config.BUCKETS],
                    help="which shelf to work through (default: strategies)")
    ap.add_argument("--limit", type=int, help="stop after this many videos")
    ap.add_argument("--item", type=int, help="summarise one item id")
    ap.add_argument("--redo", action="store_true",
                    help="re-fetch the transcript and summarise again, even "
                         "where a summary already exists")
    ap.add_argument("--days", type=int,
                    help="only videos published in the last N days")
    ap.add_argument("--dry-run", action="store_true",
                    help="list what would be summarised and stop")
    ap.add_argument("--pause", type=float, default=PAUSE_SECS,
                    help=f"seconds between videos (default {PAUSE_SECS})")
    args = ap.parse_args()

    db.init()
    return run(shelf=args.shelf, limit=args.limit, redo=args.redo,
               dry_run=args.dry_run, item_id=args.item, pause=args.pause,
               days=args.days)


if __name__ == "__main__":
    sys.exit(main())
