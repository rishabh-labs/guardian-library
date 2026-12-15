"""Where the summaries come from.

Two ways to get a newsletter summarised, deliberately interchangeable:

  api          the Anthropic API, billed per token against prepaid credit
  claude_code  the Claude Code CLI in headless mode, which authenticates with
               the Claude subscription already on this machine and so costs
               nothing extra

Both return the same dict, so analyse.py does not care which one ran.

The claude_code provider only works on a machine where Claude Code is installed
and signed in. That means the laptop, not a cloud server - see summarise_worker.py
for driving a deployed portal from here.
"""
import glob
import json
import logging
import os
import re
import shutil
import subprocess

import config

log = logging.getLogger("providers")

FIELDS = ("headline", "summary", "highlights", "portfolio_actions",
          "numbers", "outlook")


class ProviderError(RuntimeError):
    """The provider could not produce a summary.

    `code` is the short reason the Manager views page understands (the same
    codes its own server used), so it can say something useful rather than
    "the connection dropped".
    """

    def __init__(self, message, code="api_error", reason=""):
        super().__init__(message)
        self.code = code
        self.reason = reason


# ---------------------------------------------------------------- discovery

def find_claude_cli():
    """Locate the Claude Code executable.

    Checked in order: an explicit setting, PATH, then the versioned install
    directory the desktop app uses, newest version first.
    """
    if config.CLAUDE_CLI_PATH:
        if os.path.exists(config.CLAUDE_CLI_PATH):
            return config.CLAUDE_CLI_PATH
        raise ProviderError(
            f"CLAUDE_CLI_PATH points at {config.CLAUDE_CLI_PATH}, "
            "which does not exist")

    found = shutil.which("claude")
    if found:
        return found

    # Where the executable actually sits, by install route. The desktop app
    # ships its own copy and buries it two levels deeper than the standalone
    # installer does - under a per-profile directory and then a build hash -
    # which is why the first cut of this reported "not found" on a machine
    # that had Claude Code sitting right there.
    home = os.path.expanduser("~")
    patterns = [
        # Desktop app: .../Local/Claude-Data/<profile>/claude-code/<ver>/<hash>/
        os.path.join(home, "AppData", "Local", "Claude-Data", "*",
                     "claude-code", "*", "*"),
        # Standalone installer
        os.path.join(home, "AppData", "Roaming", "Claude", "claude-code", "*"),
        os.path.join(home, ".local", "share", "claude-code", "*"),
    ]
    best = None
    for pattern in patterns:
        for folder in glob.glob(pattern):
            for exe in ("claude.exe", "claude"):
                path = os.path.join(folder, exe)
                if not os.path.exists(path):
                    continue
                # The version is the segment that looks like one; on the
                # desktop app layout that is the parent of the hash folder.
                key = max((_version_key(part)
                           for part in path.replace("\\", "/").split("/")
                           if part[:1].isdigit() and "." in part),
                          default=(0,))
                if best is None or key > best[0]:
                    best = (key, path)
    if best:
        return best[1]
    raise ProviderError(
        "Claude Code CLI not found. Install it, or set CLAUDE_CLI_PATH to the "
        "full path of claude.exe")


def _version_key(name):
    return tuple(int(p) if p.isdigit() else 0 for p in name.split("."))


# The one CLAUDE_* variable that must survive the strip below. A token from
# "claude setup-token" is how a headless run authenticates against the
# subscription, and it is named CLAUDE_CODE_OAUTH_TOKEN - so the blanket
# "drop everything starting with CLAUDE" threw away the credential along with
# the session noise, and every call came back "not logged in" however
# correctly the token had been set.
KEEP_CLAUDE_VARS = {"CLAUDE_CODE_OAUTH_TOKEN"}


def _clean_env():
    """A child environment with this shell's Claude Code session stripped out.

    Run from inside a Claude Code session, the CLAUDE_CODE_* variables tell a
    child process to expect its token from the host rather than resolve its own
    credentials, and it reports "Not logged in". Started from the portal these
    variables are absent anyway; removing them makes the behaviour identical
    either way.
    """
    env = {k: v for k, v in os.environ.items()
           if k in KEEP_CLAUDE_VARS
           or (not k.startswith("CLAUDE") and k != "ANTHROPIC_API_KEY")}
    return env


# ---------------------------------------------------------------- providers

def summarise_via_claude_code(system, context, text, tool_schema):
    """Run the summary through the local Claude Code CLI.

    Headless Claude Code has no tool-forcing, so the schema is described in the
    prompt and the JSON is parsed back out. Everything else - the system prompt,
    the fields, the output shape - matches the API path exactly.
    """
    shape = json.dumps(tool_schema["input_schema"]["properties"], indent=2)
    prompt = (
        f"{system}\n\n"
        "Reply with a single JSON object and nothing else. No markdown fence, "
        "no commentary before or after. These are the fields:\n\n"
        f"{shape}\n\n"
        "Here is the item to summarise:\n\n"
        f"{context}\n---\n\n{text}"
    )

    return _parse_payload(_run_claude_code(prompt))


# Claude Code arrives dressed for writing software: its own instructions and
# tool definitions, about 20,000 tokens re-sent with every call. None of it helps
# summarise an interview, and it was half of what each summary cost against the
# subscription. These flags strip it - measured 28,800 tokens down to 650 for
# the same one-line prompt - and the sign-in is untouched.
LEAN_SYSTEM = ("You are a careful research assistant for an Indian wealth "
               "manager. Do exactly what the user's message asks, in the "
               "format it asks for.")


def _lean_args(tier=""):
    args = ["--tools", "", "--strict-mcp-config", "--system-prompt", LEAN_SYSTEM]
    if tier == "quick" and config.CLAUDE_CLI_QUICK_MODEL:
        args += ["--model", config.CLAUDE_CLI_QUICK_MODEL]
    elif config.CLAUDE_CLI_MODEL:
        args += ["--model", config.CLAUDE_CLI_MODEL]
    return args


def _run_claude_code(prompt):
    """Send one prompt through headless Claude Code, return the reply text."""
    exe = find_claude_cli()
    cmd = [exe, "-p", "--output-format", "json"] + _lean_args()

    try:
        proc = subprocess.run(
            cmd, input=prompt, capture_output=True, text=True,
            encoding="utf-8", errors="replace",
            timeout=config.CLAUDE_CLI_TIMEOUT, env=_clean_env())
    except subprocess.TimeoutExpired:
        raise ProviderError(
            f"Claude Code timed out after {config.CLAUDE_CLI_TIMEOUT}s")

    if proc.returncode != 0:
        msg = _explain_failure(proc)
        raise ProviderError(msg, *_classify_failure(msg)[1:])

    try:
        envelope = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise ProviderError(
            f"could not read Claude Code output: {proc.stdout[:200]!r}")

    if envelope.get("is_error"):
        msg = _explain_failure(proc, envelope)
        raise ProviderError(msg, *_classify_failure(msg)[1:])

    return envelope.get("result", "")


def _explain_failure(proc, envelope=None):
    """Turn a CLI failure into something worth reading in the Analysis tab."""
    detail = ""
    if envelope:
        detail = str(envelope.get("result", ""))
    if not detail and proc.stdout:
        try:
            detail = str(json.loads(proc.stdout).get("result", ""))
        except (json.JSONDecodeError, AttributeError):
            detail = ""
    if not detail:
        detail = (proc.stderr or proc.stdout or "").strip()[:300]
    return _classify_failure(detail)[0]


def _classify_failure(detail):
    """(message, code, reason) for a CLI failure's own words."""
    low = detail.lower()
    if "not logged in" in low or "/login" in detail:
        return ("Claude Code is not signed in. Open a terminal and run "
                "'claude' once, sign in, then try again.", "no_api_key", "")
    if "limit" in low:
        return (f"Claude Code usage limit reached: {detail}",
                "rate_limited", "usage_limit")
    if "overloaded" in low or "529" in detail:
        return f"Claude is overloaded right now: {detail}", "overloaded", ""
    if "too long" in low or "too large" in low or "context" in low:
        return f"Too long to send: {detail}", "prompt_too_large", ""
    return f"Claude Code failed: {detail}", "api_error", ""


def complete(prompt, images=None, tier=""):
    """One Claude call for the Manager views page: {'text', 'truncated'}.

    `prompt` is a string, or a list of {role, content} turns. `images` are
    {media_type, data(base64)} - factsheet pages, so charts can be read. They
    go through the CLI's stream-json input, which takes content blocks the
    way the API does. `tier` "quick" uses the faster model, as the spec's
    translation step asks.
    """
    if config.ANALYSIS_PROVIDER != "claude_code":
        return _complete_via_api(prompt, images, tier)
    if isinstance(prompt, list):
        prompt = "\n\n".join(f"{t.get('role', 'user').upper()}: {t.get('content', '')}"
                              for t in prompt if isinstance(t, dict))
    blocks = [{"type": "image",
               "source": {"type": "base64",
                          "media_type": im.get("media_type") or "image/jpeg",
                          "data": im["data"]}}
              for im in (images or []) if im.get("data")]
    blocks.append({"type": "text", "text": str(prompt)})
    message = {"type": "user", "message": {"role": "user", "content": blocks}}

    exe = find_claude_cli()
    cmd = [exe, "-p", "--input-format", "stream-json",
           "--output-format", "stream-json", "--verbose"] + _lean_args(tier)
    try:
        proc = subprocess.run(
            cmd, input=json.dumps(message) + "\n", capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=config.CLAUDE_CLI_PAGE_TIMEOUT, env=_clean_env())
    except subprocess.TimeoutExpired:
        raise ProviderError(
            f"Claude took longer than {config.CLAUDE_CLI_PAGE_TIMEOUT}s",
            "overloaded")

    result = None
    for line in proc.stdout.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if ev.get("type") == "result":
                result = ev
    if result is None:
        detail = (proc.stderr or proc.stdout or "no reply").strip()[-300:]
        msg, code, reason = _classify_failure(detail)
        raise ProviderError(msg, code, reason)
    text = str(result.get("result") or "").strip()
    if result.get("is_error"):
        msg, code, reason = _classify_failure(text or result.get("subtype", ""))
        raise ProviderError(msg, code, reason)
    if result.get("stop_reason") == "refusal":
        raise ProviderError("Claude declined this request.", "refused")
    if not text:
        raise ProviderError("No answer came back.", "empty_completion")
    return {"text": text,
            "truncated": result.get("stop_reason") == "max_tokens"}


def _complete_via_api(prompt, images, tier):
    """The paid path, for a machine with an API key instead of the CLI."""
    if not config.ANTHROPIC_API_KEY:
        raise ProviderError("ANTHROPIC_API_KEY is not set", "no_api_key")
    import anthropic
    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    if isinstance(prompt, list):
        messages = [{"role": t.get("role", "user"), "content": str(t.get("content", ""))}
                    for t in prompt if isinstance(t, dict)]
    else:
        messages = [{"role": "user", "content": str(prompt)}]
    if images:
        last = messages[-1]
        last["content"] = ([{"type": "image", "source": {
            "type": "base64", "media_type": im.get("media_type") or "image/jpeg",
            "data": im["data"]}} for im in images if im.get("data")]
            + [{"type": "text", "text": last["content"]}])
    model = (config.CLASSIFY_MODEL if tier == "quick"
             else config.VIDEO_SUMMARY_MODEL)
    with client.messages.stream(model=model,
                                max_tokens=config.VIDEO_SUMMARY_MAX_TOKENS,
                                messages=messages) as stream:
        msg = stream.get_final_message()
    if msg.stop_reason == "refusal":
        raise ProviderError("Claude declined this request.", "refused")
    text = "".join(b.text for b in msg.content if b.type == "text").strip()
    if not text:
        raise ProviderError("No answer came back.", "empty_completion")
    return {"text": text, "truncated": msg.stop_reason == "max_tokens"}


CLASSIFY_INSTRUCTION = """You sort a fund house's video output for an analyst who
wants only substantive commentary.

'research' - a fund manager or analyst discussing markets, strategy, portfolio
positioning, or teaching an investing concept.
'promo' - marketing: a scheme launch or NFO, a festival greeting, an award or
milestone, a call to invest, or short filler content.

When genuinely uncertain answer 'research': missing a real manager video costs
more than letting a promo through."""


def classify_batch(records):
    """Sort a batch of ambiguous videos into research or promo.

    One call for the whole batch rather than one per video. Spawning Claude
    Code 48 times would take minutes and burn subscription quota for what is
    a handful of tokens of judgement each.

    records: [{"n": int, "title": str, "author": str, "description": str}]
    returns: {n: (category, reason)} - only for entries the model answered.
    """
    if not records:
        return {}

    listing = "\n\n".join(
        f"[{r['n']}] Channel: {r.get('author', '')}\n"
        f"Title: {r['title']}\n"
        f"Description: {(r.get('description') or '')[:400]}"
        for r in records)

    prompt = (
        f"{CLASSIFY_INSTRUCTION}\n\n"
        f"Sort each of the {len(records)} videos below.\n\n"
        "Reply with a single JSON object and nothing else - no markdown fence, "
        'no commentary. Shape: {"verdicts": [{"n": <the number in brackets>, '
        '"category": "research" or "promo", "reason": "under 10 words"}]}\n'
        "Include every video exactly once.\n\n"
        f"{listing}")

    if config.ANALYSIS_PROVIDER == "claude_code":
        raw = _run_claude_code(prompt)
    else:
        raw = _run_api_text(prompt)

    payload = _extract_json(raw)
    out = {}
    for v in payload.get("verdicts", []):
        try:
            n = int(v["n"])
            category = str(v["category"]).strip().lower()
        except (KeyError, TypeError, ValueError):
            continue
        if category in ("research", "promo"):
            out[n] = (category, str(v.get("reason", ""))[:120])
    return out


def _run_api_text(prompt):
    if not config.ANTHROPIC_API_KEY:
        raise ProviderError("ANTHROPIC_API_KEY is not set")
    import anthropic
    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    resp = client.messages.create(
        model=config.CLASSIFY_MODEL, max_tokens=4000,
        messages=[{"role": "user", "content": prompt}])
    return "".join(b.text for b in resp.content if b.type == "text")


def _parse_payload(raw):
    """Pull the JSON object out of the model's reply.

    Tolerates a markdown fence or a stray sentence around it, because a
    conversational CLI is less strictly bound than a forced tool call.
    """
    return {k: _extract_json(raw).get(k) for k in FIELDS}


def _extract_json(raw):
    """Recover the JSON object from a reply that may be wrapped in prose."""
    raw = (raw or "").strip()
    if not raw:
        raise ProviderError("Claude Code returned nothing")

    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", raw, re.S)
    candidate = fenced.group(1) if fenced else raw
    if not candidate.lstrip().startswith("{"):
        start, end = candidate.find("{"), candidate.rfind("}")
        if start == -1 or end <= start:
            raise ProviderError(f"no JSON in the reply: {raw[:200]!r}")
        candidate = candidate[start:end + 1]

    try:
        payload = json.loads(candidate)
    except json.JSONDecodeError as exc:
        raise ProviderError(f"reply was not valid JSON ({exc}): {raw[:200]!r}")

    if not isinstance(payload, dict):
        raise ProviderError("reply was not a JSON object")
    return payload


def summarise_via_api(system, context, text, tool_schema):
    """The paid path: one forced tool call against the Anthropic API."""
    if not config.ANTHROPIC_API_KEY:
        raise ProviderError("ANTHROPIC_API_KEY is not set")
    import anthropic
    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    resp = client.messages.create(
        model=config.ANALYSIS_MODEL,
        max_tokens=2000,
        system=system,
        tools=[tool_schema],
        tool_choice={"type": "tool", "name": tool_schema["name"]},
        messages=[{"role": "user", "content": f"{context}\n---\n\n{text}"}],
    )
    payload = next(b.input for b in resp.content if b.type == "tool_use")
    return {k: payload.get(k) for k in FIELDS}


PROVIDERS = {
    "api": summarise_via_api,
    "claude_code": summarise_via_claude_code,
}


# ------------------------------------------------- one prompt, one JSON object
# The newsletter summariser above forces a tool call on the API path and
# describes the schema in the prompt on the CLI path - two shapes for one
# result. A video summary is too nested for that split to be worth keeping,
# and current models reject a forced tool_choice anyway, so both providers
# take the prompt as written and hand back the JSON object in the reply. The
# prompt carries its own schema; see video_summary.SCHEMA.

def _json_via_claude_code(prompt):
    return _extract_json(_run_claude_code(prompt))


def _json_via_api(prompt):
    """The paid path. Streamed, because a transcript is a long input."""
    if not config.ANTHROPIC_API_KEY:
        raise ProviderError("ANTHROPIC_API_KEY is not set")
    import anthropic
    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    try:
        with client.messages.stream(
            model=config.VIDEO_SUMMARY_MODEL,
            max_tokens=config.VIDEO_SUMMARY_MAX_TOKENS,
            messages=[{"role": "user", "content": prompt}],
        ) as stream:
            resp = stream.get_final_message()
    except Exception as exc:                      # network, auth, rate limit
        raise ProviderError(f"{type(exc).__name__}: {exc}")

    if getattr(resp, "stop_reason", "") == "refusal":
        raise ProviderError("the model declined to summarise this transcript")
    text = "".join(b.text for b in resp.content if b.type == "text")
    if (getattr(resp, "stop_reason", "") == "max_tokens"
            and not text.rstrip().endswith("}")):
        raise ProviderError(
            "the reply was cut off before the JSON closed; raise "
            "VIDEO_SUMMARY_MAX_TOKENS")
    return _extract_json(text)


JSON_PROVIDERS = {
    "api": _json_via_api,
    "claude_code": _json_via_claude_code,
}


def summarise_json(prompt):
    """Send one prompt, get back the JSON object in the reply."""
    fn = JSON_PROVIDERS.get(config.ANALYSIS_PROVIDER)
    if not fn:
        raise ProviderError(
            f"unknown ANALYSIS_PROVIDER {config.ANALYSIS_PROVIDER!r}; "
            f"expected one of {', '.join(JSON_PROVIDERS)}")
    return fn(prompt)


def summarise(system, context, text, tool_schema):
    fn = PROVIDERS.get(config.ANALYSIS_PROVIDER)
    if not fn:
        raise ProviderError(
            f"unknown ANALYSIS_PROVIDER {config.ANALYSIS_PROVIDER!r}; "
            f"expected one of {', '.join(PROVIDERS)}")
    return fn(system, context, text, tool_schema)


def available():
    """(ok, explanation) - whether summaries can run at all right now."""
    if config.ANALYSIS_PROVIDER == "claude_code":
        try:
            return True, f"Claude Code at {find_claude_cli()}"
        except ProviderError as exc:
            return False, str(exc)
    if config.ANTHROPIC_API_KEY:
        return True, f"Anthropic API, model {config.ANALYSIS_MODEL}"
    return False, "ANTHROPIC_API_KEY is not set"
