"""The only path to Treg. Every call: cap check -> HTTP -> ledger row (success or failure).

HTTP shape (confirmed live, step 1): POST https://treg.to/call/<endpoint_id> with a JSON body, or GET with query
params for GET endpoints. Header x-treg-token. The charge comes back in the x-treg-cost-micro response header.
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from . import db as dbm

BASE = "https://treg.to/call/"
PER_CALL_CAP_USD = 0.01

# Estimated USD per call, read from the Treg catalog on 17 Dec 2026. The ledger stores the real charge.
PRICES = {
    "getxapi.x.search.posts": 0.00033,
    "getxapi.x.post.comments": 0.00033,
    "getxapi.x.post.reposters": 0.00033,
    "scrapecreators.x.v1-linkedin-search-posts": 0.00188,
    "crawl4ai.reddit.search.posts": 0.0009,
    "tikhub.x.linkedin-web-v2-get-user-posts": 0.001,
    "harvestapi.linkedin.post.reactions": 0.004,
    "crawl4ai.linkedin.post.comments": 0.00135,
    # Treg Smart Router ids (one route each for these jobs): the fallback when a pinned provider errors.
    # Price is the first provider's; X-Treg-Route-Max-Cost keeps the whole waterfall under the per-call cap.
    "treg.x.search.posts": 0.00065,
    "treg.reddit.search.posts": 0.0009,
    "treg.linkedin.search.posts": 0.00188,
    # Post bodies for tagging: Reddit search returns titles only; an X reply is judged with its parent.
    "treg.reddit.post.detail:free": 0.001,   # 200 free a day on the router, then about $0.001
    "getxapi.x.post.detail": 0.00033,
}
assert all(p <= PER_CALL_CAP_USD for p in PRICES.values()), "an endpoint is priced above the per-call cap"
GET_ENDPOINTS = {
    "getxapi.x.search.posts", "getxapi.x.post.comments", "getxapi.x.post.reposters",
    "scrapecreators.x.v1-linkedin-search-posts", "tikhub.x.linkedin-web-v2-get-user-posts", "harvestapi.linkedin.post.reactions",
    "getxapi.x.post.detail",
}


class CapHit(Exception):
    pass


class TregError(Exception):
    """args: (message, cost_usd, http_status or None, True when Treg itself refused rather than the provider)."""


FREE_USED_UP = set()  # direct endpoints whose :free quota answered 4xx in this process (one tick); the paid id is used after that


def _http(endpoint: str, params: dict, extra_headers: dict | None = None, retry: bool = True) -> tuple[bytes, float]:
    headers = {"x-treg-token": os.environ["TREG_API_KEY"], "content-type": "application/json", **(extra_headers or {})}
    if endpoint.startswith("treg."):  # a routed id: never past the per-call cap, whatever the waterfall tries
        headers.setdefault("x-treg-route-max-cost", str(PER_CALL_CAP_USD))
    if endpoint.split(":")[0] in GET_ENDPOINTS:
        req = urllib.request.Request(BASE + endpoint + "?" + urllib.parse.urlencode(params), headers=headers)
    else:
        req = urllib.request.Request(BASE + endpoint, data=json.dumps(params).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as res:
            return res.read(), int(res.headers.get("x-treg-cost-micro", 0)) / 1e6
    except urllib.error.HTTPError as e:
        cost = int(e.headers.get("x-treg-cost-micro", 0)) / 1e6
        if e.code == 404:  # "no posts found" from a search provider: an empty answer, not a failure
            return b"{}", cost
        by_treg = bool(e.headers.get("x-treg-error"))  # Treg's own refusal (sponsored_refused on a :free id): no point waiting
        if e.code == 429 and retry and not by_treg:  # getxapi rate-limits back-to-back searches; it says how long to wait
            time.sleep(min(_retry_after(e.read()), 15))
            return _http(endpoint, params, extra_headers, retry=False)
        raise TregError(f"{endpoint}: HTTP {e.code} {e.headers.get('x-treg-error-code') or ''} {e.read()[:300]!r}", cost, e.code, by_treg) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:  # network: the poll loop logs it and moves to the next term
        raise TregError(f"{endpoint}: {type(e).__name__} {e}", 0) from None


def _retry_after(body: bytes) -> float:
    try:
        return float(json.loads(body).get("retry_after", 10))
    except (ValueError, AttributeError):
        return 10.0


def call(db, brand: str, cap_usd: float, endpoint: str, params: dict, http=_http, headers: dict | None = None) -> dict:
    """Returns the parsed JSON body. Raises CapHit before spending past the brand's daily cap."""
    estimate = PRICES[endpoint]
    spent = dbm.spent_today(db, brand)
    params_json = json.dumps(params, sort_keys=True)
    if spent + estimate > cap_usd:
        dbm.record_call(db, brand, endpoint, params_json, 0, "cap_hit", 0)
        raise CapHit(f"{brand}: spent ${spent:.4f} today, cap ${cap_usd:.2f}; polling stopped until midnight")
    # A direct endpoint is asked on its :free id first: a few calls a day cost nothing. A 4xx other than 429 means the
    # day's free calls are gone (or the request is over the free call cap), so the paid id follows at once.
    free_first = not endpoint.startswith("treg.") and ":" not in endpoint and endpoint not in FREE_USED_UP
    for ep in ([endpoint + ":free", endpoint] if free_first else [endpoint]):
        t0 = time.monotonic()
        try:
            raw, cost = http(ep, params, headers) if headers else http(ep, params)
        except TregError as e:
            status = e.args[2] if len(e.args) > 2 else None
            by_treg = len(e.args) > 3 and e.args[3]
            if free_first and ep != endpoint and status is not None and (status != 429 or by_treg):
                FREE_USED_UP.add(endpoint)
                continue
            dbm.record_call(db, brand, ep, params_json, e.args[1] if len(e.args) > 1 else estimate, "error", int((time.monotonic() - t0) * 1000))
            raise
        dbm.record_call(db, brand, ep, params_json, cost, "ok", int((time.monotonic() - t0) * 1000))
        return json.loads(raw)
