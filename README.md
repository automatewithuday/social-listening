# Social listening for one brand

A small robot that reads X, LinkedIn and Reddit every 10 minutes, finds posts about your brand, your competitors and
your buyers' pain, has Claude read each one, and sends the ones worth replying to into Slack with a draft reply.
Nothing is ever posted, replied or sent on anyone's behalf. You read Slack, you decide, you reply.

Full walkthrough: [martechs.io/playbooks/social-listening](https://martechs.io/playbooks/social-listening?utm_source=github&utm_medium=referral&utm_campaign=readme&utm_content=social-listening)

**Contents**

1. [What it does, in one picture](#1-what-it-does-in-one-picture)
2. [What you get in Slack](#2-what-you-get-in-slack)
3. [How a run works, step by step](#3-how-a-run-works-step-by-step)
4. [The tagging system](#4-the-tagging-system)
5. [What it costs](#5-what-it-costs)
6. [Set it up](#6-set-it-up)
7. [Run it in the cloud](#7-run-it-in-the-cloud)
8. [The database](#8-the-database)
9. [Commands](#9-commands)
10. [Glossary](#10-glossary)
11. [Rules it never breaks](#11-rules-it-never-breaks)

---

## 1. What it does, in one picture

```mermaid
flowchart LR
    X[X] --> T
    L[LinkedIn] --> T
    R[Reddit] --> T
    T[Treg<br/>one API key for<br/>all three platforms] --> P

    subgraph tick["One tick, every 10 minutes"]
        P[Poll: search for<br/>brand, competitors,<br/>pain words, watchlist] --> D[Dedupe and store]
        D --> G[Tag each new post<br/>Jev + Claude Sonnet]
        G --> A[Alert the ones<br/>worth a reply]
        A --> H[Harvest who liked,<br/>commented, reposted]
    end

    D <--> DB[(SQLite or Turso)]
    G <--> DB
    A --> S[Slack channel]
    H --> DB
    DB --> M[7 am morning note<br/>in Slack]
```

Three outside services, one small Python program:

| Piece | What it is | Why it is here |
|---|---|---|
| **Treg** | One API that fronts many social-data providers (treg.to). One key, one bill, the price of each call comes back in a response header. | Searching X, LinkedIn and Reddit without three scrapers and three contracts. |
| **Claude** | Sonnet reads posts and writes drafts. Jev (TypeSafe) is an optional, very cheap first-pass classifier. | Deciding "is this a buyer with a problem, or a vendor doing marketing?" |
| **Slack** | An incoming webhook into one channel. | Where the founder reads alerts. No dashboard to log into. |

The program itself is about a thousand lines of Python in `listening/`. It keeps everything in one SQLite file
locally, or in Turso (hosted SQLite) when it runs in the cloud.

---

## 2. What you get in Slack

Three kinds of message. Author names and links below are made up; the shapes are exact.

**An alert.** One per post that needs a reply. The tag in capitals, who wrote it, where, when, the post quoted, and a
draft written as the founder. The draft only uses words from the post and ends with one question.

```
LEAD · @sdr_at_a_seed_startup · 1,240 followers · X · 2026-12-28
> Our 12 Google Workspace inboxes all hit spam this week. Pausing the campaign
> and buying new domains. Anyone have a provider they trust for warmup?
Draft reply: Twelve inboxes hitting spam in one week and "buying new domains" is a
rough reset. Happy to look into it. How old were the domains when sending started?
Open the post
```

**A mention.** Any post by an outsider that names the brand but needs no reply (praise, news). No draft, just so
nothing said about the brand is missed.

```
MENTION · praise · Jordan Lee · LINKEDIN · 2026-12-27
> Just moved our cold outreach infrastructure over to ExampleBrand. Setup took
> twenty minutes and the API is clean.
Open the post
```

**The morning note.** Once a day at 7, five lines on what the market said yesterday, with a tally on top.

```
examplebrand yesterday · 31 posts · 6 alerted
lead 2 · question 3 · competitor 1 · praise 2 · trend 23

Three buyers asked how to move from warmup to live sends on Microsoft inboxes.
Two agencies compared all-in-one tools against separate warmup and sending stacks.
...
```

**What a typical day looks like** for one brand with five competitors and six pain words, from the live database over
the last five days:

| | Per day |
|---|---|
| Posts found and stored | 70 to 110 |
| Of those, tagged noise or trend (never alerted) | about 90% |
| Slack alerts | 1 to 7 |
| Treg spend | $0.50 to $1.00 |

Since 17 Dec 2026 the tool has stored 1,481 posts and alerted 117 of them. Tag mix of everything stored: noise 1,056,
trend 308, question 42, competitor 28, praise 23, lead 18, complaint 4, problem 2. Most of the internet is noise; the
job is finding the 1 in 10 that is not.

---

## 3. How a run works, step by step

One "tick" runs every 10 minutes. Here is what happens inside it.

```mermaid
flowchart LR
    C{Under the<br/>daily cap?} -- yes --> P[Poll<br/>X every tick,<br/>rest hourly]
    C -- no --> T
    P --> D[Dedupe<br/>+ enrich] --> T[Tag<br/>20 per call] --> A[Alert<br/>Slack + draft] --> H[Harvest<br/>engagers] --> M[7 am?<br/>morning note]
```

**Poll.** X brand terms are searched every tick, because that is where a complaint about you shows up fastest.
Everything else (competitors, pain words, LinkedIn, Reddit, the watchlist) is searched about once an hour. Each list
on X goes out as one combined query so the provider does not rate-limit us.

**Dedupe.** Every post gets an id like `x:1234567` or `reddit:1abcd`. A post seen before is skipped. On Reddit, pain and
competitor searches are only kept inside the subreddits you list; a brand search is kept wherever it lands.

**Enrich.** Reddit search returns titles only, so the body is fetched. An X reply is stored with its parent post, so
the tagger sees what the reply is about.

**Tag.** Each new post is read and given one tag. Section 4 explains how.

**Alert.** Posts tagged complaint, question, problem, lead or competitor go to Slack with a draft. Any other post by
an outsider that names the brand goes to Slack as a plain mention. Posts older than `alert_max_age_days` are stored
and tagged but never alerted. The same author posting the same text on two platforms alerts once.

**Harvest.** People who replied to, reposted, liked or commented on an alerted post are saved to the `engagers`
table. Nothing is done with them here; an outbound pipeline can read that table later with its own checks.

**Morning note.** At 7 local time, once, five lines from Claude on yesterday's non-noise posts.

If Claude is unreachable mid-tick, the untagged posts are left for the next tick. The alert and harvest steps still
run on whatever was tagged before.

---

## 4. The tagging system

Two questions, in order: **who is writing**, then **what kind of post is it**.

```mermaid
flowchart TD
    P[A new post] --> R{Who wrote it?}
    R --> B[buyer<br/>runs or wants to run cold email,<br/>including agencies that do it for clients]
    R --> ST[provider_staff<br/>works at the brand, a competitor<br/>or any provider]
    R --> SE[seller<br/>pitches a competing product,<br/>a course, or an affiliate link]
    R --> O[other]

    B --> T{What is it?}
    O --> T
    T --> AT[complaint · question · problem<br/>lead · competitor]
    T --> PT[praise · trend]
    T --> noise

    ST --> TN[trend or noise only]
    SE --> TN

    AT --> SL[Slack alert + draft]
    PT --> MT{Names the brand?}
    MT -- yes --> SM[Slack mention, no draft]
    MT -- no --> Q[Stored, counted in<br/>the morning note]
    noise --> N[Stored, never shown]
    TN --> Q
```

### The eight tags

| Tag | Means | Slack? |
|---|---|---|
| **complaint** | A buyer is unhappy with the brand or reports a problem with it | Alert + draft |
| **question** | A buyer asks a how-to the brand could answer (setup, warmup, suspensions, deliverability) | Alert + draft |
| **problem** | A buyer's post is about a deliverability problem in their own operation that is still open, and asks nothing: inboxes suspended, landing in spam, warmup not working. Counts even when told as a lesson, as long as the fix is at most under way | Alert + draft |
| **lead** | A buyer asks which provider to pick, or says they will buy, switch or add inboxes or domains. Also a buyer who paused, bought or is warming new domains after landing in spam | Alert + draft |
| **competitor** | A buyer compares providers, asks about switching, or complains about a competitor | Alert + draft |
| **praise** | Someone recommends or thanks the brand, or names it in their stack | Mention if it names the brand |
| **trend** | Industry news or observation with nothing to reply to, including competitor marketing and staff posts | Mention if it names the brand |
| **noise** | Unrelated, spam, job ads, link-only, the brand's own staff, sellers and affiliates | Never |

Rules that took real mistakes to learn, now written into the prompt:

- **Agencies are buyers.** An agency running cold email for clients buys mailboxes. An early version called them
  sellers and threw away twelve customer endorsements as noise.
- **A brand mention is never noise.** If the text names the brand and the author is not staff and not pushing an
  affiliate link, it reaches Slack, as an alert or as a mention. A spelling that also means something else
  ("inbox kit" is also vape kits and model kits) counts only when a cold-email word sits next to it.
- **A lesson about spam is still a lead, a solved one is not.** Someone who writes "we burned 12 domains, here is
  what we learned" is about to buy new ones. Domain warm-up takes weeks, so this is the moment to be in the
  conversation. But a post that tells a past problem with its cause and fix already in place, as advice to readers,
  is `trend`: the author is teaching, not buying. So is spam mentioned in passing in a post about something else.
- **Staff and sellers never alert.** However good the post, a competitor's founder is not a lead. Your own founders
  go in the brand file's `staff` list: the model once called a founder's launch post "seller praise" and it reached
  Slack as a mention. A name or handle on that list is always `provider_staff`, whatever the model says.
- **The draft never guesses.** It quotes the post's own words and asks one specific question. No prices, no
  features, no promises.

### Who does the reading

Two modes. The cheap one is used when `TYPESAFE_API_KEY` is set.

```mermaid
flowchart LR
    subgraph cascade["With TYPESAFE_API_KEY (cheaper, used in production)"]
        J[Jev reads every post<br/>role + tag + in-market score<br/>about $0.00002 a post] --> F{Alert tag, or<br/>outsider brand mention?}
        F -- yes --> S1[Sonnet confirms the tag<br/>and writes the draft]
        F -- no --> K[Jev's tag stands]
    end
    subgraph sonnet["Without it"]
        S2[Sonnet reads every post<br/>20 per call, tags and drafts]
    end
```

Jev is a TypeSafe System One model: it returns typed judgments with probabilities rather than prose, and it is fast
and almost free. Measured on 120 stored posts, Jev alone alerted about twice as often as Sonnet, so Sonnet keeps the
final say on anything that would reach Slack. Each post's `reason` column records both opinions, for example
`jev: buyer 92%, problem 61%, in market 72%; sonnet: problem`.

Sonnet reads up to 3,000 characters of each post. Earlier it read 1,500, and brand mentions deep in long LinkedIn
posts were missed.

Sonnet runs through the Claude Code CLI on a Claude subscription when the tool runs on your machine, and through the
API (`ANTHROPIC_API_KEY`) in the cloud.

---

## 5. What it costs

### Treg (the data)

Every call is logged in the `calls` table with its real charge, read from the response header. Prices per call, from
the catalogue:

| What | Endpoint | Per call |
|---|---|---|
| X search | `getxapi.x.search.posts` | $0.00033 |
| X post detail, replies, reposters | `getxapi.x.post.*` | $0.00033 |
| LinkedIn search | `scrapecreators.x.v1-linkedin-search-posts` | $0.00188 |
| LinkedIn person's posts (watchlist) | `tikhub.x.linkedin-web-v2-get-user-posts` | $0.001 |
| LinkedIn reactions | `harvestapi.linkedin.post.reactions` | $0.004 |
| LinkedIn comments | `crawl4ai.linkedin.post.comments` | $0.00135 |
| Reddit search | `crawl4ai.reddit.search.posts` | $0.0009 |
| Reddit post body | `treg.reddit.post.detail:free` | $0 (200 a day free) |

Three guards keep spend predictable:

```mermaid
flowchart LR
    C[Call wanted] --> CAP{"Today's total +<br/>this call > daily cap?"}
    CAP -- yes --> X[Stop polling until midnight<br/>one Slack line]
    CAP -- no --> FREE[Ask the endpoint's<br/>:free id first]
    FREE -- ok --> DONE[Logged at $0]
    FREE -- "4xx: free quota gone" --> PAID[Paid id,<br/>for the rest of this tick]
    PAID -- ok --> DONE2[Logged at real cost]
    PAID -- provider error --> RT[Treg Smart Router once,<br/>failed provider excluded,<br/>capped at $0.01]
```

1. **Daily cap** per brand (`daily_cap_usd` in the brand file). At the cap, polling stops until midnight. Tagging and
   alerting of posts already stored still run.
2. **Free first.** Treg grants a few calls a day per endpoint at no cost. Every direct endpoint is asked on its
   `:free` id first. On 29 Dec 2026, 246 of 402 calls cost nothing.
3. **Per-call ceiling** of $0.01. No endpoint in the price list is above it, and the router fallback is told the same
   limit in a header.

Real daily totals for one brand, five competitors, six pain words, a 10-person watchlist:

| Day | Calls | Spend | Note |
|---|---|---|---|
| 25 Dec 2026 | 1,478 | $1.25 | first full cloud day, no free-first yet |
| 26 Dec | 1,307 | $0.98 | |
| 27 Dec | 800 | $0.64 | |
| 28 Dec | 821 | $0.52 | free-first switched on |

So: **about $15 to $30 a month** for the data, before you tune anything.

### Claude (the reading)

- **Jev**: about $0.00002 a post. 100 posts a day is $0.002. Rounding error.
- **Sonnet**: with Jev in front, Sonnet only sees alert candidates and brand mentions, roughly 10 to 30 posts a day
  in one or two calls, plus one call for the morning note. Without Jev, every post goes to Sonnet, 20 per call, so
  about 5 calls a day at 100 posts. On your own machine this bills the Claude subscription, not an API key. In the
  cloud it is API usage; check the Anthropic console after the first day.

### Hosting

- **Local**: $0. launchd on a Mac.
- **Cloud**: Trigger.dev runs the tick, Turso holds the database. Both have free tiers that cover this volume at the
  time of writing. A tick takes 10 to 60 seconds and runs 144 times a day.

---

## 6. Set it up

About 20 minutes if you already have a Treg key and a Slack webhook. You need Python 3.12+, `uv`, and the `claude`
CLI logged in to a Claude subscription (or an `ANTHROPIC_API_KEY`).

### What to collect first

1. A **Treg API key** from [treg.to](https://treg.to).
2. A **Slack incoming webhook** for the channel that should get alerts (Slack: Apps, Incoming Webhooks, Add to channel).
3. Your **brand name and website**. The wizard works out the rest: spellings, handle, competitors, pain words, subreddits.
4. A **TypeSafe key** for Jev. Optional but recommended: it cuts Sonnet usage by about 80%.

### Steps

```bash
git clone https://github.com/automatewithuday/social-listening.git && cd social-listening
uv sync
uv run python -m listening init
```

`init` is a nine-step wizard. Every prompt has a default; Enter accepts it. It takes about ten minutes, costs about
$0.01 of Treg and one Sonnet call, and ends with a working brand file.

```mermaid
flowchart TB
    subgraph r1[" "]
        direction LR
        S1[1 Check<br/>machine] --> S2[2 Keys<br/>to .env] --> S3[3 Brand<br/>name + site] --> S4[4 Sonnet<br/>drafts file] --> S5[5 You<br/>review]
    end
    subgraph r2[" "]
        direction LR
        S6[6 Test<br/>searches] --> S7[7 Pick<br/>watchlist] --> S8[8 Write file<br/>+ Slack test] --> S9[9 First tick<br/>send / print / skip]
    end
    r1 --> r2
```

| Step | You give | It does | Outside calls |
|---|---|---|---|
| 1 | nothing | Checks Sonnet can run: `claude` CLI on a subscription, or an API key in `.env`. Loads an existing `.env`. | none |
| 2 | Treg key, Slack webhook, TypeSafe key (optional) | Saves each to `.env`. Skips any already set. Never prints a value. | none |
| 3 | brand name, website URL | Fetches the homepage, strips it to text, finds X, LinkedIn and Reddit links. Proposes the X handle. | 1 HTTP fetch |
| 4 | nothing | Sonnet drafts `what`, `staff` (founders named on the site), `brand_terms`, `brand_patterns`, context words, up to 5 `competitors`, `also_competitors`, 5 to 8 `pain_words`, `reddit_subreddits`. Subreddits linked from the site are added. | 1 Sonnet call |
| 5 | Enter, or a new comma-separated list per field | Replaces any list you retype. Caps competitors at five. | none |
| 6 | nothing | Searches the brand term on X, LinkedIn and Reddit. Prints count, three sample posts and the cost from the ledger. A failed platform is reported and skipped. | 3 Treg searches |
| 7 | numbers to pick, LinkedIn slugs | One X search over all pain words; the ten most-followed authors are offered. Display names from a router fallback are filtered out. | 1 Treg search |
| 8 | daily cap (1.50), alert window (14) | Writes `brands/<name>.toml`, re-reads it to prove it parses, refuses to overwrite without `yes`, sends one Slack line. | 1 Slack post |
| 9 | send / print / no | Runs a full tick. A fresh database holds up to 14 days of posts and may alert 20 to 60 times, so `print` is the default. | a normal tick |

A bad answer never crashes the wizard: a non-number at the cap prompt falls back to the default, a website that blocks
bots leaves Sonnet working from the name, a failed search is printed and skipped. Stopping early writes nothing to
`brands/`; keys already typed stay in `.env`.

Then, any time:

```bash
uv run --env-file .env python -m listening doctor                  # which keys are set, which database, today's spend
uv run --env-file .env python -m listening search x mybrand        # one real search; prints posts and what it cost
uv run --env-file .env python -m listening tick                    # one full run
uv run python -m unittest test_listening.py                        # offline tests, no keys needed
```

`doctor` output looks like this:

```
database: data/listening.db
TREG_API_KEY: set
SLACK_WEBHOOK_URL: set
TYPESAFE_API_KEY: set
ANTHROPIC_API_KEY: not set
tagging: Jev then Sonnet; Sonnet via claude CLI on subscription (/opt/homebrew/bin/claude)
brand: mybrand  cap $1.50  spent today $0.0000
mentions: 0 total, 0 untagged, 0 alerted
```

And the last line of a tick:

```
[2026-12-29T10:50:12] mybrand: {"new": 14, "tagged": 14, "alerted": 2, "cap_hit": false, "harvested": 9}
```

### The brand file, by hand if you prefer

`init` writes `brands/mybrand.toml`; you can also copy `brands/example.toml` and fill it in yourself. Every field with a comment:

```toml
name = "mybrand"
x_handle = "mybrand"
daily_cap_usd = 1.50          # Treg spend per day; polling stops when reached
alert_max_age_days = 14       # older posts are stored and tagged but never alerted (3 is a good value once you trust it)

what = "sells mailboxes and sending domains for cold email"   # one line the tagger reads
staff = ["Jane Founder", "janefounder"]                        # founders and team, names or handles: never alerted, never a mention
brand_terms = ["mybrand", "@mybrand"]                          # searched on every platform
brand_patterns = ["mybrand", "my brand"]                       # if the text contains one of these it is a brand mention: never noise
brand_patterns_in_context = ["my brand"]                       # ambiguous spellings: a mention only next to a word from brand_context
brand_context = ["inboxes", "mailbox", "domain", "cold email", "warmup", "deliverability"]
competitors = ["rival one", "rival two"]                       # searched hourly
also_competitors = []                                          # treated as competitors when read, not searched
pain_words  = ["landing in spam", "deliverability", "email warmup"]
reddit_subreddits = ["Coldemailing", "EmailOutreach"]          # pain and competitor hits on Reddit kept only here; brand hits kept anywhere

[watchlist]
x = ["someone_worth_following"]
linkedin = ["their-linkedin-slug"]
```

Real brand files are gitignored. Every `.toml` in `brands/` is loaded; `--brand <name>` or `LISTENING_BRAND=<name>` picks one, otherwise the first.

**The `staff` list.** Put your founders, team and brand accounts here, as names or handles, in whatever spellings
appear on each platform ("Jane Founder" for LinkedIn, "janefounder" for X). The brand's `x_handle` is always
included. A post by anyone on the list is forced to role `provider_staff`: it is never a Slack alert and never a
brand mention, whatever the model thinks, and an alert tag the model picked becomes `trend`. Matching is exact on the
author's name or profile slug with spaces removed, so a founder with a common first name does not catch strangers.
Replies to a founder's post by outsiders still count. `init` asks Sonnet to find founders on the website; add anyone
it missed, and agency founders your company has acquired. A change to this list reaches the cloud on the next
`npx trigger.dev@latest deploy`.

### Run it every 10 minutes on a Mac

```bash
sed -e "s#/path/to/social-listening#$PWD#g" -e "s#/path/to/uv#$(which uv)#g" launchd/io.martechs.listening.plist \
  > ~/Library/LaunchAgents/io.martechs.listening.plist
launchctl load ~/Library/LaunchAgents/io.martechs.listening.plist
```

Log: `data/listening.log`. Stop: `launchctl unload ~/Library/LaunchAgents/io.martechs.listening.plist`.
launchd only fires while the Mac is awake. For a laptop that sleeps, use the cloud.

---

## 7. Run it in the cloud

```mermaid
flowchart LR
    subgraph local["On your Mac"]
        LD[launchd, every 10 min] --> PY1[python -m listening tick]
        PY1 --> F[(data/listening.db)]
        PY1 --> CLI[claude CLI<br/>subscription]
    end
    subgraph cloud["Trigger.dev"]
        CR[cron, every 10 min] --> PY2[run.py tick<br/>same Python code]
        PY2 --> TU[(Turso<br/>hosted SQLite)]
        PY2 --> API[Anthropic API]
    end
    PY1 --> TR[Treg]
    PY2 --> TR
    PY1 --> SL[Slack]
    PY2 --> SL
```

Same code, two differences: the cloud machine has no disk that survives between runs, so the database is Turso; and it
has no Claude subscription login, so Sonnet runs on an API key.

```bash
brew install tursodatabase/tap/turso && turso auth login
turso db create listening --tursodb && turso db show listening     # copy the URL
turso db tokens create listening                                    # copy the token

npm install && npx trigger.dev@latest login
# 1. Put your Trigger.dev project ref in trigger.config.ts
# 2. In the Trigger.dev dashboard, set these environment variables:
#    TREG_API_KEY  SLACK_WEBHOOK_URL  ANTHROPIC_API_KEY  TYPESAFE_API_KEY
#    TURSO_DATABASE_URL  TURSO_AUTH_TOKEN  TZ=Asia/Kolkata   (your timezone; it decides when "7 am" and "today" are)
#    LISTENING_BRAND=mybrand   (optional with one brand file: the first one is used)
npx trigger.dev@latest dev        # the schedule fires on your machine while this runs; good for a first test
npx trigger.dev@latest deploy     # live
```

Keys for the cloud live in the Trigger.dev dashboard, never in `.env`. `.env` is only read by local `uv run --env-file .env`
commands.

Already have posts in a local database? Copy them up once:

```bash
# with TURSO_DATABASE_URL and TURSO_AUTH_TOKEN in .env for this one run
uv run --env-file .env python -m listening migrate
```

Local commands also talk to Turso whenever `TURSO_DATABASE_URL` is set in `.env`, so `doctor` and `tag --dry-run`
work against the live database from your laptop.

---

## 8. The database

Four tables, one schema file (`listening/schema.sql`), applied on every connect.

```mermaid
erDiagram
    mentions ||--o{ engagers : "harvested from"
    mentions {
        text id PK "platform:post_id"
        text platform "x | linkedin | reddit"
        text list "brand | competitor | pain | watchlist"
        text term "what search found it"
        text author
        text url
        text text "the tagger reads up to 3000 chars"
        text posted_at
        text role "buyer | provider_staff | seller | other"
        text tag "one of the eight"
        text reason "jev and sonnet verdicts"
        text draft_reply
        int is_lead
        text alerted_at
        text harvested_at
    }
    engagers {
        text mention_id FK
        text handle
        text name
        text url
        text kind "like | comment | repost"
    }
    calls {
        text endpoint
        real cost_usd "real charge from Treg"
        text status "ok | error | cap_hit"
        int ms
        text created_at
    }
    jobs {
        text job "x_other | linkedin | reddit | watchlist | morning | cap_alert"
        text last_run_at
    }
```

- **mentions** is the main table: every post ever found, with its tag and draft.
- **engagers** is the lead list: people who engaged with alerted posts. Read it from an outbound tool; nothing here sends.
- **calls** is the ledger: one row per Treg call, including failures and cap hits.
- **jobs** remembers when each hourly job last ran, so a restart does not re-search everything.

Useful queries:

```sql
-- what alerted this week
select tag, platform, author, substr(text, 1, 100), url from mentions where alerted_at >= date('now', '-7 days') order by alerted_at desc;

-- tag mix
select tag, count(*) from mentions group by tag order by 2 desc;

-- spend by day
select substr(created_at, 1, 10) day, count(*) calls, round(sum(cost_usd), 3) usd from calls group by day order by day desc;
```

---

## 9. Commands

All run as `uv run --env-file .env python -m listening <command>`. Add `--brand <name>` to pick a brand file.

| Command | Does |
|---|---|
| `init` | Set up a new brand step by step: keys, website, Sonnet draft, review, test searches, watchlist, file, Slack test, first tick. Run without `--env-file`. |
| `tick` | One full run: poll what is due, tag, alert, harvest, morning note if it is 7. |
| `search <x\|linkedin\|reddit> <term>` | One search call. Prints the posts and the exact cost. Good for testing a new term. |
| `tag` | Tag every untagged post now. |
| `tag --dry-run` | Show what the tagger would return for the next 20 untagged posts. Writes nothing. Good after changing the prompt. |
| `morning` | Send the morning note now. |
| `doctor` | Which keys are set, which database, today's spend, how many posts are untagged. |
| `migrate` | Copy the local SQLite file into Turso, once. |

Tests: `uv run python -m unittest test_listening.py`. They run offline with fake HTTP and cover the cap, free-first,
router fallback, dedupe, the hourly schedule, the tag-then-alert flow, the Jev-then-Sonnet cascade and the init wizard.

---

## 10. Glossary

| Word | Means here |
|---|---|
| **Tick** | One run of the program. Happens every 10 minutes. |
| **Mention** | Any post the tool stored, whatever it is about. Also the name of the main table. |
| **Tag** | The one label each post gets: complaint, question, problem, lead, competitor, praise, trend or noise. |
| **Role** | Who wrote the post: buyer, provider_staff, seller or other. Decided before the tag. |
| **Alert** | A Slack message with a draft reply. Only five tags produce one. |
| **Brand mention** | A post whose text names the brand, by an outsider. Always reaches Slack. |
| **Watchlist** | People whose every new post is stored, whatever it says. |
| **Pain words** | Phrases a buyer uses when the thing you sell would help them. |
| **Treg** | The data API. One key, many providers, pay per call. |
| **Smart Router** | Treg's own fallback that tries several providers for the same search. Used only when the pinned provider errors. |
| **Jev** | TypeSafe's System One model. Fast, typed judgments with probabilities. The cheap first reader. |
| **Sonnet** | Claude Sonnet. Confirms tags and writes drafts. |
| **Turso** | Hosted SQLite over HTTP. The cloud database. |
| **Trigger.dev** | A cron-job host that runs the Python tick in the cloud. |
| **launchd** | The Mac's built-in scheduler. Runs the tick locally. |
| **Webhook** | A URL that Slack gives you; posting JSON to it puts a message in a channel. |

---

## 11. Rules it never breaks

- Every reply is a draft. A human sends it, or does not.
- The draft uses only what is in the post. No prices, features or promises.
- No spend past the daily cap. No single call over $0.01.
- Nothing is posted, liked, followed or messaged on any platform.
- No lead goes into a sequence from here. `engagers` is a table another tool reads, with its own checks.

## Licence

MIT. See LICENSE.
