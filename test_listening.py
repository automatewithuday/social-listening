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


ROUTED_X = {"output": {"posts": [{"id": "9", "url": "https://x.com/z/status/9", "text": "inboxkit vs zapmail?", "author": {"name": "zed", "url": "https://x.com/zed"}, "created_at": "2026-12-15T10:00:00Z"}]},
            "raw": {}, "_treg": {"served_by": "anyapi.x.search.posts"}}


class FakeHttp:
    def __init__(self, fail=()):
        self.calls = []
        self.fail = set(fail)

    def __call__(self, endpoint, params, headers=None):
        self.calls.append((endpoint, params, headers))
        if endpoint in self.fail:
            raise treg.TregError(f"{endpoint}: HTTP 500 boom", 0)
        body = {"getxapi.x.search.posts": X_BODY, "scrapecreators.x.v1-linkedin-search-posts": LI_BODY, "crawl4ai.reddit.search.posts": RD_BODY,
                "treg.x.search.posts": ROUTED_X}.get(endpoint, {})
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
        self.assertAlmostEqual(dbm.spent_today(self.db, "t"), sum(treg.PRICES[c[0]] for c in self.http.calls))

    def test_cap_stops_polling_and_writes_a_ledger_row(self):
        cfg = {**CFG, "daily_cap_usd": 0.0005}
        with self.assertRaises(treg.CapHit):
            tick.poll(self.db, cfg, http=self.http)  # the first X call fits ($0.00033), the second would pass the cap
        self.assertEqual(self.db.execute("select count(*) from calls where status = 'cap_hit'").fetchone()[0], 1)
        self.assertEqual(len(self.http.calls), 1)

    def test_router_fallback_when_the_pinned_provider_errors(self):
        http = FakeHttp(fail={"getxapi.x.search.posts"})
        from listening import sources
        posts = sources.search(self.db, CFG, "x", "brand", "acme", http=http, log=lambda s: None)
        self.assertEqual([p["id"] for p in posts], ["x:9"])
        self.assertEqual([c[0] for c in http.calls], ["getxapi.x.search.posts", "treg.x.search.posts"])
        self.assertEqual(http.calls[1][2], {"x-treg-route-exclude": "getxapi"})
        self.assertEqual([r[0] for r in self.db.execute("select status from calls order by id")], ["error", "ok"])

    def test_routed_answer_from_a_known_provider_uses_its_raw_rows(self):
        from listening import sources
        body = {"output": {"posts": [{}]}, "raw": X_BODY, "_treg": {"served_by": "getxapi.x.search.posts"}}
        self.assertEqual(len(sources.normalise_routed("x", body, "t", "brand", "acme")), 2)

    def test_routed_answer_from_an_unknown_provider_reads_author_name(self):
        from listening import sources
        body = {"output": {"posts": [{"url": "https://www.linkedin.com/feed/update/urn:li:activity:7539717376267964417/",
                                      "text": "t", "author_name": "Ada", "author_url": "https://www.linkedin.com/in/ada"}]},
                "_treg": {"served_by": "someoneelse.linkedin.search"}}
        (m,) = sources.normalise_routed("linkedin", body, "t", "competitor", "zapmail")
        self.assertEqual((m["id"], m["author"], m["author_url"]), ("linkedin:7539717376267964417", "Ada", "https://www.linkedin.com/in/ada"))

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


class Cascade(unittest.TestCase):
    def test_jev_then_sonnet(self):
        from listening.tagger import Judged, ask_cascade
        rows = [{"id": "a", "text": "my domains got burned", "author": "u1", "platform": "x", "list": "pain", "term": "x"},
                {"id": "b", "text": "we built warmup", "author": "acmeteam", "platform": "x", "list": "brand", "term": "acme"}]
        judged = [Judged(id="a", role="buyer", role_p=0.9, tag="lead", tag_p=0.8, in_market=0.7),
                  Judged(id="b", role="provider_staff", role_p=0.95, tag="trend", tag_p=0.6, in_market=0.1)]
        asked = []
        from listening.tagger import Draft
        def draft(system, need, tags):
            asked.extend(r["id"] for r in need)
            return {"a": Draft(id="a", tag="lead", draft_reply="Burned how? Which provider were they on?")}
        out = {t.id: t for t in ask_cascade("sys", rows, cfg=CFG, judge=lambda cfg, rows: judged, draft=draft)}
        self.assertEqual(asked, ["a"])                       # Sonnet only drafts for the alert-worthy post
        self.assertTrue(out["a"].is_lead and out["a"].draft_reply.startswith("Burned"))
        self.assertEqual((out["b"].tag, out["b"].draft_reply, out["b"].is_lead), ("trend", "", False))


class TursoRetry(unittest.TestCase):
    def test_reconnects_on_expired_stream(self):
        from listening.db import _Retrying
        made = []
        class Conn:
            def __init__(self, n): self.n = n
            def execute(self, sql, p=()):
                if self.n == 0: raise RuntimeError("HTTP status 404: stream not found: abc")
                return ("ok", sql)
        def factory():
            made.append(1); return Conn(len(made) - 1)
        import listening.db as d; d.time = __import__("time")
        orig = __import__("time").sleep; __import__("time").sleep = lambda s: None
        try:
            self.assertEqual(_Retrying(factory).execute("select 1"), ("ok", "select 1"))
        finally:
            __import__("time").sleep = orig
        self.assertEqual(len(made), 2)  # first session died, second answered


class StrictSchema(unittest.TestCase):
    def test_every_object_closed(self):
        from listening.tagger import DraftBatch, TaggedBatch, _strict
        for m in (DraftBatch, TaggedBatch):
            s = _strict(m.model_json_schema())
            objs = [s] + [d for d in s.get("$defs", {}).values() if d.get("type") == "object"]
            self.assertTrue(all(o.get("additionalProperties") is False for o in objs), m.__name__)
