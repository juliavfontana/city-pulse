# City Cultural Pulse

A weekly signal tracker monitoring what people search across tech, culture, fashion,
food, and travel in Berlin, New York, and Paris — and how those signals compare.

Built to surface how city identity shows up in search behaviour, and to predict
which topics are about to peak before they go mainstream.

---

## Project structure

```
city-pulse/
├── config.py               # all seed queries + city settings (start here)
├── collect.py              # data collection — Google Trends + Autocomplete
├── collect_berlin.py       # thin entry point for Berlin
├── collect_newyork.py      # thin entry point for New York
├── collect_paris.py        # thin entry point for Paris
├── events.py               # Luma events — topics, venue types, areas
├── reddit.py               # Reddit talk volume per search term (official API)
├── venues.csv              # known venues → venue type (add new ones here)
├── analyze.py              # trend scoring + report generation
├── report.py               # weekly HTML report
├── lifecycle.py            # long-history trend lifecycle infographics
├── run_weekly.sh           # the Sunday run (collect, events, Reddit, report, data backup)
├── .env                    # Reddit API credentials (git-ignored, never committed)
├── data/
│   ├── berlin/             # berlin CSVs (trends, autocomplete, cumulative)
│   ├── new_york/           # new york CSVs
│   └── paris/              # paris CSVs
├── reports/                # weekly reports, trend scores, comparison reports
└── README.md
```

---

## Setup (5 minutes)

### 1. Install dependencies

```bash
python3 -m venv .venv
.venv/bin/pip install pytrends pandas numpy requests
```

Run the scripts with `.venv/bin/python` (e.g. `.venv/bin/python collect_berlin.py`).

### 2. Verify config

```bash
python3 config.py
```

Should print seed counts per city and domain — no API calls needed.

### 3. Reddit credentials (optional)

The Reddit collector (`reddit.py`) uses Reddit's official API. Without credentials it
prints a "Skipping" line and the rest of the weekly run carries on.

1. Log in to Reddit and go to <https://www.reddit.com/prefs/apps>. Click **create another app**.
   If Reddit asks you to request API access first, fill in its developer request form
   (personal, non-commercial research, read-only, about 400 requests a week) and wait for approval.
2. Pick **script**. Name: `city-pulse`. Redirect URI: `http://localhost:8080` (required, not used).
3. After creating it, the client ID is the short string under the app name; the secret is next to **secret**.
4. Create a file called `.env` in this folder (it's git-ignored):

   ```
   REDDIT_CLIENT_ID=your-client-id
   REDDIT_CLIENT_SECRET=your-secret
   REDDIT_USER_AGENT=script:city-pulse:v1.0 (weekly research)
   ```

   The weekly run is started by launchd, which doesn't load your shell profile, so the
   `.env` file is what it reads. Variables set in the environment win over `.env`.
5. Check it: `.venv/bin/python reddit.py --city berlin` (takes a couple of minutes).

No extra Python packages are needed; it uses `requests`.

---

## Weekly workflow

### Step 1: Test run (no API calls)

```bash
python3 collect_berlin.py --test
python3 collect_newyork.py --test
python3 collect_paris.py --test
```

### Step 2: Live collection

```bash
python3 collect_berlin.py
python3 collect_newyork.py
python3 collect_paris.py
```

Or call directly with a city flag:

```bash
python3 collect.py --city berlin
python3 collect.py --city new_york
python3 collect.py --city paris
```

Outputs per city to `data/<city>/`:
- `trends_YYYY-WXX.csv` — Google Trends snapshot
- `autocomplete_YYYY-WXX.csv` — autocomplete suggestions
- `trends_all.csv` — cumulative trends (appended each run)
- `autocomplete_all.csv` — cumulative autocomplete; every week's suggestions are kept
  (deduplicated only within the same week + language), so you can compare weeks
- `rising_YYYY-WXX.csv` / `rising_all.csv` — Google Trends rising searches per domain category (from 2026-W45)
- `run_meta_YYYY-WXX.json` — run metadata

The week label is the ISO week of the most recent Sunday, so the Sunday run and a
Monday catch-up run get the same label.

### Step 2b: Reddit talk volume

```bash
.venv/bin/python reddit.py --test          # dry run, no API calls, made-up numbers
.venv/bin/python reddit.py                 # all cities
.venv/bin/python reddit.py --city berlin
```

Outputs per city to `data/<city>/`:
- `reddit_YYYY-WXX.csv` — per search term: posts, upvotes, comments, top post
- `reddit_posts_YYYY-WXX.csv` — the matching posts, one row each
- `reddit_all.csv` — cumulative per-term rows (live runs only)

### Step 3: Weekly HTML report

```bash
.venv/bin/python report.py                 # latest collected week
.venv/bin/python report.py --week 2026-W42
```

Writes `reports/weekly_report_<week>.html`: a "This week" summary at the top (only findings
that pass the noise checks: beyond normal churn, consistent across Trends pulls), overview with normal-churn context, new/gone per
domain, Berlin English vs German, auto-flagged tidbits, anchored Trends charts, rising searches,
AI & builder terms, Luma events, Reddit talk and caveats.
Generated automatically by `run_weekly.sh` after the Sunday collection.

### Step 4: Analyze

Single city:
```bash
python3 analyze.py --city berlin
python3 analyze.py --city new_york --weeks 6
python3 analyze.py --city paris
```

Cross-city comparison (requires data for 2+ cities):
```bash
python3 analyze.py --compare
```

Outputs to `reports/`:
- `trend_scores_<city>_YYYY-WXX.csv` — scored and ranked queries
- `weekly_report_<city>_YYYY-WXX.txt` — report + LinkedIn post draft
- `comparison_report_YYYY-WXX.txt` — cross-city comparison

### Step 5: Trend lifecycle infographic

The weekly data only covers the last 12 months, too short to see where a trend sits
in its lifecycle. `lifecycle.py` pulls the same seed terms from 2015 to today at
monthly resolution and renders an infographic: the lifecycle curve ("still growing",
"at their peak", "past their peak") plus one sparkline per term.

```bash
.venv/bin/python lifecycle.py --fetch          # pull the long history (slow, resumable)
.venv/bin/python lifecycle.py                 # chart both cities
.venv/bin/python lifecycle.py --city berlin --top 14
```

Raw pulls go to `data/<city>/lifecycle_history.csv` (resumable: a rerun fetches only
missing terms). The chart is written to `reports/lifecycle_<city>.svg` and `.png`
(PNG via headless Chrome). Each line is a 12-month rolling average of that term's
own Google searches, scaled to its own peak; "up X%" compares the last 12 months
with the 12 before, and "X% of peak" compares the last 12 months with the term's
best 12 months since 2015. Terms are picked and ranked by current interest
relative to the Duolingo anchor, spread across the lifecycle instead of taking
the biggest overall.

---

## Repositories and data backup

- **This repo (public)** holds the code only. `data/` and `reports/` are git-ignored.
- **`city-pulse-data` (private)** holds `data/` and `reports/`. It is tracked from this same
  folder through a separate git directory, so no paths change:

  ```bash
  git --git-dir=.git-data --work-tree=. status -- data reports
  ```

  `run_weekly.sh` commits and pushes the new week there after each Sunday run.
  Autocomplete history can't be re-collected later, so this backup matters.

To restore data on a new machine, clone the private repo and copy its `data/` and `reports/`
into this folder.

---

## Methodology notes

- **Google Trends** data is normalized 0–100 within each batch, so every batch
  (4 seeds) also includes the same anchor term (`TRENDS_ANCHOR` in `config.py`,
  currently "Duolingo"). `analyze.py` scores `relative_interest` = interest as a %
  of the anchor's interest in that batch and week, and `--compare` normalizes all
  cities together. Regions are state-level in both cities (DE-BE, US-NY), weekly
  over 12 months. Caveat: this makes cities comparable *relative to the anchor's
  local popularity*, not in absolute search volume, which Trends never exposes.
  Only `google_trends_anchored` rows are analyzed; older rows stay in the file.
- **Rising terms are checked across pulls**: every run re-fetches 12 months, and
  Trends revises past weeks each time (in Berlin by ~10% typically, 200%+ for small
  terms flipping between 0 and a few points; New York ~3%). So the report only
  lists a term as rising (last 4 weeks vs the 8 before) if it rises in at least 3
  of the last 4 weekly pulls (`trends_<week>.csv`), ranked by median change.
- **Seed overrides**: short templates that get hijacked in one city (e.g.
  "founders New York" → NY Giants / NY Times) are swapped per city via
  `SEED_OVERRIDES` in `config.py`, without changing other cities' seeds.
- **Language coverage**: Berlin and Paris seeds include both English and local
  language queries (German/French) to capture full local search reality.
  New York is English only. Cross-city comparisons use the full seed set per city.
- **Autocomplete** runs plain queries only — no prefix engineering. This captures
  natural search completions rather than forcing question formats.
- **Autocomplete languages**: each seed is fetched with English results, and again with
  local-language results (`hl=de` for Berlin, `hl=fr` for Paris). The `hl` column records which.
- **Dry runs** (`--test`) write only `_dryrun` files and never touch the cumulative files.
  `analyze.py` also ignores any non-`google_trends` rows in `trends_all.csv`.
- **Google Trends** is rate-limited (HTTP 429); the collector backs off and retries.
  To keep requests down, each distinct search is fetched once (Google treats "Berlin theater"
  and "Theater Berlin" as the same search), and terms with zero interest in all data so far are
  skipped except every 4th week. Batches are ordered by past interest so small terms aren't
  batched with big ones and rounded to 0.
- **Autocomplete rank**: from 2026-W45 each suggestion's position in the dropdown (1–10) is
  stored in `rank`; the report flags suggestions that climb 3+ places.
- **AI & builder terms** (`builder` domain in `SEED_TEMPLATES`, from 2026-W45): tech / AI concepts
  without the city name (Trends is already limited to the region). Reported in their own section,
  so they don't distort the week-over-week comparisons of the original five domains.
- **Luma events** (`events.py`, from 2026-W45): each city's Luma Discover iCal feed — the official
  "Add iCal Subscription" feed of upcoming approved events, a featured slice of ~50 events (~4 weeks
  ahead in Berlin, ~1 week in New York, so compare shares, not counts). Events are tagged with topics
  (`EVENT_TOPICS`), venue type (`venues.csv`, then keyword rules in `VENUE_TYPES`), area and time of
  day. "Address hidden" = the venue is only shown after the host approves the registration. The
  report lists venues without a type, with a suggested type guessed from the event's own text (check
  it before using it); add them to `venues.csv` (by venue name, or street address when unnamed). The
  weekly run prints paste-ready `city,venue,type` lines in the log. Each run re-tags stored events, and
  `.venv/bin/python events.py --retag` applies edits to `venues.csv` or the topic rules right away
  (no fetching). `events_all.csv` keeps one row per event with the weeks it was first/last seen.
- **Hidden addresses**: when a host hides the address until approval, it stays "Address hidden"
  (that gating is itself a signal), and is never looked up elsewhere. If the host's own title or
  description describes the place ("a loft in SoHo", "Venue: The Delta Campus"), the snippet is kept
  as `venue_hint` and the report lists it; confirm a type by hand in `data/event_venues.csv`
  (uid, city, title, described_type; per-event, so it lives in the private data repo).
- **Rising searches**: per domain, Trends' "rising" searches for a whole category in the region
  (`RISING_CATEGORIES` in `config.py`, last 3 months). Our own seed terms are too small for
  Trends to return rising searches. Categories include unrelated sports/TV/celebrity searches.
- **Reddit talk** (`reddit.py`, from 2026-W48): for every seed term, the posts from the last 7 days
  in the city's local subreddits (`REDDIT_SUBREDDITS` in `config.py`) that match it, with their upvotes
  (Reddit's net score) and comment counts. The city name and filler words are dropped from the search
  ("Berlin nightlife" → "nightlife"), since the subreddit already says which city and Reddit only returns
  posts containing every word. Comments themselves aren't searched (the API doesn't offer it). Each city
  has its own mix of subreddits, so compare a city with its own past weeks. The report flags terms with
  3+ posts and 2× their average of the previous weeks (from 3 weeks of data), and marks them "ahead of
  Google" when Google Trends shows no rise for the same term. The collector waits 1 second between
  requests and follows Reddit's rate-limit headers (limit: 100 requests a minute); a full run is about
  300 requests. Subreddits that are missing, private or NSFW are skipped with a log line.
- **Schedule**: `run_weekly.sh` runs Berlin + New York every Sunday at 19:00 via
  `~/Library/LaunchAgents/org.citypulse.weekly.plist`. Logs go to `logs/`. If the Mac is
  asleep it runs on wake; if it's shut down, that week is skipped.

---

## Roadmap

- [x] Multi-city architecture (Berlin, New York, Paris)
- [x] Local language seeds (German for Berlin, French for Paris)
- [x] Cross-city comparison report
- [ ] Week 3–4: Sentence-transformer embeddings to cluster similar queries
- [ ] Month 2: Binary trend prediction model (will this topic peak in 2 weeks?)
- [ ] Month 3: LLM layer — ask Claude to predict follow-on queries, validate against data
