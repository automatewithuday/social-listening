-- All timestamps are local time, ISO 8601 without offset (one machine, one clock).
create table if not exists mentions (
  id               text primary key,      -- platform:post_id
  brand            text not null,
  platform         text not null,         -- x | linkedin | reddit
  list             text not null,         -- brand | competitor | pain | watchlist
  term             text not null,         -- the search term or handle that found it
  author           text,
  author_url       text,
  author_followers integer,
  url              text not null,
  text             text not null,
  posted_at        text,
  found_at         text not null,
  tag              text,                  -- complaint | question | problem | praise | lead | competitor | trend | noise
  reason           text,
  draft_reply      text,
  is_lead          integer,
  alerted_at       text,
  harvested_at     text
);
create index if not exists mentions_untagged on mentions (brand, tag) where tag is null;

create table if not exists engagers (
  mention_id text not null references mentions (id),
  platform   text not null,
  handle     text not null,
  name       text,
  url        text,
  kind       text not null check (kind in ('like', 'comment', 'repost')),
  found_at   text not null,
  primary key (mention_id, platform, handle, kind)
);

-- The ledger: one row per Treg call, success or failure.
create table if not exists calls (
  id          integer primary key,
  brand       text not null,
  endpoint    text not null,
  params_json text not null,
  cost_usd    real not null default 0,
  status      text not null,             -- ok | error | cap_hit
  ms          integer,
  created_at  text not null
);
create index if not exists calls_brand_day on calls (brand, created_at);

create table if not exists jobs (
  brand       text not null,
  job         text not null,
  last_run_at text not null,
  primary key (brand, job)
);
