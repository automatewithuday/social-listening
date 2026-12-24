"""Slack incoming webhook. One message per post that matters. Nothing is ever posted to a social platform."""
import json
import os
import urllib.request


def post(text: str) -> None:
    url = os.environ.get("SLACK_WEBHOOK_URL")
    if not url:
        raise RuntimeError("SLACK_WEBHOOK_URL is not set")
    req = urllib.request.Request(url, data=json.dumps({"text": text}).encode(), headers={"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as res:
        if res.status != 200:
            raise RuntimeError(f"slack: HTTP {res.status}")


def format_mention(m) -> str:
    """A brand mention that needs no reply (praise, trend): the founder sees it, nothing is drafted."""
    who = f"@{m['author']}" if m["author"] and m["platform"] == "x" else (m["author"] or "unknown")
    when = f" · {m['posted_at'][:10]}" if m["posted_at"] else ""
    quote = "\n".join("> " + line for line in (m["text"] or "").strip().splitlines()[:12])
    return f"*MENTION · {m['tag']}* · {who} · {m['platform'].upper()}{when}\n{quote}\n<{m['url']}|Open the post>"


def format_alert(m) -> str:
    who = f"@{m['author']}" if m["author"] and m["platform"] == "x" else (m["author"] or "unknown")
    followers = f" · {m['author_followers']:,} followers" if m["author_followers"] else ""
    when = f" · {m['posted_at'][:10]}" if m["posted_at"] else ""
    quote = "\n".join("> " + line for line in (m["text"] or "").strip().splitlines()[:12])
    return (f"*{m['tag'].upper()}* · {who}{followers} · {m['platform'].upper()}{when}\n{quote}\n"
            f"*Draft reply:* {m['draft_reply']}\n<{m['url']}|Open the post>")
