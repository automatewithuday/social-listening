"""One tick: poll what is due, tag, alert, harvest, morning note. launchd runs it every 10 minutes."""
from datetime import datetime

from . import db as dbm
from . import sources
from .treg import CapHit, TregError

HOURLY = 55  # minutes; a 10-minute tick never lands exactly on the hour


def _poll(db, cfg, platform, list_, terms, http, log, kind="search") -> int:
    new = 0
    fetch = sources.search if kind == "search" else sources.watch
    if platform == "x" and kind == "search":  # one OR query per list, see sources._x_query
        terms = [list(terms)] if terms else []
    for term in terms:
        try:
            posts = fetch(db, cfg, platform, list_, term, http=http, log=log) if kind == "search" else fetch(db, cfg, platform, term, http=http)
        except TregError as e:
            log(f"error {platform} {term!r}: {e.args[0]}")
            continue
        for p in posts:
            if not dbm.insert_mention(db, p):
                continue
            new += 1
            try:
                text = sources.enrich(db, cfg, p, http=http)
            except TregError as e:
                log(f"enrich {p['id']}: {e.args[0][:120]}")
                continue
            if text:
                db.execute("update mentions set text = ? where id = ?", (text, p["id"]))
                db.commit()
    return new


def poll(db, cfg, http=None, log=print) -> int:
    """Returns the number of new mentions. Raises CapHit when the daily cap is reached."""
    b = cfg["name"]
    new = 0
    new += _poll(db, cfg, "x", "brand", cfg["brand_terms"], http, log)
    for job, platform, lists in (
        ("x_other", "x", (("competitor", cfg["competitors"]), ("pain", cfg["pain_words"]))),
        ("linkedin", "linkedin", (("brand", cfg["brand_terms"]), ("competitor", cfg["competitors"]), ("pain", cfg["pain_words"]))),
        ("reddit", "reddit", (("brand", cfg["brand_terms"]), ("competitor", cfg["competitors"]), ("pain", cfg["pain_words"]))),
    ):
        if dbm.due(db, b, job, HOURLY):
            for list_, terms in lists:
                new += _poll(db, cfg, platform, list_, terms, http, log)
            dbm.mark_run(db, b, job)
    if dbm.due(db, b, "watchlist", HOURLY):
        for platform in ("x", "linkedin"):
            new += _poll(db, cfg, platform, "watchlist", cfg["watchlist"].get(platform, []), http, log, kind="watch")
        dbm.mark_run(db, b, "watchlist")
    return new


def run(db, cfg, *, http=None, send, ask, morning=None, harvest=None, log=print, hour=None) -> dict:
    from .tagger import alert_pending, tag_untagged

    out = {"new": 0, "tagged": 0, "alerted": 0, "cap_hit": False}
    try:
        out["new"] = poll(db, cfg, http=http, log=log)
    except CapHit as e:
        out["cap_hit"] = True
        log(str(e))
        if not dbm.ran_today(db, cfg["name"], "cap_alert"):
            send(f":octagonal_sign: {e}")
            dbm.mark_run(db, cfg["name"], "cap_alert")
    log(f"inserted {out['new']}")
    out["tagged"] = tag_untagged(db, cfg, ask, log=log)
    out["alerted"] = alert_pending(db, cfg, send, log=log)
    if harvest and not out["cap_hit"]:
        try:
            out["harvested"] = harvest(db, cfg, http=http, log=log)
        except CapHit as e:
            log(str(e))
    h = datetime.now().hour if hour is None else hour
    if morning and h == 7 and not dbm.ran_today(db, cfg["name"], "morning"):
        send(morning(db, cfg))
        dbm.mark_run(db, cfg["name"], "morning")
        out["morning"] = True
    return out
