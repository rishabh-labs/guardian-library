"""Can GitHub's machine do what the laptop does? Writes the answer onto the site.

Video summaries need two things: a transcript from YouTube, and Claude. YouTube
often refuses transcripts to cloud servers, so this asks it for one, notes
whether Claude is set up, and writes the result to <site>/cloud-check.json -
readable at the site's address, so nobody has to dig through the Actions log.

    python cloud_check.py site
"""
import json
import os
import sys
from datetime import datetime, timezone

import db
import transcript as tr


def main(out_dir):
    conn = db.connect()
    row = conn.execute(
        "SELECT url, duration_secs FROM items WHERE kind='video' "
        "AND url LIKE '%youtube.com/watch%' AND duration_secs > 900 "
        "ORDER BY published_at DESC LIMIT 1").fetchone()
    conn.close()
    result = {"checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "claude_token_set": bool(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")),
              "gemini_key_set": bool(os.environ.get("GEMINI_API_KEY"))}
    if row is None:
        result["youtube_transcripts"] = "no video to test with"
    else:
        try:
            got = tr.fetch_youtube(row["url"], row["duration_secs"], max_tracks=1)
            result["youtube_transcripts"] = "ok"
            result["chars"] = len(got["chosen"]["text"])
        except tr.Blocked as exc:
            result["youtube_transcripts"] = "blocked"
            result["detail"] = str(exc)
        except Exception as exc:          # no captions on that one video, etc.
            result["youtube_transcripts"] = "error"
            result["detail"] = f"{type(exc).__name__}: {exc}"
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "cloud-check.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "site")
