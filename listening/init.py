"""uv run python -m listening init: set up a new brand step by step.

Keys into .env, the brand's website read, Sonnet drafts the brand file, the user reviews every list, a few Treg searches
show real posts and their cost, a watchlist is picked from the people already talking about the pain, the file is
written, Slack gets one line, and the first tick can run. Every outside call is injectable so the tests run offline."""
import getpass
import html as htmlmod
import json
import os
import re
import shutil
import tomllib
import urllib.request
from pathlib import Path

from pydantic import BaseModel

from . import sources, tagger, treg
from .slack import post as slack_post

STEPS = 9
LISTS = ("staff", "brand_terms", "brand_patterns", "brand_patterns_in_context", "brand_context", "competitors", "also_competitors", "pain_words", "reddit_subreddits")


class Profile(BaseModel):
    what: str
    staff: list[str]
    brand_terms: list[str]
    brand_patterns: list[str]
    brand_patterns_in_context: list[str]
    brand_context: list[str]
    competitors: list[str]
    also_competitors: list[str]
    pain_words: list[str]
    reddit_subreddits: list[str]


PROFILE_PROMPT = """You set up a social listening tool for a brand. From the brand's name, handle and website text, fill in every field.
- what: one line, "sells X for Y", what the tagger reads to understand the brand
- staff: founders and team members named on the site, as names and handles; their posts are never leads or mentions
- brand_terms: spellings searched on X, LinkedIn and Reddit: the name, the @handle, a common one-word or two-word variant
- brand_patterns: lowercase spellings that, when found in a post's text, mean the brand is named (the unambiguous ones)
- brand_patterns_in_context: spellings that also mean something else (a two-word split, a generic word); count only next to a context word
- brand_context: 6 to 10 lowercase words a post about this market would contain (products, problems, jargon)
- competitors: up to 5 direct competitors a buyer would compare the brand with, as they are spelled in posts
- also_competitors: other names in the same market worth treating as competitors when read, but not worth searching
- pain_words: 5 to 8 short phrases a buyer types when they have the problem the brand solves, e.g. "landing in spam"
- reddit_subreddits: 3 to 8 subreddit names (no r/) where those buyers post
Only use what the website says or what is common knowledge about this market. Lowercase everything except brand names."""


# ---- .env ----------------------------------------------------------------------------------------------------------

def load_env(path: Path) -> None:
    """KEY=VALUE lines into os.environ (existing values win). Inline `  # comment` after an unquoted value is dropped."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = re.split(r"\s+#", v, 1)[0].strip().strip('"').strip("'")
        if v:
            os.environ.setdefault(k.strip(), v)


def save_env(path: Path, key: str, value: str) -> None:
    if not path.exists():
        example = path.with_name(".env.example")
        path.write_text(example.read_text() if example.exists() else "")
    lines = path.read_text().splitlines()
    for i, line in enumerate(lines):
        if line.split("=", 1)[0].strip() == key:
            lines[i] = f"{key}={value}"
            break
    else:
        lines.append(f"{key}={value}")
    path.write_text("\n".join(lines) + "\n")


# ---- website -------------------------------------------------------------------------------------------------------

def fetch_page(url: str) -> str:
    if not url.startswith("http"):
        url = "https://" + url
    req = urllib.request.Request(url, headers={"user-agent": "Mozilla/5.0 (social-listening setup)"})
    with urllib.request.urlopen(req, timeout=15) as res:
        return res.read(100_000).decode("utf-8", "replace")


def page_text(html: str, cap: int = 8000) -> str:
    html = re.sub(r"<(script|style|svg|noscript)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    text = htmlmod.unescape(re.sub(r"<[^>]+>", " ", html))
    return re.sub(r"\s+", " ", text).strip()[:cap]


def social_links(html: str) -> dict:
    """The first X handle, LinkedIn company slug and any subreddits linked from the page."""
    x = re.findall(r"https?://(?:www\.)?(?:x|twitter)\.com/(?!intent|share|home|search)([A-Za-z0-9_]{1,15})\b", html)
    li = re.findall(r"https?://(?:www\.)?linkedin\.com/company/([A-Za-z0-9_-]+)", html)
    rd = re.findall(r"https?://(?:www\.)?reddit\.com/r/([A-Za-z0-9_]+)", html)
    return {"x": x[0] if x else None, "linkedin": li[0] if li else None, "subreddits": sorted(set(rd))}


def draft_profile(ask, name: str, handle: str, text: str, links: dict) -> Profile:
    user = f"brand: {name}\nx handle: @{handle}\nlinkedin company: {links.get('linkedin') or 'unknown'}\nsubreddits linked from the site: {links.get('subreddits') or 'none'}\n\nwebsite text:\n{text}"
    res = ask(PROFILE_PROMPT, user, Profile.model_json_schema())
    if not res.get("structured_output"):
        raise RuntimeError(f"Sonnet gave no profile: {str(res.get('result'))[:200]}")
    return Profile.model_validate(res["structured_output"])


# ---- the file ------------------------------------------------------------------------------------------------------

def toml_text(cfg: dict) -> str:
    j = lambda v: json.dumps(v, ensure_ascii=False)  # TOML strings and string arrays are JSON strings and arrays
    return f"""# What the system watches for {cfg['name']}. Written by `listening init`; edit freely.
name = {j(cfg['name'])}
x_handle = {j(cfg['x_handle'])}
daily_cap_usd = {cfg['daily_cap_usd']}          # treg spend per local day; polling stops when it is reached
alert_max_age_days = {cfg['alert_max_age_days']}       # a post older than this is stored and tagged but never alerted

what = {j(cfg['what'])}   # one line the tagger reads
staff = {j(cfg['staff'])}   # founders and team, names or handles: their posts are never alerted, never a mention
brand_terms = {j(cfg['brand_terms'])}               # searched on every platform
brand_patterns = {j(cfg['brand_patterns'])}            # a post whose text contains one of these is a brand mention: never noise, always in Slack
# A spelling that also means something else is a mention only next to a word from brand_context
brand_patterns_in_context = {j(cfg['brand_patterns_in_context'])}
brand_context = {j(cfg['brand_context'])}
competitors = {j(cfg['competitors'])}                      # searched hourly
also_competitors = {j(cfg['also_competitors'])}                                         # treated as competitors when read, not searched
pain_words  = {j(cfg['pain_words'])}
# Reddit pain and competitor searches are kept only inside these subreddits; brand searches are kept anywhere. Empty = keep all.
reddit_subreddits = {j(cfg['reddit_subreddits'])}

[watchlist]
x = {j(cfg['watchlist']['x'])}          # X handles without the @
linkedin = {j(cfg['watchlist']['linkedin'])}   # LinkedIn profile slugs, e.g. "williamhgates" from linkedin.com/in/williamhgates
"""


# ---- the wizard ----------------------------------------------------------------------------------------------------

def _step(n: int, title: str, log) -> None:
    log(f"\n== Step {n} of {STEPS}: {title} ==")


def _ask_list(label: str, current: list[str], input_fn, log) -> list[str]:
    log(f"  {label}: {', '.join(current) if current else '(none)'}")
    raw = input_fn("  Enter to keep, or type a new comma-separated list: ").strip()
    return [s.strip() for s in raw.split(",") if s.strip()] if raw else current


def _num(raw: str, default, kind, log):
    try:
        return kind(raw) if raw.strip() else default
    except ValueError:
        log(f"  {raw!r} is not a number; using {default}")
        return default


def _last_cost(db) -> str:
    row = db.execute("select cost_usd, status from calls order by id desc limit 1").fetchone()
    return f"${row['cost_usd']:.5f} ({row['status']})" if row else "no call"


def run(root: Path, db, *, ask=tagger.claude, http=None, fetch=fetch_page, input_fn=input, secret_fn=getpass.getpass,
        send=slack_post, tick_fn=None, log=print) -> dict | None:
    """Returns the written config, or None when the user stopped. tick_fn(cfg, send) runs the first tick when given."""
    env_path = root / ".env"
    kw = {"http": http} if http else {}

    _step(1, "check the machine", log)
    load_env(env_path)
    if not (os.environ.get("ANTHROPIC_API_KEY") or shutil.which("claude")):
        log("  Sonnet needs either the `claude` CLI logged in to a Claude subscription, or ANTHROPIC_API_KEY in .env. Install one and run init again.")
        return None
    log(f"  Sonnet via {'API key' if os.environ.get('ANTHROPIC_API_KEY') else 'claude CLI (subscription)'}. Python and uv: ok.")

    _step(2, "keys (saved to .env, never shown)", log)
    for key, why, required in (("TREG_API_KEY", "the data API, from treg.to", True),
                               ("SLACK_WEBHOOK_URL", "Slack > Apps > Incoming Webhooks > Add to channel", True),
                               ("TYPESAFE_API_KEY", "optional: Jev pre-tags every post for ~$0.00002 and cuts Sonnet use by about 80%", False)):
        if os.environ.get(key):
            log(f"  {key}: already set")
            continue
        val = secret_fn(f"  {key} ({why}){'' if required else ', Enter to skip'}: ").strip()
        if not val and required:
            log(f"  {key} is required. Run init again when you have it.")
            return None
        if val:
            os.environ[key] = val
            save_env(env_path, key, val)
            log(f"  {key}: saved")

    _step(3, "the brand", log)
    name = re.sub(r"[^a-z0-9_-]", "", input_fn("  Brand name (one word, lowercase, becomes brands/<name>.toml): ").strip().lower().replace(" ", ""))
    if not name:
        log("  a name is needed.")
        return None
    site = input_fn("  Website (homepage URL): ").strip()
    html = ""
    try:
        html = fetch(site) if site else ""
    except Exception as e:  # a site that blocks bots is not a reason to stop
        log(f"  could not read {site}: {str(e)[:120]}. Sonnet will work from the name alone.")
    links = social_links(html)
    guess = links["x"] or name
    handle = (input_fn(f"  X handle [{guess}]: ").strip().lstrip("@") or guess)

    _step(4, "Sonnet drafts the brand file from the website", log)
    try:
        prof = draft_profile(ask, name, handle, page_text(html), links)
    except Exception as e:
        log(f"  {str(e)[:200]}")
        return None
    cfg = {"name": name, "x_handle": handle, **prof.model_dump()}
    for sub in links["subreddits"]:
        if sub.lower() not in {s.lower() for s in cfg["reddit_subreddits"]}:
            cfg["reddit_subreddits"].append(sub)

    _step(5, "review (Enter keeps a line)", log)
    log(f"  what: {cfg['what']}")
    cfg["what"] = input_fn("  Enter to keep, or type a new line: ").strip() or cfg["what"]
    for field in LISTS:
        cfg[field] = _ask_list(field, cfg[field], input_fn, log)
    cfg["competitors"] = cfg["competitors"][:5]

    _step(6, "test searches (the Treg key, real posts, real cost)", log)
    cfg.update(daily_cap_usd=1.50, alert_max_age_days=14, watchlist={"x": [], "linkedin": []})
    for platform in ("x", "linkedin", "reddit"):
        term = cfg["brand_terms"] if platform == "x" else cfg["brand_terms"][0]
        try:
            posts = sources.search(db, cfg, platform, "brand", term, log=log, **kw)
        except (treg.TregError, treg.CapHit) as e:
            log(f"  {platform}: {str(e)[:160]}")
            continue
        log(f"  {platform}: {len(posts)} posts, {_last_cost(db)}")
        for p in posts[:3]:
            log(f"    - {p['author']}: {p['text'][:110]!r}")

    _step(7, "watchlist: people already talking about the pain", log)
    people: dict[str, int] = {}
    try:
        for p in sources.search(db, cfg, "x", "pain", cfg["pain_words"], log=log, **kw):
            if p["author"] and re.fullmatch(r"[A-Za-z0-9_]{1,15}", p["author"]):  # a handle, not a display name from a routed answer
                people[p["author"]] = max(people.get(p["author"], 0), p["author_followers"] or 0)
    except (treg.TregError, treg.CapHit) as e:
        log(f"  x pain search: {str(e)[:160]}")
    top = sorted(people.items(), key=lambda kv: -kv[1])[:10]
    if top:
        for i, (who, n) in enumerate(top, 1):
            log(f"  {i:2}. @{who} ({n:,} followers)")
        picks = input_fn("  Numbers to watch, comma-separated (Enter for none): ").strip()
        cfg["watchlist"]["x"] = [top[int(s) - 1][0] for s in re.findall(r"\d+", picks) if 0 < int(s) <= len(top)]
    else:
        log("  nobody found yet; add X handles later in the brand file.")
    li = input_fn("  LinkedIn people to watch, profile slugs comma-separated (Enter for none): ").strip()
    cfg["watchlist"]["linkedin"] = [s.strip().rstrip("/").split("/")[-1] for s in li.split(",") if s.strip()]

    _step(8, "spend cap and write the file", log)
    cfg["daily_cap_usd"] = _num(input_fn("  Daily Treg cap in USD [1.50]: "), 1.50, float, log)
    cfg["alert_max_age_days"] = _num(input_fn("  Alert on posts up to how many days old? [14] (3 once you trust the tags): "), 14, int, log)
    path = root / "brands" / f"{name}.toml"
    if path.exists() and input_fn(f"  {path.name} exists. Type yes to overwrite: ").strip().lower() != "yes":
        log("  kept the existing file; nothing written.")
        return None
    path.parent.mkdir(exist_ok=True)
    path.write_text(toml_text(cfg))
    tomllib.loads(path.read_text())  # proves it parses
    log(f"  wrote {path.relative_to(root)}")
    try:
        send(f":white_check_mark: listening is set up for {name}; alerts will land here")
        log("  Slack: test line sent")
    except Exception as e:
        log(f"  Slack failed: {str(e)[:120]}. Check SLACK_WEBHOOK_URL in .env.")

    _step(9, "first tick", log)
    if tick_fn:
        log(f"  A fresh database stores up to {cfg['alert_max_age_days']} days of posts and may alert 20 to 60 times on the first run.")
        choice = input_fn("  [s]end alerts to Slack / [p]rint them here / [n]o tick now [p]: ").strip().lower() or "p"
        if choice in ("s", "p"):
            printer = lambda text: print("---- ALERT ----\n" + text + "\n", flush=True)
            r = tick_fn(cfg, send if choice == "s" else printer)
            log(f"  tick: {json.dumps(r)}")
    uv = shutil.which("uv") or "/path/to/uv"
    log(f"""
Done. Next:

Every 10 minutes on this Mac (while it is awake):
  sed -e "s#/path/to/social-listening#{root}#g" -e "s#/path/to/uv#{uv}#g" launchd/io.martechs.listening.plist > ~/Library/LaunchAgents/io.martechs.listening.plist
  launchctl load ~/Library/LaunchAgents/io.martechs.listening.plist

Or in the cloud (Trigger.dev + Turso), see README section 7:
  brew install tursodatabase/tap/turso && turso auth login
  turso db create listening --tursodb && turso db show listening && turso db tokens create listening
  npm install && npx trigger.dev@latest login     # then put your project ref in trigger.config.ts
  Dashboard env vars: TREG_API_KEY SLACK_WEBHOOK_URL ANTHROPIC_API_KEY TYPESAFE_API_KEY TURSO_DATABASE_URL TURSO_AUTH_TOKEN
                      LISTENING_BRAND={name} TZ=<your timezone>
  npx trigger.dev@latest deploy

Check any time:  uv run --env-file .env python -m listening doctor""")
    return cfg
