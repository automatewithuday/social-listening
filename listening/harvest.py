"""Engagers of the posts that mattered: X repliers and reposters, LinkedIn reactions and comments. Saved as leads, nothing more.
Reddit has no cheap engager endpoint and is skipped. Each alerted mention is harvested once."""
from . import db as dbm
from . import treg

# platform -> [(endpoint, params builder, kind, rows extractor)]; shapes checked live in step 4
X = [
    ("getxapi.x.post.comments", lambda pid: {"id": pid}, "comment"),
    ("getxapi.x.post.reposters", lambda pid: {"id": pid}, "repost"),
]
LINKEDIN = [
    ("harvestapi.linkedin.post.reactions", lambda url: {"post": url}, "like"),
    ("crawl4ai.linkedin.post.comments", lambda url: {"post": url, "limit": 20}, "comment"),
]


def _people(body) -> list[dict]:
    """Find user-like objects anywhere in the answer: anything with a handle/username and a url."""
    out, seen = [], set()

    def walk(o):
        if isinstance(o, dict):
            author = o.get("author") if isinstance(o.get("author"), str) else None
            handle = o.get("userName") or o.get("username") or o.get("screen_name") or o.get("publicIdentifier") or o.get("linkedinUrl") or o.get("profileUrl") or o.get("author_url") or author
            name = o.get("name") or o.get("fullName") or author or " ".join(x for x in (o.get("firstName"), o.get("lastName")) if x)
            url = o.get("url") or o.get("profileUrl") or o.get("linkedinUrl") or o.get("author_url")
            if handle and (url or name) and handle not in seen:
                seen.add(handle)
                out.append({"handle": str(handle), "name": name or None, "url": url})
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(body)
    return out


def harvest(db, cfg, http=None, log=print) -> int:
    rows = db.execute("select * from mentions where brand = ? and alerted_at is not null and harvested_at is null and platform in ('x', 'linkedin')",
                      (cfg["name"],)).fetchall()
    n = 0
    for m in rows:
        key = m["id"].split(":", 1)[1] if m["platform"] == "x" else m["url"]
        for endpoint, params, kind in (X if m["platform"] == "x" else LINKEDIN):
            try:
                body = treg.call(db, cfg["name"], cfg["daily_cap_usd"], endpoint, params(key), **({"http": http} if http else {}))
            except treg.TregError as e:
                log(f"harvest error {m['id']} {kind}: {e.args[0]}")
                continue
            for p in _people(body):
                if p["handle"] == m["author"]:
                    continue
                db.execute("insert or ignore into engagers (mention_id, platform, handle, name, url, kind, found_at) values (?, ?, ?, ?, ?, ?, ?)",
                           (m["id"], m["platform"], p["handle"], p["name"], p["url"], kind, dbm.now()))
                n += 1
        db.execute("update mentions set harvested_at = ? where id = ?", (dbm.now(), m["id"]))
        db.commit()
    if rows:
        log(f"harvested {n} engagers from {len(rows)} posts")
    return n
