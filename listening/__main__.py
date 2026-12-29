"""uv run --env-file .env python -m listening <command>"""
import argparse
import json
import os
import sys
import tomllib
from pathlib import Path

from . import db as dbm
from . import sources, tagger, tick
from .slack import post as slack_post

ROOT = Path(__file__).resolve().parent.parent


def brands() -> list[dict]:
    return [tomllib.loads(p.read_text()) for p in sorted((ROOT / "brands").glob("*.toml"), key=lambda p: (p.stem == "example", p.name))]


def brand(name: str | None) -> dict:
    bs = brands()
    if name:
        return next(b for b in bs if b["name"] == name)
    return bs[0]


def _ask(cfg):
    """Who tags: Jev then Sonnet when TYPESAFE_API_KEY is set (read at call time: init may have just saved it), else Sonnet."""
    if not os.environ.get("TYPESAFE_API_KEY"):
        return tagger.ask_model
    from functools import partial
    return partial(tagger.ask_cascade, cfg=cfg)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="listening")
    ap.add_argument("--brand", default=os.environ.get("LISTENING_BRAND"), help="brand name (default: $LISTENING_BRAND, else the first file in brands/)")
    ap.add_argument("--db", default=str(ROOT / "data" / "listening.db"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="set up a new brand step by step: keys, brand file, test searches, first tick")
    sub.add_parser("tick", help="poll what is due, tag, alert, harvest, morning note")
    s = sub.add_parser("search", help="one search call, prints the posts and the cost")
    s.add_argument("platform", choices=list(sources.SEARCH))
    s.add_argument("term")
    s.add_argument("--list", default="brand")
    t = sub.add_parser("tag", help="tag untagged mentions")
    t.add_argument("--dry-run", action="store_true", help="print what the model returns, change nothing")
    sub.add_parser("morning", help="send the morning note now")
    sub.add_parser("doctor", help="check keys, config, database, today's spend")
    sub.add_parser("migrate", help="copy the local SQLite file into Turso (TURSO_DATABASE_URL), once; existing rows are kept")
    a = ap.parse_args(argv)

    if a.cmd == "init":
        from . import init
        from .harvest import harvest
        init.load_env(ROOT / ".env")  # init runs without --env-file; Turso, if configured, is picked up here
        db = dbm.connect(a.db)
        tick_fn = lambda cfg, send: tick.run(db, cfg, send=send, ask=_ask(cfg), harvest=harvest, log=lambda s: print(f"[{dbm.now()}] {cfg['name']}: {s}", flush=True))
        return 0 if init.run(ROOT, db, tick_fn=tick_fn) else 1

    cfg = brand(a.brand)
    db = dbm.connect(a.db)
    log = lambda s: print(f"[{dbm.now()}] {cfg['name']}: {s}", flush=True)

    if a.cmd == "migrate":
        if not os.environ.get("TURSO_DATABASE_URL"):
            sys.exit("set TURSO_DATABASE_URL and TURSO_AUTH_TOKEN first")
        import sqlite3
        src = sqlite3.connect(a.db)
        src.row_factory = sqlite3.Row
        for table in ("mentions", "engagers", "calls", "jobs"):
            rows = src.execute(f"select * from {table}").fetchall()
            if rows:
                cols = rows[0].keys()
                db.executemany(f"insert or ignore into {table} ({', '.join(cols)}) values ({', '.join('?' * len(cols))})", [tuple(r) for r in rows])
                db.commit()
            print(f"{table}: {len(rows)} rows copied")
        return

    if a.cmd == "doctor":
        print(f"database: {'Turso ' + os.environ['TURSO_DATABASE_URL'] if os.environ.get('TURSO_DATABASE_URL') else a.db}")
        for k in ("TREG_API_KEY", "SLACK_WEBHOOK_URL", "TYPESAFE_API_KEY", "ANTHROPIC_API_KEY"):
            print(f"{k}: {'set' if os.environ.get(k) else 'not set'}")
        import shutil
        print(f"tagging: {'Jev then Sonnet' if os.environ.get('TYPESAFE_API_KEY') else 'Sonnet only'}; "
              f"Sonnet via {'API key' if os.environ.get('ANTHROPIC_API_KEY') else 'claude CLI on subscription (' + (shutil.which('claude') or 'MISSING') + ')'}")
        print(f"brand: {cfg['name']}  cap ${cfg['daily_cap_usd']:.2f}  spent today ${dbm.spent_today(db, cfg['name']):.4f}")
        n = db.execute("select count(*), sum(tag is null), sum(alerted_at is not null) from mentions where brand = ?", (cfg["name"],)).fetchone()
        print(f"mentions: {n[0]} total, {n[1] or 0} untagged, {n[2] or 0} alerted")
        for r in db.execute("select job, last_run_at from jobs where brand = ?", (cfg["name"],)):
            print(f"job {r['job']}: last ran {r['last_run_at']}")
        return

    if a.cmd == "search":
        posts = sources.search(db, cfg, a.platform, a.list, a.term)
        for p in posts:
            print(f"- {p['author']} ({p['author_followers']}) {p['posted_at']} {p['url']}\n  {p['text'][:160]!r}")
        row = db.execute("select cost_usd, ms, status from calls order by id desc limit 1").fetchone()
        print(f"{len(posts)} posts, ${row['cost_usd']:.5f}, {row['ms']} ms, {row['status']}; today ${dbm.spent_today(db, cfg['name']):.4f}")
        return

    ask = _ask(cfg)
    send = slack_post
    if not os.environ.get("SLACK_WEBHOOK_URL"):
        log("SLACK_WEBHOOK_URL not set: alerts are printed here, not sent")
        send = lambda text: print("---- ALERT ----\n" + text + "\n", flush=True)

    if a.cmd == "tag":
        if a.dry_run:
            rows = db.execute("select * from mentions where brand = ? and tag is null limit ?", (cfg["name"], tagger.BATCH)).fetchall()
            for t in ask(tagger.system_prompt(cfg), rows):
                print(json.dumps(t.model_dump(), ensure_ascii=False))
            print(f"{len(rows)} posts read, nothing written")
        else:
            print(f"tagged {tagger.tag_untagged(db, cfg, ask, log=log)}")
        return

    if a.cmd == "morning":
        send(tagger.morning_note(db, cfg))
        print("sent")
        return

    if a.cmd == "tick":
        from .harvest import harvest
        r = tick.run(db, cfg, send=send, ask=ask, morning=tagger.morning_note, harvest=harvest, log=log)
        log(json.dumps(r))


if __name__ == "__main__":
    sys.exit(main())
