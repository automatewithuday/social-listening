"""Treg endpoints for each platform and the normalisers that turn their answers into mention rows."""
import hashlib
import re
from datetime import datetime, timedelta

from . import treg

# platform -> (endpoint, params for a keyword search)
SEARCH = {
    "x": lambda term: ("getxapi.x.search.posts", {"q": _x_query(term), "product": "Latest"}),
    "linkedin": lambda term: ("scrapecreators.x.v1-linkedin-search-posts", {"query": term, "date_posted": "last-week"}),
    "reddit": lambda term: ("crawl4ai.reddit.search.posts", {"query": term, "sort": "new", "limit": 25}),
}
# Smart Router fallback per platform: the routed id and the params it takes
ROUTED = {
    "x": lambda term: ("treg.x.search.posts", {"q": _x_query(term)}),
    "linkedin": lambda term: ("treg.linkedin.search.posts", {"q": term, "date_posted": "last-week"}),
    "reddit": lambda term: ("treg.reddit.search.posts", {"q": term, "sort": "new"}),
}
WATCH = {
    "x": lambda handle: ("getxapi.x.search.posts", {"q": f"from:{handle.lstrip('@')} -filter:replies", "product": "Latest"}),
    "linkedin": lambda slug: ("tikhub.x.linkedin-web-v2-get-user-posts", {"url": f"https://www.linkedin.com/in/{slug.rstrip('/').split('/')[-1]}/"}),
}


def _x_query(terms) -> str:
    """One term, or a list joined with OR: getxapi rate-limits ten back-to-back searches, so a list's terms go in one call."""
    terms = [terms] if isinstance(terms, str) else list(terms)
    q = " OR ".join(f'"{t}"' if " " in t else t for t in terms)
    if len(terms) > 1:
        q = f"({q})"
    since = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
    return f"{q} -filter:retweets since:{since}"


def found_by(text: str, terms: list[str]) -> str:
    """Which term of a merged query a post matched; the first term when X matched something we cannot see (a link, a handle)."""
    low = text.lower()
    return next((t for t in terms if t.lstrip("@").lower() in low), terms[0])


def _local(ts: str | None, fmt: str | None = None) -> str | None:
    if not ts:
        return None
    try:
        d = datetime.strptime(ts, fmt) if fmt else datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return d.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")
    except ValueError:
        return None


def _base(brand, platform, list_, term, **f) -> dict:
    return {"brand": brand, "platform": platform, "list": list_, "term": term, "author": None, "author_url": None,
            "author_followers": None, "posted_at": None, **f}


def normalise(platform: str, body: dict, brand: str, list_: str, term: str) -> list[dict]:
    return {"x": _x, "linkedin": _linkedin, "linkedin_user": _linkedin_user, "reddit": _reddit}[platform](body, brand, list_, term)


# provider prefix -> the normaliser that reads its raw rows (used when the router served one we already know)
RAW_BY_PROVIDER = {"getxapi": "x", "scrapecreators": "linkedin", "crawl4ai": "reddit"}


def normalise_routed(platform: str, body: dict, brand: str, list_: str, term: str) -> list[dict]:
    """A routed answer is {output: {posts: [...]}, raw, _treg: {served_by}}. Known provider: read its raw rows with the
    normaliser we already trust. Anyone else: read the common fields off output.posts."""
    served = str((body.get("_treg") or {}).get("served_by") or "")
    prov = served.split(".")[0]
    if RAW_BY_PROVIDER.get(prov) == platform and isinstance(body.get("raw"), dict):
        return normalise(platform, body["raw"], brand, list_, term)
    out = []
    for p in ((body.get("output") or {}).get("posts") or []):
        url = p.get("url") or p.get("link") or ""
        pid = p.get("id") or (re.search(r"(\d{8,})", url).group(1) if re.search(r"(\d{8,})", url) else hashlib.sha1(url.encode()).hexdigest()[:16])
        if not url and not p.get("id"):
            continue
        a = p.get("author") if isinstance(p.get("author"), dict) else {}
        author = (a.get("name") or a.get("username") or a.get("userName") or p.get("author_name")
                  or (p.get("author") if isinstance(p.get("author"), str) else None))
        handle = a.get("username") or a.get("userName")  # a display name ("Inboxkit | Cold Email Infrastructure") is not a URL
        author_url = a.get("url") or p.get("author_url") or (f"https://x.com/{handle}" if platform == "x" and handle else None)
        text = p.get("text") or p.get("description") or p.get("title") or ""
        out.append(_base(brand, platform, list_, term, id=f"{platform}:{pid}", author=author, author_url=author_url,
                         author_followers=a.get("followers"), url=url, text=text,
                         posted_at=_local(p.get("created_at") or p.get("created") or p.get("posted_at") or p.get("date")),
                         reply_to=p.get("in_reply_to_id") or p.get("inReplyToId") or p.get("reply_to_id")))
    return out


def _x(body, brand, list_, term):
    out = []
    for t in body.get("tweets", []):
        a = t.get("author") or {}
        out.append(_base(brand, "x", list_, term, id=f"x:{t['id']}", author=a.get("userName"), author_url=a.get("url"),
                         author_followers=a.get("followers"), url=t.get("url") or f"https://x.com/i/status/{t['id']}",
                         text=t.get("text") or "", posted_at=_local(t.get("createdAt"), "%a %b %d %H:%M:%S %z %Y"),
                         reply_to=t.get("inReplyToId")))
    return out


def _linkedin(body, brand, list_, term):
    out = []
    for p in body.get("posts", []):
        url = p.get("url") or ""
        if not url:
            continue
        m = re.search(r"activity-(\d+)", url)
        pid = m.group(1) if m else hashlib.sha1(url.encode()).hexdigest()[:16]
        a = p.get("author") or {}
        out.append(_base(brand, "linkedin", list_, term, id=f"linkedin:{pid}", author=a.get("name"), author_url=a.get("url"),
                         author_followers=a.get("followers"), url=url, text=p.get("description") or "",
                         posted_at=_local(p.get("datePublished"))))
    return out


def _linkedin_user(body, brand, list_, term):
    """tikhub user posts: body.data.data[] with id, text, url, created_at, author{full_name, url}."""
    out = []
    for p in ((body.get("data") or {}).get("data") or []):
        url = p.get("url") or ""
        m = re.search(r"activity[:-](\d+)", url)
        pid = m.group(1) if m else p.get("id")
        if not pid:
            continue
        a = p.get("author") or {}
        out.append(_base(brand, "linkedin", list_, term, id=f"linkedin:{pid}", author=a.get("full_name"), author_url=a.get("url"),
                         url=url or f"https://www.linkedin.com/feed/update/urn:li:activity:{pid}", text=p.get("text") or "",
                         posted_at=_local(p.get("created_at"))))
    return out


def _reddit(body, brand, list_, term):
    out = []
    for r in body.get("rows", []):
        text = (r.get("title") or "") + ("\n" + r["text"] if r.get("text") else "")
        out.append(_base(brand, "reddit", list_, term, id=f"reddit:{r['id']}", author=r.get("author"),
                         author_url=f"https://www.reddit.com/u/{r['author']}" if r.get("author") else None,
                         url=r.get("url") or r.get("link"), text=text, posted_at=_local(r.get("created")),
                         subreddit=r.get("subreddit")))
    return out


STORE_DAYS = 14  # a search result older than this is not stored: X "inbox kit" once returned posts from 2017


def keep(cfg, list_, p) -> bool:
    """Pain and competitor searches on Reddit stay inside the subreddits that ever produced an alert (cfg.reddit_subreddits);
    a brand search is kept wherever it lands. Nothing older than STORE_DAYS is stored."""
    if p.get("posted_at") and p["posted_at"] < (datetime.now() - timedelta(days=STORE_DAYS)).isoformat(timespec="seconds"):
        return False
    subs = cfg.get("reddit_subreddits")
    if subs and p["platform"] == "reddit" and list_ != "brand" and p.get("subreddit"):
        return p["subreddit"].lower() in {s.lower() for s in subs}
    return True


def search(db, cfg, platform, list_, term, http=None, log=print) -> list[dict]:
    """The pinned provider first (cheapest, best uptime, known shape). If it errors, the Smart Router once, with the
    failed provider excluded and the whole waterfall capped at the per-call cap. CapHit always propagates."""
    kw = {"http": http} if http else {}
    endpoint, params = SEARCH[platform](term)
    try:
        body = treg.call(db, cfg["name"], cfg["daily_cap_usd"], endpoint, params, **kw)
        posts = normalise(platform, body, cfg["name"], list_, term)
    except treg.TregError as e:
        log(f"{endpoint} failed ({e.args[0][:80]}); trying the router")
        routed, rparams = ROUTED[platform](term)
        body = treg.call(db, cfg["name"], cfg["daily_cap_usd"], routed, rparams, headers={"x-treg-route-exclude": endpoint.split(".")[0]}, **kw)
        posts = normalise_routed(platform, body, cfg["name"], list_, term)
    if isinstance(term, list):
        for p in posts:
            p["term"] = found_by(p["text"], term)
    return [p for p in posts if keep(cfg, list_, p)]


def enrich(db, cfg, p, http=None) -> str | None:
    """The text the tagger should read, when the search gave too little: a Reddit post's body (search returns titles),
    or the parent of an X reply (the parent is usually the post worth answering). None when nothing was added."""
    kw = {"http": http} if http else {}
    if p["platform"] == "reddit" and "\n" not in p["text"]:
        body = treg.call(db, cfg["name"], cfg["daily_cap_usd"], "treg.reddit.post.detail:free", {"post_id": "t3_" + p["id"].split(":", 1)[1]}, **kw)
        md = (((body.get("output") or {}).get("post") or {}).get("content") or {}).get("markdown") or ""
        return f"{p['text']}\n{md[:4000]}" if md.strip() else None
    if p["platform"] == "x":
        parent = p.get("reply_to")
        if not parent and p["text"].lstrip().startswith("@"):  # a routed answer carries no reply id; the post's own detail does
            body = treg.call(db, cfg["name"], cfg["daily_cap_usd"], "getxapi.x.post.detail", {"id": p["id"].split(":", 1)[1]}, **kw)
            parent = (body.get("data") or {}).get("inReplyToId")
        if parent:
            body = treg.call(db, cfg["name"], cfg["daily_cap_usd"], "getxapi.x.post.detail", {"id": str(parent)}, **kw)
            d = body.get("data") or {}
            if d.get("text"):
                who = (d.get("author") or {}).get("userName")
                return f"replying to {'@' + who if who else 'a post'}: {d['text'][:1500]}\n\n{p['text']}"
    return None


def watch(db, cfg, platform, handle, http=None) -> list[dict]:
    endpoint, params = WATCH[platform](handle)
    body = treg.call(db, cfg["name"], cfg["daily_cap_usd"], endpoint, params, **({"http": http} if http else {}))
    return normalise("linkedin_user" if platform == "linkedin" else platform, body, cfg["name"], "watchlist", handle)
