"""uv run python -m unittest test_listening.py  (offline: fake Treg, in-memory SQLite)"""
import json
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone

from listening import db as dbm
from listening import tick, treg
from listening.tagger import Tagged, alert_pending, tag_untagged

CFG = {"name": "t", "x_handle": "T", "daily_cap_usd": 1.0, "brand_terms": ["acme"], "competitors": ["zed"],
       "pain_words": ["spam"], "watchlist": {"x": ["bob"], "linkedin": []}}

YDAY = datetime.now(timezone.utc) - timedelta(days=1)
X_AT = YDAY.strftime("%a %b %d %H:%M:%S +0000 %Y")
ISO_AT = YDAY.strftime("%Y-%m-%dT%H:%M:%SZ")

X_BODY = {"tweets": [
    {"id": "1", "url": "https://x.com/u/status/1", "text": "@coldemailchris Avoid acme anycost", "createdAt": X_AT,
     "author": {"userName": "umair", "url": "https://x.com/umair", "followers": 684}},
    {"id": "2", "url": "https://x.com/u/status/2", "text": "acme is great", "createdAt": X_AT,
     "author": {"userName": "ann", "url": "https://x.com/ann", "followers": 10}},
]}
LI_BODY = {"posts": [{"url": "https://www.linkedin.com/posts/x_activity-777-ab", "datePublished": ISO_AT,
                      "description": "spam is killing us", "author": {"name": "Li Person", "url": "https://www.linkedin.com/in/li", "followers": 5}, "likeCount": 1}]}
RD_BODY = {"rows": [{"id": "r1", "author": "red", "created": ISO_AT, "title": "How does acme work?", "text": "", "url": "https://reddit.com/r/a/r1"}]}


ROUTED_X = {"output": {"posts": [{"id": "9", "url": "https://x.com/z/status/9", "text": "inboxkit vs zapmail?", "author": {"name": "zed", "url": "https://x.com/zed"}, "created_at": ISO_AT}]},
            "raw": {}, "_treg": {"served_by": "anyapi.x.search.posts"}}


class FakeHttp:
    """By default every :free id answers 402 (the day's free calls are gone), so the paid path is what most tests see."""
    def __init__(self, fail=(), bodies=None, free=False):
        self.calls = []
        self.free_attempts = []
        self.fail = set(fail)
        self.bodies = bodies or {}
        self.free = free

    def __call__(self, endpoint, params, headers=None):
        if endpoint.endswith(":free") and endpoint[: -len(":free")] in treg.PRICES:  # a direct id asked free-first
            self.free_attempts.append(endpoint)
            if not self.free:
                raise treg.TregError(f"{endpoint}: HTTP 402 free calls used up", 0, 402)
            raw, _ = self(endpoint[: -len(":free")], params, headers)
            self.calls[-1] = (endpoint, params, headers)
            return raw, 0.0
        self.calls.append((endpoint, params, headers))
        if endpoint in self.fail:
            raise treg.TregError(f"{endpoint}: HTTP 500 boom", 0, 500)
        body = {"getxapi.x.search.posts": X_BODY, "scrapecreators.x.v1-linkedin-search-posts": LI_BODY, "crawl4ai.reddit.search.posts": RD_BODY,
                "treg.x.search.posts": ROUTED_X, **self.bodies}.get(endpoint, {})
        return json.dumps(body).encode(), treg.PRICES[endpoint]


def fake_ask(system, rows):
    return [Tagged(id=r["id"], role="buyer", tag="complaint" if "Avoid" in r["text"] else "noise", reason="x", draft_reply="Sorry to hear that. What went wrong?", is_lead=False) for r in rows]


class T(unittest.TestCase):
    def setUp(self):
        self.db = dbm.connect(":memory:")
        self.http = FakeHttp()
        treg.FREE_USED_UP.clear()

    def test_free_id_first_then_paid_for_the_rest_of_the_tick(self):
        treg.call(self.db, "t", 1.0, "getxapi.x.search.posts", {"q": "a"}, http=self.http)
        treg.call(self.db, "t", 1.0, "getxapi.x.search.posts", {"q": "b"}, http=self.http)
        self.assertEqual(self.http.free_attempts, ["getxapi.x.search.posts:free"])  # one 402, then no more free attempts
        self.assertEqual([c[0] for c in self.http.calls], ["getxapi.x.search.posts"] * 2)
        self.assertEqual([r[0] for r in self.db.execute("select endpoint from calls")], ["getxapi.x.search.posts"] * 2)

    def test_free_call_costs_nothing_and_is_in_the_ledger_as_free(self):
        http = FakeHttp(free=True)
        treg.call(self.db, "t", 1.0, "getxapi.x.search.posts", {"q": "a"}, http=http)
        treg.call(self.db, "t", 1.0, "treg.x.search.posts", {"q": "a"}, http=http)  # a routed id is never asked :free
        self.assertEqual([tuple(r) for r in self.db.execute("select endpoint, cost_usd, status from calls order by id")],
                         [("getxapi.x.search.posts:free", 0.0, "ok"), ("treg.x.search.posts", treg.PRICES["treg.x.search.posts"], "ok")])
        self.assertEqual(dbm.spent_today(self.db, "t"), treg.PRICES["treg.x.search.posts"])

    def test_tregs_own_429_on_the_free_id_switches_to_paid_without_waiting(self):
        import io
        from unittest import mock
        from urllib.error import HTTPError
        slept = []
        def urlopen(req, timeout):
            if req.full_url.find(":free") > 0:
                raise HTTPError(req.full_url, 429, "", {"x-treg-error": "1", "x-treg-error-code": "sponsored_refused", "x-treg-cost-micro": "0"}, io.BytesIO(b"{}"))
            res = mock.MagicMock(); res.read.return_value = b'{"tweets": []}'; res.headers = {"x-treg-cost-micro": "330"}; res.__enter__.return_value = res
            return res
        with mock.patch("urllib.request.urlopen", urlopen), mock.patch("time.sleep", slept.append), mock.patch.dict("os.environ", {"TREG_API_KEY": "k"}):
            body = treg.call(self.db, "t", 1.0, "getxapi.x.search.posts", {"q": "a"})
        self.assertEqual((body, slept), ({"tweets": []}, []))
        self.assertEqual([tuple(r) for r in self.db.execute("select endpoint, status from calls")], [("getxapi.x.search.posts", "ok")])

    def test_a_429_on_the_free_id_is_an_error_not_a_switch_to_paid(self):
        def http(endpoint, params, headers=None):
            raise treg.TregError(f"{endpoint}: HTTP 429", 0, 429)
        with self.assertRaises(treg.TregError):
            treg.call(self.db, "t", 1.0, "getxapi.x.search.posts", {"q": "a"}, http=http)
        self.assertNotIn("getxapi.x.search.posts", treg.FREE_USED_UP)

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
        body = {"output": {"posts": [{"id": "1", "url": "https://x.com/a/status/1", "text": "t", "author": {"name": "Inboxkit | Cold Email Infrastructure"}},
                                     {"id": "2", "url": "https://x.com/b/status/2", "text": "t", "author": {"name": "Bo", "username": "bo_x"}}]},
                "_treg": {"served_by": "someoneelse.x.search"}}
        named, handled = sources.normalise_routed("x", body, "t", "brand", "acme")
        self.assertEqual((named["author"], named["author_url"]), ("Inboxkit | Cold Email Infrastructure", None))  # no URL from a display name
        self.assertEqual((handled["author"], handled["author_url"]), ("Bo", "https://x.com/bo_x"))

    def test_reddit_allowlist_and_age_floor(self):
        from listening import sources
        cfg = {**CFG, "reddit_subreddits": ["Coldemailing"]}
        old = {"platform": "x", "posted_at": "2017-01-01T00:00:00", "text": "t"}
        inside = {"platform": "reddit", "posted_at": dbm.now(), "subreddit": "coldemailing", "text": "t"}
        outside = {"platform": "reddit", "posted_at": dbm.now(), "subreddit": "jobhuntify", "text": "t"}
        self.assertEqual([sources.keep(cfg, "pain", p) for p in (old, inside, outside)], [False, True, False])
        self.assertTrue(sources.keep(cfg, "brand", outside))    # a brand search is kept anywhere

    def test_enrich_reddit_body_and_x_parent(self):
        from listening import sources
        http = FakeHttp(bodies={"treg.reddit.post.detail:free": {"output": {"post": {"content": {"markdown": "full body here"}}}},
                         "getxapi.x.post.detail": {"data": {"text": "my domains got burned, help", "author": {"userName": "buyer1"}}}})
        rd = {"id": "reddit:abc", "platform": "reddit", "text": "How does acme work?"}
        self.assertEqual(sources.enrich(self.db, CFG, rd, http=http), "How does acme work?\nfull body here")
        x = {"id": "x:5", "platform": "x", "text": "@buyer1 try acme", "reply_to": "4"}
        self.assertTrue(sources.enrich(self.db, CFG, x, http=http).startswith("replying to @buyer1: my domains got burned"))
        self.assertIsNone(sources.enrich(self.db, CFG, {"id": "x:6", "platform": "x", "text": "plain", "reply_to": None}, http=http))
        self.assertEqual(http.calls[0][0], "treg.reddit.post.detail:free")

    def test_routed_x_reply_recovers_its_parent_from_its_own_detail(self):
        from listening import sources
        self.http.bodies["getxapi.x.post.detail"] = {"data": {"text": "parent text", "author": {"userName": "rahul"}}}
        calls = []
        def http(endpoint, params, headers=None):
            calls.append((endpoint, params.get("id")))
            if endpoint.endswith("post.detail") and params["id"] == "9":   # the reply's own detail names its parent
                return json.dumps({"data": {"text": "@rahul great", "inReplyToId": "77"}}).encode(), treg.PRICES["getxapi.x.post.detail"]
            return self.http(endpoint, params, headers)
        p = {"id": "x:9", "platform": "x", "text": "@rahul great", "reply_to": None}
        self.assertEqual(sources.enrich(self.db, CFG, p, http=http), "replying to @rahul: parent text\n\n@rahul great")
        self.assertEqual([c for c in calls if c[0] == "getxapi.x.post.detail"], [("getxapi.x.post.detail", "9"), ("getxapi.x.post.detail", "77")])
        self.assertIsNone(sources.enrich(self.db, CFG, {"id": "x:8", "platform": "x", "text": "no at sign", "reply_to": None}, http=http))  # not a reply: no call
        routed = sources.normalise_routed("x", {"output": {"posts": [{"id": "5", "url": "https://x.com/a/status/5", "text": "@b hi", "in_reply_to_id": "4"}]}}, "t", "brand", "acme")
        self.assertEqual(routed[0]["reply_to"], "4")

    def test_known_staff_never_alert_and_never_count_as_a_mention(self):
        from listening.tagger import is_outsider_mention
        cfg = {**CFG, "staff": ["Rahul Lakhaney", "abbassomji"], "brand_patterns": ["acme"]}
        rows = [{"id": "x:1", "brand": "t", "platform": "x", "list": "brand", "term": "acme", "author": "RahulLakhaney", "author_url": "https://x.com/RahulLakhaney", "url": "u1", "text": "we doubled acme to $18m, which provider should I pick?", "posted_at": None},
                {"id": "li:2", "brand": "t", "platform": "linkedin", "list": "brand", "term": "acme", "author": "Abbas Somji", "author_url": "https://linkedin.com/in/abbassomji", "url": "u2", "text": "acme soft launch made $2,241", "posted_at": None},
                {"id": "x:3", "brand": "t", "platform": "x", "list": "brand", "term": "acme", "author": "fan", "author_url": None, "url": "u3", "text": "acme is great", "posted_at": None}]
        for r in rows:
            dbm.insert_mention(self.db, r)
        model = lambda system, rs: [Tagged(id=r["id"], role="buyer", tag="lead" if r["id"] == "x:1" else "praise", reason="", draft_reply="Which one?", is_lead=True) for r in rs]
        tag_untagged(self.db, cfg, model, log=lambda s: None)
        got = {r["id"]: (r["tag"], r["role"], r["is_lead"]) for r in self.db.execute("select id, tag, role, is_lead from mentions")}
        self.assertEqual(got["x:1"], ("trend", "provider_staff", 0))      # the model said lead; the config says founder
        self.assertEqual(got["li:2"], ("trend", "provider_staff", 0))     # a founder's own praise is marketing: trend
        sent = []
        alert_pending(self.db, cfg, sent.append, log=lambda s: None)
        self.assertEqual(len(sent), 1)
        self.assertIn("@fan", sent[0])                                      # only the outsider's praise is a mention
        self.assertFalse(is_outsider_mention(cfg, "acme rocks", "other", "Abbas Somji", None))
        self.assertTrue(is_outsider_mention(cfg, "acme rocks", "other", "someone", None))
        self.assertTrue(is_outsider_mention(cfg, "acme rocks", "other"))     # old callers without an author still work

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
        # one complaint with a draft, plus two outsider posts that name acme ("acme is great", "How does acme work?") as plain mentions
        self.assertEqual(alert_pending(self.db, CFG, sent.append, log=lambda s: None), 3)
        self.assertEqual(alert_pending(self.db, CFG, sent.append, log=lambda s: None), 0)
        self.assertIn(f"*COMPLAINT* · @umair · 684 followers · X · {YDAY.astimezone().strftime('%Y-%m-%d')}", sent[0])
        self.assertIn("<https://x.com/u/status/1|Open the post>", sent[0])
        self.assertEqual(sum(m.startswith("*MENTION · noise*") for m in sent[1:]), 2)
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
        self.assertEqual(asked, ["a"])                       # Sonnet drafts for the alert candidate; staff trend post stays out
        self.assertTrue(out["a"].is_lead and out["a"].draft_reply.startswith("Burned"))
        self.assertEqual((out["b"].tag, out["b"].role, out["b"].draft_reply, out["b"].is_lead), ("trend", "provider_staff", "", False))

    def test_outsider_brand_mention_reaches_sonnet_and_is_never_noise(self):
        from listening.tagger import Draft, Judged, ask_cascade
        rows = [{"id": "m", "text": "for inboxes I moved to acme, $2.50 each", "author": "agency_guy", "platform": "x", "list": "brand", "term": "acme"},
                {"id": "s", "text": "acme is great, use my link ?ref=me", "author": "aff", "platform": "x", "list": "brand", "term": "acme"},
                {"id": "n", "text": "inbox kit unboxing, a model kit", "author": "hobby", "platform": "x", "list": "brand", "term": "acme"}]
        judged = [Judged(id="m", role="seller", role_p=0.6, tag="noise", tag_p=0.7, in_market=0.3),
                  Judged(id="s", role="seller", role_p=0.9, tag="noise", tag_p=0.9, in_market=0.1),
                  Judged(id="n", role="other", role_p=0.8, tag="noise", tag_p=0.9, in_market=0.0)]
        asked = []
        def draft(system, need, notes):
            asked.extend(r["id"] for r in need)
            self.assertIn("proposed author role: seller", notes["m"])
            return {"m": Draft(id="m", tag="noise", draft_reply="")}   # even if Sonnet keeps noise, the mention floor applies
        out = {t.id: t for t in ask_cascade("sys", rows, cfg=CFG, judge=lambda cfg, rows: judged, draft=draft)}
        self.assertEqual(asked, ["m"])                       # the false hit never names acme, the affiliate is excluded
        self.assertEqual(out["m"].tag, "praise")
        self.assertEqual(out["s"].tag, "noise")              # affiliate link: not an outsider mention

    def test_alerts_skip_duplicates_and_post_brand_mentions(self):
        from listening import tagger
        self.db = dbm.connect(":memory:")
        for i, (tag, role, text, draft) in enumerate([("question", "buyer", "how does acme work? " + "x" * 200, "d"),
                                                     ("question", "buyer", "how does acme work? " + "x" * 200, "d"),   # same author, same text
                                                     ("praise", "buyer", "acme is in my stack", ""),
                                                     ("trend", "provider_staff", "acme launched v2", "")]):
            dbm.insert_mention(self.db, {"id": f"x:{i}", "brand": "t", "platform": "x", "list": "brand", "term": "acme", "author": "same",
                                         "author_url": None, "author_followers": None, "url": f"https://x.com/same/status/{i}", "text": text,
                                         "posted_at": dbm.now()})
            self.db.execute("update mentions set tag=?, role=?, draft_reply=? where id=?", (tag, role, draft, f"x:{i}"))
        sent = []
        n = tagger.alert_pending(self.db, {**CFG, "alert_max_age_days": 3}, sent.append, log=lambda *a: None)
        self.assertEqual(n, 2)
        self.assertTrue(sent[0].startswith("*QUESTION*") and sent[1].startswith("*MENTION · praise*"))
        self.assertEqual(self.db.execute("select count(*) from mentions where alerted_at is not null").fetchone()[0], 3)  # dup marked, staff untouched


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


class LineSeparators(unittest.TestCase):
    def test_insert_strips_characters_the_turso_client_splits_on(self):
        db = dbm.connect(":memory:")
        dbm.insert_mention(db, {"id": "li:1", "brand": "t", "platform": "linkedin", "list": "pain", "term": "spam", "author": "a\u2028b",
                                "url": "u", "text": "line one\u2028line two\u2029end\x85tail", "posted_at": "2026-12-23T19:22:17"})
        row = db.execute("select author, text from mentions where id = 'li:1'").fetchone()
        self.assertEqual(row["text"], "line one line two end tail")
        self.assertEqual(row["author"], "a b")
        self.assertEqual(dbm.clean(None), None)


class RateLimit(unittest.TestCase):
    def test_429_waits_retry_after_then_retries_once(self):
        import io
        from unittest import mock
        from urllib.error import HTTPError
        calls, slept = [], []
        def urlopen(req, timeout):
            calls.append(req.full_url)
            if len(calls) == 1:
                raise HTTPError(req.full_url, 429, "", {"x-treg-cost-micro": "0"}, io.BytesIO(b'{"error":"Please try again shortly.","retry_after":3}'))
            res = mock.MagicMock(); res.read.return_value = b'{"tweets": []}'; res.headers = {"x-treg-cost-micro": "330"}
            res.__enter__.return_value = res
            return res
        with mock.patch("urllib.request.urlopen", urlopen), mock.patch("time.sleep", slept.append), mock.patch.dict("os.environ", {"TREG_API_KEY": "k"}):
            raw, cost = treg._http("getxapi.x.search.posts", {"q": "acme"})
        self.assertEqual((raw, cost), (b'{"tweets": []}', 0.00033))
        self.assertEqual((len(calls), slept), (2, [3.0]))

    def test_second_429_is_an_error_for_the_router(self):
        import io
        from unittest import mock
        from urllib.error import HTTPError
        def urlopen(req, timeout):
            raise HTTPError(req.full_url, 429, "", {"x-treg-cost-micro": "0"}, io.BytesIO(b'{"retry_after":1}'))
        with mock.patch("urllib.request.urlopen", urlopen), mock.patch("time.sleep"), mock.patch.dict("os.environ", {"TREG_API_KEY": "k"}):
            with self.assertRaises(treg.TregError):
                treg._http("getxapi.x.search.posts", {"q": "acme"})


class MergedXQuery(unittest.TestCase):
    def test_one_or_query_per_list_and_each_post_keeps_the_term_it_matched(self):
        from listening import sources
        db, http = dbm.connect(":memory:"), FakeHttp()
        posts = sources.search(db, CFG, "x", "brand", ["anycost", "@Acme"], http=http, log=lambda s: None)
        self.assertEqual(len(http.calls), 1)
        self.assertTrue(http.calls[0][1]["q"].startswith("(anycost OR @Acme) -filter:retweets since:"), http.calls[0][1]["q"])
        self.assertEqual([(p["id"], p["term"]) for p in posts], [("x:1", "anycost"), ("x:2", "@Acme")])
        self.assertEqual(sources._x_query("landing in spam").split(" -filter")[0], '"landing in spam"')

    def test_poll_makes_one_x_call_per_list(self):
        db, http = dbm.connect(":memory:"), FakeHttp()
        tick.poll(db, {**CFG, "brand_terms": ["acme", "@acme"], "competitors": ["zed", "zee"], "pain_words": ["spam", "bounce"]}, http=http)
        x = [c[1]["q"].split(" -filter")[0] for c in http.calls if c[0] == "getxapi.x.search.posts"]
        self.assertEqual(x, ["(acme OR @acme)", "(zed OR zee)", "(spam OR bounce)", "from:bob"])  # the watchlist stays one call per handle


class SpacedBrandName(unittest.TestCase):
    CFG = {"name": "inboxkit", "brand_terms": ["inboxkit"], "brand_patterns": ["inboxkit", "inboxkitt"], "brand_patterns_in_context": ["inbox kit"],
           "brand_context": ["inboxes", "mailbox", "domain", "cold email", "warmup", "deliverability", "infrastructure", "outbound"],
           "competitors": ["zapmail", "mailforge"], "also_competitors": ["instantly", "maildoso"]}

    def test_the_fifteen_stored_posts(self):
        from listening.tagger import mentions_brand
        brand = ["set up mailboxes > zapmail > inbox kit > maildoso", "buy 1000 inboxes on inbox kit / zapmail",
                 "the /inbox kit command in Claude Code handles the Azure tenants. one domain per", "inbox kit is another option if you want more self service, instantly",
                 "the wider team at inbox kit as our infrastructure providers", "Inbox kit? Zapmail? Mail forge? Smartleads directly?", "I use InboxKit", "@Inboxkitt rocks"]
        other = ["An AI inbox kit worth saving: Triage: Decide / Reply / Do / Ignore", "The Autopilot Inbox Kit ($900 value) A simple AI setup that sorts, drafts",
                 "sport Kit and School inbox kit also provided", "Tried using my inbox kit again", "Revell 1/48 F-15C Eagle Inbox Kit Review",
                 "Di nuovo la VT INBOX KIT a soli 55 euro", "HCIGAR EVOLVE 75W VT INBOX KIT WITH MAZE V3 RDA"]
        self.assertEqual([t for t in brand if not mentions_brand(self.CFG, t)], [])
        self.assertEqual([t for t in other if mentions_brand(self.CFG, t)], [])


class MorningNote(unittest.TestCase):
    def test_header_tallies_tags_and_alerts(self):
        from unittest import mock
        from listening import tagger
        db = dbm.connect(":memory:")
        yday = dbm.today(1) + "T09:00:00"
        for i, (tag, alerted) in enumerate([("lead", yday), ("question", yday), ("trend", None), ("trend", None), ("praise", None), ("noise", None)]):
            db.execute("insert into mentions (id, brand, platform, list, term, url, text, found_at, tag, alerted_at) values (?, 't', 'x', 'brand', 'acme', 'u', ?, ?, ?, ?)",
                       (f"x:{i}", f"post {i}", yday, tag, alerted))
        with mock.patch.object(tagger, "claude", lambda system, user, schema=None: {"result": "line one\nline two"}):
            note = tagger.morning_note(db, {"name": "t"})
        self.assertEqual(note, "*t yesterday* · 5 posts · 2 alerted\nlead 1 · question 1 · praise 1 · trend 2\n\nline one\nline two")


# ---- listening init ---------------------------------------------------------------------------------------------------

PROFILE = {"what": "sells mailboxes for cold email", "staff": ["Jane"], "brand_terms": ["acme", "@acme"], "brand_patterns": ["acme"],
           "brand_patterns_in_context": ["ac me"], "brand_context": ["mailbox", "spam"], "competitors": ["zed", "yon"],
           "also_competitors": [], "pain_words": ["spam", "warmup"], "reddit_subreddits": ["Coldemailing"]}
SITE = '<html><a href="https://x.com/AcmeHQ">X</a><a href="https://www.reddit.com/r/EmailOutreach">r</a><p>Acme sells mailboxes</p></html>'


class InitT(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / ".env.example").write_text("TREG_API_KEY=\nSLACK_WEBHOOK_URL=\n")
        self.db = dbm.connect(":memory:")
        self.sent = []
        self.env = unittest.mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "x"}, clear=True)
        self.env.start()
        treg.FREE_USED_UP.clear()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def wizard(self, answers, secrets=("treg-k", "slack-k", ""), http=None):
        from listening import init
        answers, secrets = list(answers), list(secrets)
        return init.run(self.root, self.db, ask=lambda s, u, schema: {"structured_output": PROFILE}, http=http or FakeHttp(),
                        fetch=lambda url: SITE, input_fn=lambda prompt: answers.pop(0) if answers else "",
                        secret_fn=lambda prompt: secrets.pop(0), send=self.sent.append, log=lambda s: None)

    def test_init_writes_env_brand_file_and_sends_slack(self):
        import os
        import tomllib
        cfg = self.wizard(["acme", "acme.example", "", "", *[""] * 9, "1", "", "abc", "3"])  # name, site, handle, what, 9 lists, pick @umair, no li, bad cap -> default, age
        toml = tomllib.loads((self.root / "brands" / "acme.toml").read_text())
        self.assertEqual((toml["name"], toml["x_handle"], toml["what"]), ("acme", "AcmeHQ", PROFILE["what"]))   # handle from the site's X link
        self.assertEqual(toml["reddit_subreddits"], ["Coldemailing", "EmailOutreach"])                           # subreddit linked from the site added
        self.assertEqual(toml["watchlist"]["x"], ["umair"])                                                       # most-followed author of the pain search
        self.assertEqual((toml["daily_cap_usd"], toml["alert_max_age_days"]), (1.5, 3))
        env = (self.root / ".env").read_text()
        self.assertIn("TREG_API_KEY=treg-k", env)
        self.assertIn("SLACK_WEBHOOK_URL=slack-k", env)
        self.assertNotIn("TYPESAFE", env)
        self.assertEqual(os.environ["TREG_API_KEY"], "treg-k")
        self.assertEqual(len(self.sent), 1)
        self.assertGreaterEqual(len(self.db.execute("select * from calls").fetchall()), 4)      # every search went through the ledger
        self.assertEqual(cfg["competitors"], ["zed", "yon"])

    def test_init_review_replaces_a_list(self):
        import tomllib
        answers = ["acme", "", "myhandle", "sells domains", "", "", "", "", "", "rival a, rival b", "", "", "", "", "", "", ""]
        self.wizard(answers)
        toml = tomllib.loads((self.root / "brands" / "acme.toml").read_text())
        self.assertEqual((toml["x_handle"], toml["what"], toml["competitors"]), ("myhandle", "sells domains", ["rival a", "rival b"]))

    def test_init_refuses_to_overwrite_without_yes(self):
        (self.root / "brands").mkdir()
        (self.root / "brands" / "acme.toml").write_text("name = 'acme'\n")
        out = self.wizard(["acme", "", "", "", *[""] * 9, "", "", "", "", "no"])
        self.assertIsNone(out)
        self.assertEqual((self.root / "brands" / "acme.toml").read_text(), "name = 'acme'\n")
        self.assertEqual(self.sent, [])

    def test_init_stops_without_a_required_key(self):
        self.assertIsNone(self.wizard(["acme"], secrets=("", "", "")))
        self.assertFalse((self.root / "brands").exists())

    def test_env_loader_drops_inline_comments(self):
        import os
        from listening import init
        (self.root / ".env").write_text("A=1   # note\nB=\n# C=3\nD='q'\n")
        init.load_env(self.root / ".env")
        self.assertEqual((os.environ["A"], os.environ.get("B"), os.environ.get("C"), os.environ["D"]), ("1", None, None, "q"))

    def test_brand_default_from_env(self):
        import contextlib
        import io
        import os
        from listening.__main__ import main
        os.environ["LISTENING_BRAND"] = "example"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main(["--db", ":memory:", "doctor"])
        self.assertIn("brand: example", out.getvalue())
