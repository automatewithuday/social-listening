"""SQLite on disk. One connection per tick; the schema is applied on every connect (idempotent)."""
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

SCHEMA = Path(__file__).with_name("schema.sql").read_text()


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def connect(path: str = "data/listening.db") -> sqlite3.Connection:
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("pragma journal_mode=wal")
    db.executescript(SCHEMA)
    return db


def spent_today(db, brand: str) -> float:
    row = db.execute(
        "select coalesce(sum(cost_usd), 0) from calls where brand = ? and created_at >= date('now', 'localtime')", (brand,)
    ).fetchone()
    return float(row[0])


def record_call(db, brand, endpoint, params_json, cost_usd, status, ms) -> None:
    db.execute(
        "insert into calls (brand, endpoint, params_json, cost_usd, status, ms, created_at) values (?, ?, ?, ?, ?, ?, ?)",
        (brand, endpoint, params_json, cost_usd, status, ms, now()),
    )
    db.commit()


def insert_mention(db, m: dict) -> bool:
    """True if new. Dedupe is the primary key."""
    cur = db.execute(
        """insert or ignore into mentions (id, brand, platform, list, term, author, author_url, author_followers, url, text, posted_at, found_at)
           values (:id, :brand, :platform, :list, :term, :author, :author_url, :author_followers, :url, :text, :posted_at, :found_at)""",
        {**m, "found_at": now()},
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
        "select 1 from jobs where brand = ? and job = ? and last_run_at >= date('now', 'localtime')", (brand, job)
    ).fetchone()
    return row is not None
