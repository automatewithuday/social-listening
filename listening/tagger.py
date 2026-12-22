"""Claude Haiku reads the posts: tag, reason, draft reply, lead flag. Twenty posts per call. Also the morning note.
Haiku runs through the Claude Code CLI (`claude -p`), so it bills the Claude subscription, not an API key."""
import json
import subprocess
from typing import Literal

from pydantic import BaseModel

from . import db as dbm

MODEL = "claude-haiku-5-5"
BATCH = 20
TAGS = ("complaint", "question", "praise", "lead", "competitor", "trend", "noise")
ALERT_TAGS = ("complaint", "question", "lead", "competitor")


class Tagged(BaseModel):
    id: str
    tag: Literal["complaint", "question", "praise", "lead", "competitor", "trend", "noise"]
    reason: str
    draft_reply: str
    is_lead: bool


class TaggedBatch(BaseModel):
    posts: list[Tagged]


def system_prompt(cfg) -> str:
    return f"""You read social media posts for the company "{cfg['name']}" (X handle @{cfg['x_handle']}). Its competitors: {', '.join(cfg['competitors'])}.
For each post return exactly one tag:
- complaint: the author is unhappy with {cfg['name']} or reports a problem with it
- question: the author asks something {cfg['name']} could answer (how it works, comparisons, setup)
- praise: the author recommends or thanks {cfg['name']}
- lead: the author describes the problem {cfg['name']} solves (cold email mailboxes, deliverability, warmup, domains) and is not a competitor or an affiliate
- competitor: the post is about a competitor, a switch, or a comparison
- trend: a relevant industry observation with no action for {cfg['name']}
- noise: unrelated, spam, a job ad, an affiliate pitch, or a post by {cfg['name']}'s own staff
reason: one short sentence. is_lead: true when the author looks like a potential buyer.
draft_reply: for complaint, question, lead and competitor, a short reply (under 60 words) the founder could post. Use only facts that are in the post. No promises, no prices, no features, no claims about the product. Ask one question or offer to look into it. For praise, trend and noise, draft_reply is an empty string.
Return every post id you were given, once."""


def _posts_text(rows) -> str:
    return "\n\n".join(f"id: {r['id']}\nplatform: {r['platform']}\nauthor: {r['author']}\nfound by: {r['list']} / {r['term']}\ntext: {r['text'][:1500]}" for r in rows)


def claude(system: str, user: str, schema: dict | None = None) -> dict:
    """One Claude Code print-mode call. Returns the result JSON; structured_output holds the schema-shaped answer."""
    cmd = ["claude", "-p", "--no-session-persistence", "--strict-mcp-config", "--setting-sources", "", "--tools", "",
           "--model", MODEL, "--output-format", "json", "--system-prompt", system]
    if schema:
        cmd += ["--json-schema", json.dumps(schema)]
    out = subprocess.run(cmd, input=user, capture_output=True, text=True, timeout=300)
    if out.returncode != 0:
        raise RuntimeError(f"claude exited {out.returncode}: {out.stderr[-500:]}")
    res = json.loads(out.stdout)
    if res.get("is_error"):
        raise RuntimeError(f"claude: {res.get('result')}")
    return res


def ask_haiku(system: str, rows) -> list[Tagged]:
    res = claude(system, _posts_text(rows), TaggedBatch.model_json_schema())
    if not res.get("structured_output"):
        return [Tagged(id=r["id"], tag="noise", reason=f"no answer ({str(res.get('result'))[:80]})", draft_reply="", is_lead=False) for r in rows]
    return TaggedBatch.model_validate(res["structured_output"]).posts


def tag_untagged(db, cfg, ask, log=print) -> int:
    """ask(system, rows) -> list[Tagged]. Returns how many rows were tagged."""
    done = 0
    while True:
        rows = db.execute("select * from mentions where brand = ? and tag is null limit ?", (cfg["name"], BATCH)).fetchall()
        if not rows:
            return done
        ids = {r["id"] for r in rows}
        for t in ask(system_prompt(cfg), rows):
            if t.id not in ids:
                continue
            draft = t.draft_reply.strip() if t.tag in ALERT_TAGS else ""
            db.execute("update mentions set tag = ?, reason = ?, draft_reply = ?, is_lead = ? where id = ?",
                       (t.tag, t.reason, draft, int(t.is_lead), t.id))
            ids.discard(t.id)
        for missing in ids:  # a post the model skipped: mark it so the loop ends, keep the reason visible
            db.execute("update mentions set tag = 'noise', reason = 'not returned by the model' where id = ?", (missing,))
        db.commit()
        done += len(rows)
        log(f"tagged {len(rows)}")


def alert_pending(db, cfg, send, log=print) -> int:
    """Only fresh posts are worth a reply: older than alert_max_age_days (default 14) is kept but never alerted."""
    max_age = int(cfg.get("alert_max_age_days", 14))
    rows = db.execute(
        f"""select * from mentions where brand = ? and alerted_at is null and tag in (?, ?, ?, ?) and draft_reply != ''
            and (posted_at is null or posted_at >= date('now', 'localtime', '-{max_age} days')) order by posted_at""",
        (cfg["name"], *ALERT_TAGS)).fetchall()
    from .slack import format_alert
    n = 0
    for r in rows:
        send(format_alert(r))
        db.execute("update mentions set alerted_at = ? where id = ?", (dbm.now(), r["id"]))
        db.commit()
        n += 1
    if n:
        log(f"alerted {n}")
    return n


def morning_note(db, cfg) -> str:
    rows = db.execute(
        """select platform, list, tag, author, text from mentions where brand = ? and tag is not null and tag != 'noise'
           and found_at >= date('now', 'localtime', '-1 day') and found_at < date('now', 'localtime') order by tag""",
        (cfg["name"],)).fetchall()
    if not rows:
        return f"*{cfg['name']} yesterday:* nothing new worth noting."
    body = "\n\n".join(f"[{r['tag']} · {r['platform']} · {r['list']}] {r['author']}: {r['text'][:600]}" for r in rows)
    res = claude(f"You write a five-line morning note for the founder of {cfg['name']} about what the market said yesterday on X, LinkedIn and Reddit. Five short lines, plain text, no bullets, no headings, each line one observation useful for planning content. Only facts from the posts.", body)
    text = str(res.get("result") or "").strip()
    return f"*{cfg['name']} yesterday* ({len(rows)} posts):\n{text}"
