"""SQLite on disk, or Turso (hosted SQLite over HTTP) when TURSO_DATABASE_URL is set: the cloud has no persistent disk.
One connection per tick; the schema is applied on every connect (idempotent). Dates are computed here, not in SQL,
so "today" is this process's local day (TZ) whatever clock the database server runs on."""
import os
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

SCHEMA = Path(__file__).with_name("schema.sql").read_text()


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def today(days_ago: int = 0) -> str:
    return (date.today() - timedelta(days=days_ago)).isoformat()


def connect(path: str = "data/listening.db"):
    url = os.environ.get("TURSO_DATABASE_URL")
    if url and path != ":memory:":
        import socket
        import turso_serverless
        socket.setdefaulttimeout(30)  # ponytail: turso_serverless opens urllib without a timeout; process-wide default, Treg sets its own
        def fresh():
            c = turso_serverless.connect(url, auth_token=os.environ.get("TURSO_AUTH_TOKEN"))
            c.row_factory = turso_serverless.Row
            return c
        db = _Retrying(fresh)
        db.executescript(SCHEMA)
        _migrate(db)
        return db
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("pragma journal_mode=wal")
    db.executescript(SCHEMA)
    _migrate(db)
    return db


def _migrate(db):
    """Columns added after the first schema. `create table if not exists` cannot add them."""
    cols = {r[1] for r in db.execute("pragma table_info(mentions)").fetchall()}
    if "role" not in cols:
        db.execute("alter table mentions add column role text")  # buyer | provider_staff | seller | other
        db.commit()


RECONNECT_ON = ("timed out", "HTTP status 5", "stream not found")  # the last: Turso closes an idle HTTP session during a slow Treg call


class _Retrying:
    """Every statement to Turso is one HTTP request; a tick makes hundreds. One timeout or expired session must not
    kill the tick. Retries execute/executemany/executescript/commit three times on a fresh connection. Every write
    here is committed right after it is made and is idempotent (insert or ignore / replace, update by id), so a
    retry on a new session is safe."""

    def __init__(self, factory):
        self._factory = factory
        self._c = factory()

    def __getattr__(self, name):
        if name not in ("execute", "executemany", "executescript", "commit"):
            return getattr(self._c, name)

        def call(*a, **kw):
            import time
            for attempt in range(3):
                try:
                    return getattr(self._c, name)(*a, **kw)
                except Exception as e:  # turso_serverless.OperationalError
                    if attempt == 2 or not any(m in str(e) for m in RECONNECT_ON):
                        raise
                    time.sleep(2 * (attempt + 1))
                    self._c = self._factory()
        return call

    def __setattr__(self, name, value):
        if name in ("_c", "_factory"):
            object.__setattr__(self, name, value)
        else:
            setattr(self._c, name, value)


def spent_today(db, brand: str) -> float:
    row = db.execute(
        "select coalesce(sum(cost_usd), 0) from calls where brand = ? and created_at >= ?", (brand, today())
    ).fetchone()
    return float(row[0])


def record_call(db, brand, endpoint, params_json, cost_usd, status, ms) -> None:
    db.execute(
        "insert into calls (brand, endpoint, params_json, cost_usd, status, ms, created_at) values (?, ?, ?, ?, ?, ?, ?)",
        (brand, endpoint, params_json, cost_usd, status, ms, now()),
    )
    db.commit()


LINE_SEPARATORS = str.maketrans({c: " " for c in "\u2028\u2029\x85"})


def clean(v):
    """turso_serverless splits a response on str.splitlines(), so a stored U+2028, U+2029 or U+0085 breaks every later read
    of that row (one LinkedIn post with U+2028 stalled tagging for a day). JSON escapes the other line-ending bytes."""
    return v.translate(LINE_SEPARATORS) if isinstance(v, str) else v


def insert_mention(db, m: dict) -> bool:
    """True if new. Dedupe is the primary key."""
    cols = ("id", "brand", "platform", "list", "term", "author", "author_url", "author_followers", "url", "text", "posted_at")
    cur = db.execute(
        """insert or ignore into mentions (id, brand, platform, list, term, author, author_url, author_followers, url, text, posted_at, found_at)
           values (:id, :brand, :platform, :list, :term, :author, :author_url, :author_followers, :url, :text, :posted_at, :found_at)""",
        {**{k: clean(m.get(k)) for k in cols}, "found_at": now()},  # a post dict may carry fetch-only keys (reply_to, subreddit)
    )
    db.commit()
    return cur.rowcount == 1


def due(db, brand: str, job: str, every_minutes: int) -> bool:
    row = db.execute("select last_run_at from jobs where brand = ? and job = ?", (brand, job)).fetchone()
    if row is None:
        return True
    return datetime.fromisoformat(row[0]) <= datetime.now() - timedelta(minutes=every_minutes)


def mark_run(db, brand: str, job: str) -> None:
    db.execute("insert or replace into jobs (brand, job, last_run_at) values (?, ?, ?)", (brand, job, now()))
    db.commit()


def ran_today(db, brand: str, job: str) -> bool:
    row = db.execute(
        "select 1 from jobs where brand = ? and job = ? and last_run_at >= ?", (brand, job, today())
    ).fetchone()
    return row is not None
