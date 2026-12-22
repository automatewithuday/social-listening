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
WATCH = {
    "x": lambda handle: ("getxapi.x.search.posts", {"q": f"from:{handle.lstrip('@')} -filter:replies", "product": "Latest"}),
    "linkedin": lambda slug: ("tikhub.x.linkedin-web-v2-get-user-posts", {"url": f"https://www.linkedin.com/in/{slug.rstrip('/').split('/')[-1]}/"}),
}


def _x_query(term: str) -> str:
    q = f'"{term}"' if " " in term else term
    since = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
    return f"{q} -filter:retweets since:{since}"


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


def _x(body, brand, list_, term):
    out = []
    for t in body.get("tweets", []):
        a = t.get("author") or {}
        out.append(_base(brand, "x", list_, term, id=f"x:{t['id']}", author=a.get("userName"), author_url=a.get("url"),
                         author_followers=a.get("followers"), url=t.get("url") or f"https://x.com/i/status/{t['id']}",
                         text=t.get("text") or "", posted_at=_local(t.get("createdAt"), "%a %b %d %H:%M:%S %z %Y")))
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
                         url=r.get("url") or r.get("link"), text=text, posted_at=_local(r.get("created"))))
    return out


def search(db, cfg, platform, list_, term, http=None) -> list[dict]:
    endpoint, params = SEARCH[platform](term)
    body = treg.call(db, cfg["name"], cfg["daily_cap_usd"], endpoint, params, **({"http": http} if http else {}))
    return normalise(platform, body, cfg["name"], list_, term)


def watch(db, cfg, platform, handle, http=None) -> list[dict]:
    endpoint, params = WATCH[platform](handle)
    body = treg.call(db, cfg["name"], cfg["daily_cap_usd"], endpoint, params, **({"http": http} if http else {}))
    return normalise("linkedin_user" if platform == "linkedin" else platform, body, cfg["name"], "watchlist", handle)
