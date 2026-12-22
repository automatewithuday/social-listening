"""uv run python -m unittest test_listening.py  (offline: fake Treg, in-memory SQLite)"""
import json
import unittest
from datetime import datetime, timedelta

from listening import db as dbm
from listening import tick, treg
from listening.tagger import Tagged, alert_pending, tag_untagged

CFG = {"name": "t", "x_handle": "T", "daily_cap_usd": 1.0, "brand_terms": ["acme"], "competitors": ["zed"],
       "pain_words": ["spam"], "watchlist": {"x": ["bob"], "linkedin": []}}

X_BODY = {"tweets": [
    {"id": "1", "url": "https://x.com/u/status/1", "text": "@coldemailchris Avoid acme anycost", "createdAt": "Thu Dec 11 10:00:00 +0000 2026",
     "author": {"userName": "umair", "url": "https://x.com/umair", "followers": 684}},
    {"id": "2", "url": "https://x.com/u/status/2", "text": "acme is great", "createdAt": "Thu Dec 11 11:00:00 +0000 2026",
     "author": {"userName": "ann", "url": "https://x.com/ann", "followers": 10}},
]}
LI_BODY = {"posts": [{"url": "https://www.linkedin.com/posts/x_activity-777-ab", "datePublished": "2026-12-10T09:00:00.000Z",
                      "description": "spam is killing us", "author": {"name": "Li Person", "url": "https://www.linkedin.com/in/li", "followers": 5}, "likeCount": 1}]}
RD_BODY = {"rows": [{"id": "r1", "author": "red", "created": "2026-12-09T08:00:00Z", "title": "How does acme work?", "text": "", "url": "https://reddit.com/r/a/r1"}]}


class FakeHttp:
    def __init__(self):
        self.calls = []

    def __call__(self, endpoint, params):
        self.calls.append((endpoint, params))
        body = {"getxapi.x.search.posts": X_BODY, "scrapecreators.x.v1-linkedin-search-posts": LI_BODY, "crawl4ai.reddit.search.posts": RD_BODY}.get(endpoint, {})
        return json.dumps(body).encode(), treg.PRICES[endpoint]


def fake_ask(system, rows):
    return [Tagged(id=r["id"], tag="complaint" if "Avoid" in r["text"] else "noise", reason="x", draft_reply="Sorry to hear that. What went wrong?", is_lead=False) for r in rows]


class T(unittest.TestCase):
    def setUp(self):
        self.db = dbm.connect(":memory:")
        self.http = FakeHttp()

    def test_second_tick_inserts_nothing_and_hourly_jobs_wait(self):
        n1 = tick.poll(self.db, CFG, http=self.http)
        calls1 = len(self.http.calls)
        n2 = tick.poll(self.db, CFG, http=self.http)
        self.assertEqual(n1, 4)   # 2 X + 1 LinkedIn + 1 Reddit (hourly lists repeat the same fixtures, deduped)
        self.assertEqual(n2, 0)
        self.assertEqual(len(self.http.calls) - calls1, 1)  # only the X brand search runs on the second tick
        self.assertEqual(self.db.execute("select count(*) from calls where status = 'ok'").fetchone()[0], len(self.http.calls))
        self.assertAlmostEqual(dbm.spent_today(self.db, "t"), sum(treg.PRICES[e] for e, _ in self.http.calls))

    def test_cap_stops_polling_and_writes_a_ledger_row(self):
        cfg = {**CFG, "daily_cap_usd": 0.0005}
        with self.assertRaises(treg.CapHit):
            tick.poll(self.db, cfg, http=self.http)  # the first X call fits ($0.00033), the second would pass the cap
        self.assertEqual(self.db.execute("select count(*) from calls where status = 'cap_hit'").fetchone()[0], 1)
        self.assertEqual(len(self.http.calls), 1)

    def test_due_logic(self):
        self.assertTrue(dbm.due(self.db, "t", "j", 55))
        dbm.mark_run(self.db, "t", "j")
        self.assertFalse(dbm.due(self.db, "t", "j", 55))
        old = (datetime.now() - timedelta(minutes=56)).isoformat(timespec="seconds")
        self.db.execute("update jobs set last_run_at = ?", (old,)); self.db.commit()
        self.assertTrue(dbm.due(self.db, "t", "j", 55))

    def test_tag_then_alert_once(self):
        tick.poll(self.db, CFG, http=self.http)
        self.assertEqual(tag_untagged(self.db, CFG, fake_ask, log=lambda s: None), 4)
        sent = []
        self.assertEqual(alert_pending(self.db, CFG, sent.append, log=lambda s: None), 1)
        self.assertEqual(alert_pending(self.db, CFG, sent.append, log=lambda s: None), 0)
        self.assertIn("*COMPLAINT* · @umair · 684 followers · X · 2026-12-11", sent[0])
        self.assertIn("<https://x.com/u/status/1|Open the post>", sent[0])
        self.db.execute("update mentions set alerted_at = null, posted_at = '2024-01-01T00:00:00' where id = 'x:1'"); self.db.commit()
        self.assertEqual(alert_pending(self.db, CFG, sent.append, log=lambda s: None), 0)  # stale: never alerted
        row = self.db.execute("select tag, draft_reply from mentions where id = 'x:2'").fetchone()
        self.assertEqual((row["tag"], row["draft_reply"]), ("noise", ""))  # no draft for noise

    def test_run_sends_cap_alert_once_a_day(self):
        cfg = {**CFG, "daily_cap_usd": 0.0001}
        sent = []
        r1 = tick.run(self.db, cfg, http=self.http, send=sent.append, ask=fake_ask, log=lambda s: None, hour=12)
        r2 = tick.run(self.db, cfg, http=self.http, send=sent.append, ask=fake_ask, log=lambda s: None, hour=12)
        self.assertTrue(r1["cap_hit"] and r2["cap_hit"])
        self.assertEqual(len(sent), 1)


if __name__ == "__main__":
    unittest.main()
