"""Who tags a post and who drafts the reply.

- ask_model: Claude Sonnet does both, twenty posts per call.
- ask_cascade: Jev (TypeSafe System One, typed judgments only, ~$0.00002 a post) decides role, tag and lead flag per post;
  Sonnet then drafts replies only for the posts that need one. Used when TYPESAFE_API_KEY is set.
Sonnet runs through the Claude Code CLI (`claude -p`, bills the subscription) unless ANTHROPIC_API_KEY is set, then the API."""
import asyncio
import json
import os
import subprocess
from typing import Literal

from pydantic import BaseModel

from . import db as dbm

MODEL = "claude-sonnet-5-6"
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
    comps = ", ".join(cfg["competitors"] + cfg.get("also_competitors", []))
    return f"""You read social media posts for "{cfg['name']}" (X handle @{cfg['x_handle']}), which {cfg.get('what', 'sells email infrastructure for cold outreach')}.
Competitors: {comps}, and any other company selling mailboxes, domains, warmup or sending tools for cold email.

First decide WHO is writing:
- a buyer: a founder, agency owner, SDR, GTM or growth person who runs or wants to run cold email
- provider staff: works at {cfg['name']}, at a competitor, or at any provider (clues: the handle or name contains a company name or "team", says "we built", "our customers", "our users", posts product news or event photos)
- a seller: an agency, consultant or course pitching their own service, or an affiliate with a referral link

Then give exactly one tag:
- complaint: a buyer is unhappy with {cfg['name']} or reports a problem with it
- question: a buyer asks a how-to that {cfg['name']} could answer: setup, deliverability, warmup, suspensions, how it works (not which provider to pick: that is lead)
- praise: someone recommends or thanks {cfg['name']}
- lead: a buyer asks which mailbox, domain or warmup provider to pick, or says they intend to buy, switch or add mailboxes or domains, for their own cold email operation
- competitor: a buyer compares providers, asks about switching, or complains about a competitor
- trend: industry news or observation with no reply to make, including competitor marketing, launches, events and staff posts, and provider announcements
- noise: unrelated, spam, job ads, link-only, {cfg['name']}'s own staff or brand account, sellers and affiliates

Provider staff and sellers are never lead, question or competitor: tag them trend or noise.
A buyer who only describes a problem, shares numbers or teaches a lesson, with no ask and no stated intent to buy, is trend, not lead.
reason: one short sentence that names who is writing and why the tag. is_lead: true only when the author is a buyer with the problem or in the market.
draft_reply: for complaint, question, lead and competitor only, under 50 words, as the founder: first reflect the post's own words, then ask one specific question or offer to look into it. If the post does not say why, ask why; never guess a cause. No prices, features, promises or claims about {cfg['name']}. For praise, trend and noise, draft_reply is an empty string.
Return every post id you were given, once."""


def _posts_text(rows) -> str:
    return "\n\n".join(f"id: {r['id']}\nplatform: {r['platform']}\nauthor: {r['author']}\nfound by: {r['list']} / {r['term']}\ntext: {r['text'][:1500]}" for r in rows)


def claude(system: str, user: str, schema: dict | None = None) -> dict:
    """One Sonnet call. Returns {"result": text, "structured_output": schema-shaped dict or None}.
    API when ANTHROPIC_API_KEY is set (the cloud has no subscription login), else the Claude Code CLI."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return _claude_api(system, user, schema)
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


def _strict(schema):
    """The API needs additionalProperties: false on every object; Pydantic's schema leaves it out."""
    if isinstance(schema, dict):
        if schema.get("type") == "object":
            schema.setdefault("additionalProperties", False)
        for v in schema.values():
            _strict(v)
    elif isinstance(schema, list):
        for v in schema:
            _strict(v)
    return schema


def _claude_api(system: str, user: str, schema: dict | None) -> dict:
    import anthropic
    kw = {"output_config": {"effort": "low", **({"format": {"type": "json_schema", "schema": _strict(schema)}} if schema else {})}}
    r = anthropic.Anthropic().messages.create(model=MODEL, max_tokens=8000, system=system, messages=[{"role": "user", "content": user}], **kw)
    if r.stop_reason != "end_turn":
        raise RuntimeError(f"claude api: stop_reason {r.stop_reason}")
    text = next((b.text for b in reversed(r.content) if b.type == "text"), "")
    return {"result": text, "structured_output": json.loads(text) if schema else None}


def ask_model(system: str, rows) -> list[Tagged]:
    res = claude(system, _posts_text(rows), TaggedBatch.model_json_schema())
    if not res.get("structured_output"):
        return [Tagged(id=r["id"], tag="noise", reason=f"no answer ({str(res.get('result'))[:80]})", draft_reply="", is_lead=False) for r in rows]
    return TaggedBatch.model_validate(res["structured_output"]).posts


# ---- Jev then Sonnet -------------------------------------------------------------------------------------------------

ROLES = {"buyer": "a founder, agency owner, SDR, GTM or growth person who runs or wants to run cold email",
         "provider_staff": "works at the brand, a competitor or any provider of mailboxes, domains, warmup or sending tools: handle or name contains a company name or 'team', says 'we built', 'our customers', posts product news or event photos",
         "seller": "an agency, consultant or course pitching their own service, or an affiliate with a referral link",
         "other": "none of the above, or impossible to tell"}


def _jev_criteria(cfg) -> dict:
    b = cfg["name"]
    return {"complaint": f"the author is unhappy with {b} or reports a problem with it",
            "question": f"the author asks a how-to that {b} could answer: setup, deliverability, warmup, suspensions, how it works (not which provider to pick)",
            "praise": f"the author recommends or thanks {b}",
            "lead": "the author asks which mailbox, domain or warmup provider to pick, or says they intend to buy, switch or add mailboxes or domains, for their own cold email operation (describing a problem or teaching a lesson with no ask is trend)",
            "competitor": "the author compares providers, asks about switching, or complains about a competitor",
            "trend": "industry news or observation with no reply to make, including competitor marketing, launches, events, staff posts and provider announcements",
            "noise": f"unrelated, spam, job ads, link-only, {b}'s own staff or brand account, sellers and affiliates"}


class Judged(BaseModel):
    id: str
    role: str
    role_p: float
    tag: str
    tag_p: float
    in_market: float


async def _jev_batch(cfg, rows) -> list[Judged]:
    from typesafe_sdk import AsyncTypeSafeClient, Choice, Noul
    b = cfg["name"]
    comps = ", ".join(cfg["competitors"] + cfg.get("also_competitors", []))
    ctx = f"{b} (X handle @{cfg['x_handle']}) {cfg.get('what', 'sells email infrastructure for cold outreach')}. Competitors: {comps}."
    qs = {"role": Choice(instructions=f"{ctx} Who wrote `post.text`? Use `post.author` and `post.platform` as clues.", criteria=ROLES),
          "tag": Choice(instructions=f"{ctx} Which one tag fits `post.text`?", criteria=_jev_criteria(cfg)),
          "in_market": Noul(instructions=f"{ctx} Is the author of `post.text` a buyer who has the problem {b} solves, or is in the market for it, right now?")}
    async with AsyncTypeSafeClient() as client:
        async def one(r):
            res = await client.system_one(state={"post": {"text": r["text"][:1500], "author": r["author"], "platform": r["platform"], "found_by": f"{r['list']} / {r['term']}"}}, questions=qs)
            role, tag = res.choices["role"], res.choices["tag"]
            return Judged(id=r["id"], role=role.choice, role_p=role.probabilities[role.choice], tag=tag.choice, tag_p=tag.probabilities[tag.choice], in_market=res.nouls["in_market"].noul), tag.probabilities
        out = await asyncio.gather(*(one(r) for r in rows))
    judged = []
    for j, probs in out:
        if j.role != "buyer" and j.tag in ALERT_TAGS:  # the prompt's rule, as code: staff and sellers never get a reply
            j.tag = "trend" if probs.get("trend", 0) >= probs.get("noise", 0) else "noise"
            j.tag_p = probs.get(j.tag, 0)
        judged.append(j)
    return judged


def jev_judge(cfg, rows) -> list[Judged]:
    return asyncio.run(_jev_batch(cfg, rows))


class Draft(BaseModel):
    id: str
    tag: Literal["complaint", "question", "praise", "lead", "competitor", "trend", "noise"]
    draft_reply: str


class DraftBatch(BaseModel):
    posts: list[Draft]


def sonnet_drafts(system: str, rows, tags: dict[str, str]) -> dict[str, Draft]:
    """Sonnet confirms the tag and drafts the reply for Jev's alert candidates. Jev alone alerts about twice as often as
    Sonnet (measured on 120 stored posts: 29 vs 16, missing 1), so the final say on an alert stays with Sonnet."""
    user = "Each post below was pre-tagged by a classifier. Confirm or correct the tag, then write draft_reply.\n\n" + "\n\n".join(
        f"id: {r['id']}\nproposed tag: {tags[r['id']]}\nplatform: {r['platform']}\nauthor: {r['author']}\ntext: {r['text'][:1500]}" for r in rows)
    res = claude(system, user, DraftBatch.model_json_schema())
    return {d.id: d for d in DraftBatch.model_validate(res["structured_output"]).posts} if res.get("structured_output") else {}


def ask_cascade(system: str, rows, *, cfg, judge=None, draft=None) -> list[Tagged]:
    """Same contract as ask_model once cfg is bound (functools.partial). judge and draft are injectable for tests."""
    judged = (judge or jev_judge)(cfg, rows)
    by_id = {r["id"]: r for r in rows}
    need = [by_id[j.id] for j in judged if j.tag in ALERT_TAGS]
    drafts = (draft or sonnet_drafts)(system, need, {j.id: j.tag for j in judged}) if need else {}
    out = []
    for j in judged:
        d = drafts.get(j.id)
        tag = d.tag if d else j.tag
        reason = f"jev: {j.role} {j.role_p:.0%}, {j.tag} {j.tag_p:.0%}, in market {j.in_market:.0%}" + (f"; sonnet: {tag}" if d else "")
        out.append(Tagged(id=j.id, tag=tag, reason=reason, draft_reply=d.draft_reply.strip() if d and tag in ALERT_TAGS else "",
                          is_lead=tag in ALERT_TAGS and j.role == "buyer" and j.in_market >= 0.5))
    return out


def tag_untagged(db, cfg, ask, log=print) -> int:
    """ask(system, rows) -> list[Tagged]. Returns how many rows were tagged."""
    done = 0
    while True:
        rows = db.execute("select * from mentions where brand = ? and tag is null limit ?", (cfg["name"], BATCH)).fetchall()
        if not rows:
            return done
        ids = {r["id"] for r in rows}
        try:
            tagged = ask(system_prompt(cfg), rows)
        except Exception as e:  # model or key trouble: leave these rows untagged for the next tick, let alerts and harvest run
            log(f"tagging failed, {len(rows)} posts left for the next tick: {str(e)[:200]}")
            return done
        for t in tagged:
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
        """select * from mentions where brand = ? and alerted_at is null and tag in (?, ?, ?, ?) and draft_reply != ''
           and (posted_at is null or posted_at >= ?) order by posted_at""",
        (cfg["name"], *ALERT_TAGS, dbm.today(max_age))).fetchall()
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
           and found_at >= ? and found_at < ? order by tag""",
        (cfg["name"], dbm.today(1), dbm.today())).fetchall()
    if not rows:
        return f"*{cfg['name']} yesterday:* nothing new worth noting."
    body = "\n\n".join(f"[{r['tag']} · {r['platform']} · {r['list']}] {r['author']}: {r['text'][:600]}" for r in rows)
    res = claude(f"You write a five-line morning note for the founder of {cfg['name']} about what the market said yesterday on X, LinkedIn and Reddit. Five short lines, plain text, no bullets, no headings, each line one observation useful for planning content. Only facts from the posts.", body)
    text = str(res.get("result") or "").strip()
    return f"*{cfg['name']} yesterday* ({len(rows)} posts):\n{text}"
