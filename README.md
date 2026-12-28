# Social listening

Full walkthrough: [martechs.io/playbooks/social-listening](https://martechs.io/playbooks/social-listening?utm_source=github&utm_medium=referral&utm_campaign=readme&utm_content=social-listening)

Watches X, LinkedIn and Reddit for a brand, its competitors, the buyer's pain words and a watchlist of people. Every new post is
tagged by Claude Sonnet; anything that needs a reply lands in Slack with a draft. Authors and engagers are kept as leads in SQLite.
Runs on this Mac every 10 minutes through launchd. Nothing is ever posted, replied or sent on anyone's behalf.

## Setup

```
cp .env.example .env            # fill in TREG_API_KEY and SLACK_WEBHOOK_URL; Sonnet runs through the claude CLI on the Claude subscription
uv sync
uv run python -m unittest test_listening.py                      # offline checks
uv run --env-file .env python -m listening doctor                # keys, config, spend
uv run --env-file .env python -m listening search x example      # one call, prints posts and cost
uv run --env-file .env python -m listening tick                  # one full run
sed -e "s#/path/to/social-listening#$PWD#g" -e "s#/path/to/uv#$(which uv)#g" launchd/io.martechs.listening.plist > ~/Library/LaunchAgents/io.martechs.listening.plist && launchctl load ~/Library/LaunchAgents/io.martechs.listening.plist
```

Log: `data/listening.log`. Database: `data/listening.db` (tables `mentions`, `engagers`, `calls`, `jobs`).
Stop it: `launchctl unload ~/Library/LaunchAgents/io.martechs.listening.plist`.

## Brand config: `brands/<name>.toml`

Copy `brands/example.toml` to `brands/<name>.toml` and fill in brand terms, competitors, pain words, watchlist handles, the X handle and the daily treg cap. Real brand files are gitignored; every file in `brands/` is loaded and `--brand <name>` picks one.

## What a tick does

1. Poll. X brand terms every tick. Competitors, pain words, LinkedIn, Reddit and the watchlist once an hour. Reddit pain and
   competitor searches are kept only inside `reddit_subreddits`; nothing older than 14 days is stored.
2. Dedupe. `mentions.id` is `platform:post_id`; a post seen before is skipped. A new Reddit post gets its body fetched (search
   returns titles only) and a new X reply gets its parent, so the tagger reads the whole thing.
3. Tag. With `TYPESAFE_API_KEY` set, Jev (TypeSafe System One, typed judgments, about $0.00002 a post) decides author role, tag
   and lead flag for every post, and Sonnet confirms the tag and drafts a reply for the alert candidates (complaint, question,
   problem, lead, competitor) and for every post by an outsider that names the brand. Without it, Sonnet reads 20 posts a call
   and does both. Sonnet runs on the claude CLI (subscription) unless `ANTHROPIC_API_KEY` is set. Agencies count as buyers;
   a buyer naming the brand in its stack is praise, never noise.
4. Alert. One Slack message per complaint, question, problem, lead or competitor post, with the link and the draft; one plain
   MENTION message for any other outsider post that names the brand. The same author posting the same text twice alerts once.
5. Harvest. Repliers and reposters (X), reactions and comments (LinkedIn) of alerted posts go to `engagers`. Reddit has no cheap endpoint.

At 7 in the morning, one five-line note on what the market said yesterday.

## Running in the cloud (Trigger.dev)

launchd only fires while the Mac is awake. `trigger.config.ts` and `src/trigger/tick.ts` run the same tick every 10 minutes on
Trigger.dev through its Python extension (`run.py` is the entry; `requirements.txt` is exported from `uv.lock`). The cloud machine
has no subscription login and no persistent disk, so it needs `ANTHROPIC_API_KEY` and Turso (hosted SQLite, same schema and
queries) instead of `data/listening.db`. Keys for the cloud go in the Trigger.dev dashboard, not in `.env`; `.env` is only read by
local `uv run --env-file .env` commands.

```
brew install tursodatabase/tap/turso && turso auth login
turso db create listening --tursodb && turso db show listening     # URL
turso db tokens create listening                                    # token
npm install && npx trigger.dev@latest login
# set the project ref in trigger.config.ts; in the dashboard set: TREG_API_KEY SLACK_WEBHOOK_URL ANTHROPIC_API_KEY TYPESAFE_API_KEY
#   TURSO_DATABASE_URL TURSO_AUTH_TOKEN TZ=Asia/Kolkata
npx trigger.dev@latest dev        # schedules fire locally while this runs
npx trigger.dev@latest deploy
```

To copy the mentions already on this Mac into Turso once: `uv run --env-file .env python -m listening migrate` with the two Turso
variables in `.env` for that one run.

## Treg routing

Each search is pinned to the cheapest provider with the best uptime (`listening/treg.py` PRICES). If that provider errors, the
same search runs once through the Treg Smart Router (`treg.<platform>.search.posts`) with the failed provider excluded and
`X-Treg-Route-Max-Cost` at the per-call cap. Router Pro and Flash only differ on people lookups (email, phone, profile); none
of this tool's jobs has two routes. If engagers are ever enriched to emails, that happens in the outbound pipeline on the
routed `treg.people.email.find` (Pro), not here.

## Spend

Every direct endpoint is asked on its `:free` id first: Treg grants a few calls a day per endpoint at no cost, and a 4xx on
the free id (other than 429) switches that endpoint to its paid id for the rest of the tick. Every Treg call writes a `calls`
row with its real charge (the `x-treg-cost-micro` header); free calls appear with the `:free` suffix and $0. Before each call the day's total is
checked against `daily_cap_usd`; at the cap, polling stops until midnight and one Slack line says so. No endpoint over $0.01 a call.

## From the founder

- A Slack incoming webhook for the channel that gets the alerts.
- Brand spellings and the handle on X.
- Competitor names, five at most to start.
- Ten to twenty people worth watching, as X handles or LinkedIn profile slugs.

## Rules

- Every reply is a draft; the draft uses only what is in the post.
- No spend past the daily cap.
- No lead goes into a sequence from here; `engagers` is a table the outbound pipeline reads with its own checks.
## Licence

MIT. See LICENSE.
