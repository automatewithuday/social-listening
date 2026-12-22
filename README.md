# Social listening

Full walkthrough: [martechs.io/playbooks/social-listening](https://martechs.io/playbooks/social-listening?utm_source=github&utm_medium=referral&utm_campaign=readme&utm_content=social-listening)

Watches X, LinkedIn and Reddit for a brand, its competitors, the buyer's pain words and a watchlist of people. Every new post is
tagged by Claude Haiku; anything that needs a reply lands in Slack with a draft. Authors and engagers are kept as leads in SQLite.
Runs on this Mac every 10 minutes through launchd. Nothing is ever posted, replied or sent on anyone's behalf.

## Setup

```
cp .env.example .env            # fill in TREG_API_KEY and SLACK_WEBHOOK_URL; Haiku runs through the claude CLI on the Claude subscription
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

1. Poll. X brand terms every tick. Competitors, pain words, LinkedIn, Reddit and the watchlist once an hour.
2. Dedupe. `mentions.id` is `platform:post_id`; a post seen before is skipped.
3. Tag. Haiku reads 20 posts a call: complaint, question, praise, lead, competitor, trend or noise, with a reason and a draft reply.
4. Alert. One Slack message per complaint, question, lead or competitor post, with the link and the draft.
5. Harvest. Repliers and reposters (X), reactions and comments (LinkedIn) of alerted posts go to `engagers`. Reddit has no cheap endpoint.

At 7 in the morning, one five-line note on what the market said yesterday.

## Spend

Every Treg call writes a `calls` row with its real charge (the `x-treg-cost-micro` header). Before each call the day's total is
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
