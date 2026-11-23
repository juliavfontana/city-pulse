"""
City Cultural Pulse — Reddit talk-volume collector
For each seed term in config.py, searches the city's local subreddits
(REDDIT_SUBREDDITS) for posts from the last 7 days and records how many there
are, their upvotes and their comment counts. A "talk volume" signal per topic,
to compare with Google search interest and catch topics rising on Reddit first.

Uses Reddit's official API (OAuth, "script" app, app-only access). Credentials
come from environment variables, or from a git-ignored .env file in this folder
(launchd doesn't load your shell profile, so the weekly run needs the .env):

    REDDIT_CLIENT_ID=...
    REDDIT_CLIENT_SECRET=...
    REDDIT_USER_AGENT=script:city-pulse:v1.0 (weekly research)   # optional

Without credentials a live run logs a message and exits cleanly, so the weekly
run carries on.

Usage:
    python3 reddit.py                  # all cities in REDDIT_SUBREDDITS
    python3 reddit.py --city berlin
    python3 reddit.py --test           # dry run, no API calls, no credentials needed

Outputs per city to data/<city>/:
    reddit_YYYY-WXX.csv        — one row per seed term: posts, upvotes, comments
    reddit_posts_YYYY-WXX.csv  — the matching posts (one row per post)
    reddit_all.csv             — cumulative per-term rows (live runs only)
"""

import argparse
import hashlib
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests

from collect import current_week, search_key
from config import CITIES, get_seeds, REDDIT_SUBREDDITS, REDDIT_CITY_WORDS, REDDIT_STOPWORDS

TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
API = "https://oauth.reddit.com"
DEFAULT_USER_AGENT = "script:city-pulse:v1.0 (weekly research)"
MIN_INTERVAL = 1.0   # seconds between requests (Reddit allows ~100/min per app)
MAX_PAGES = 3        # 100 posts per page; a term that fills all pages is marked capped
WINDOW_DAYS = 7


# ── Credentials ───────────────────────────────────────────────────────────────

def load_dotenv(path: Path = Path(".env")):
    """KEY=value lines from .env into the environment; real env vars win."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def credentials():
    load_dotenv()
    cid, secret = os.environ.get("REDDIT_CLIENT_ID"), os.environ.get("REDDIT_CLIENT_SECRET")
    ua = os.environ.get("REDDIT_USER_AGENT") or DEFAULT_USER_AGENT
    return (cid, secret, ua) if cid and secret else None


# ── API client ────────────────────────────────────────────────────────────────

class Reddit:
    """Minimal app-only OAuth client that paces itself and respects Reddit's
    rate-limit headers (X-Ratelimit-Remaining / -Reset) and 429s."""

    def __init__(self, client_id: str, secret: str, user_agent: str):
        self.auth = (client_id, secret)
        self.session = requests.Session()
        self.session.headers["User-Agent"] = user_agent
        self.token_expires = 0
        self.last = 0.0
        self.requests = 0

    def authenticate(self):
        r = self.session.post(TOKEN_URL, auth=self.auth, data={"grant_type": "client_credentials"}, timeout=30)
        r.raise_for_status()
        body = r.json()
        if "access_token" not in body:
            raise RuntimeError(f"Reddit didn't return a token: {body.get('error', body)}")
        self.session.headers["Authorization"] = f"bearer {body['access_token']}"
        self.token_expires = time.time() + body.get("expires_in", 3600) - 60

    def get(self, path: str, params: dict) -> requests.Response:
        for attempt in range(4):
            if time.time() > self.token_expires:
                self.authenticate()
            wait = MIN_INTERVAL - (time.time() - self.last)
            if wait > 0:
                time.sleep(wait)
            self.last = time.time()
            self.requests += 1
            r = self.session.get(API + path, params={**params, "raw_json": 1}, timeout=30)
            remaining = float(r.headers.get("X-Ratelimit-Remaining", 100))
            reset = float(r.headers.get("X-Ratelimit-Reset", 0))
            if remaining < 2 and reset:
                print(f"  [Reddit] Rate limit nearly used up, waiting {reset:.0f}s")
                time.sleep(reset + 1)
            if r.status_code == 401 and attempt == 0:
                self.token_expires = 0  # token expired or revoked: get a new one
                continue
            if r.status_code == 429 or r.status_code >= 500:
                pause = float(r.headers.get("Retry-After", 0)) or reset or 10 * 2 ** attempt
                print(f"  [Reddit] HTTP {r.status_code}, retrying in {pause:.0f}s")
                time.sleep(pause)
                continue
            return r
        return r

    def subreddit_ok(self, name: str) -> bool:
        r = self.get(f"/r/{name}/about", {})
        if r.status_code != 200:
            return False
        data = r.json().get("data", {})
        return data.get("subreddit_type") in ("public", "restricted") and not data.get("over18", False)

    def search(self, subs: list, query: str, since: float) -> tuple:
        """Posts in the given subreddits matching the query, newest first, back
        to `since`. Returns (posts, capped)."""
        posts, after = [], None
        for _ in range(MAX_PAGES):
            params = {"q": query, "restrict_sr": 1, "sort": "new", "t": "week", "limit": 100, "type": "link"}
            if after:
                params["after"] = after
            r = self.get(f"/r/{'+'.join(subs)}/search", params)
            r.raise_for_status()
            listing = r.json().get("data", {})
            batch = [c["data"] for c in listing.get("children", [])]
            posts += [p for p in batch if p.get("created_utc", 0) >= since]
            after = listing.get("after")
            if not after or (batch and batch[-1].get("created_utc", 0) < since):
                return posts, False
        return posts, True


# ── Queries ───────────────────────────────────────────────────────────────────

def reddit_query(seed: str, city_key: str) -> str:
    """The seed without the city name and filler words: the subreddit already
    says which city, and Reddit only returns posts containing every word."""
    q = seed.lower()
    for w in REDDIT_CITY_WORDS.get(city_key, []):
        q = re.sub(rf"\b{re.escape(w)}\b", " ", q)
    words = [w for w in re.split(r"[\s']+", q) if w and w not in REDDIT_STOPWORDS]
    return " ".join(words)


def seed_rows(city_key: str) -> list:
    """[(domain, seed, reddit query)] for every seed of the city."""
    return [(domain, seed, reddit_query(seed, city_key))
            for domain, seeds in get_seeds(city_key).items() for seed in seeds]


# ── Collect ───────────────────────────────────────────────────────────────────

def summarize(posts: list) -> dict:
    top = max(posts, key=lambda p: (p.get("score", 0), p.get("num_comments", 0)), default=None)
    return {
        "posts": len(posts),
        "upvotes": sum(p.get("score", 0) for p in posts),
        "comments": sum(p.get("num_comments", 0) for p in posts),
        "top_post_title": top.get("title", "") if top else "",
        "top_post_url": f"https://www.reddit.com{top['permalink']}" if top else "",
        "top_post_score": top.get("score", 0) if top else 0,
    }


def fake_posts(query: str) -> list:
    """Stable made-up posts for dry runs (same query, same numbers)."""
    h = int(hashlib.md5(query.encode()).hexdigest(), 16)
    n = h % 6
    return [{"id": f"dry{h % 10**6}_{i}", "subreddit": "dryrun", "title": f"[dry run] {query} #{i + 1}",
             "score": (h >> (i + 3)) % 200, "num_comments": (h >> (i + 11)) % 60,
             "created_utc": time.time(), "permalink": f"/r/dryrun/comments/dry{i}/"} for i in range(n)]


def collect_reddit(city_key: str, client, dry_run: bool = False) -> tuple:
    """Returns (per-term DataFrame, posts DataFrame)."""
    display = CITIES[city_key]["display_name"]
    week = current_week()
    now = datetime.now(timezone.utc)
    since = now.timestamp() - WINDOW_DAYS * 86400
    subs = REDDIT_SUBREDDITS[city_key]
    print(f"\n[Reddit] {display}: searching r/{', r/'.join(subs)}{' (DRY RUN)' if dry_run else ''}")

    if not dry_run:
        ok = []
        for s in subs:
            if client.subreddit_ok(s):
                ok.append(s)
            else:
                print(f"  [Reddit] Skipping r/{s}: not found, private or NSFW")
        subs = ok
        if not subs:
            print(f"  [Reddit] {display}: no usable subreddits, nothing collected")
            return pd.DataFrame(), pd.DataFrame()

    rows, posts_by_id, cache = [], {}, {}
    seeds = seed_rows(city_key)
    for i, (domain, seed, query) in enumerate(seeds, 1):
        if not query:
            continue
        key = search_key(query)  # "Tech Jobs" and "tech jobs" are one search
        if key not in cache:
            if dry_run:
                cache[key] = (fake_posts(query), False)
            else:
                try:
                    cache[key] = client.search(subs, query, since)
                except requests.RequestException as e:
                    print(f"  [Reddit] '{query}' failed: {e}")
                    continue
            if not dry_run and len(cache) % 25 == 0:
                print(f"  [Reddit] {len(cache)} searches done ({i}/{len(seeds)} seeds)")
        posts, capped = cache[key]
        rows.append({"week": week, "collected_at": now.isoformat(), "city": city_key, "domain": domain,
                     "seed": seed, "reddit_query": query, "subreddits": "+".join(subs),
                     **summarize(posts), "capped": capped,
                     "source": "reddit_dry_run" if dry_run else "reddit"})
        for p in posts:
            entry = posts_by_id.setdefault(p["id"], {
                "week": week, "city": city_key, "id": p["id"], "subreddit": p.get("subreddit", ""),
                "title": p.get("title", ""), "score": p.get("score", 0), "num_comments": p.get("num_comments", 0),
                "created_utc": datetime.fromtimestamp(p.get("created_utc", 0), timezone.utc).isoformat(),
                "url": f"https://www.reddit.com{p.get('permalink', '')}", "domains": set(), "seeds": set()})
            entry["domains"].add(domain)
            entry["seeds"].add(seed)

    posts_df = pd.DataFrame(list(posts_by_id.values()))
    if not posts_df.empty:
        for col in ["domains", "seeds"]:
            posts_df[col] = posts_df[col].map(lambda s: ";".join(sorted(s)))
    return pd.DataFrame(rows), posts_df


def save(city_key: str, terms: pd.DataFrame, posts: pd.DataFrame, dry_run: bool = False):
    data_dir = Path("data") / city_key
    data_dir.mkdir(parents=True, exist_ok=True)
    week = current_week()
    suffix = "_dryrun" if dry_run else ""
    terms.to_csv(data_dir / f"reddit_{week}{suffix}.csv", index=False)
    posts.to_csv(data_dir / f"reddit_posts_{week}{suffix}.csv", index=False)
    print(f"[Save] Reddit       → {data_dir}/reddit_{week}{suffix}.csv (+ reddit_posts_{week}{suffix}.csv)")
    if dry_run:
        return  # dry runs never touch the cumulative file
    path = data_dir / "reddit_all.csv"
    if path.exists() and path.stat().st_size > 1:
        terms = pd.concat([pd.read_csv(path), terms]).drop_duplicates(["week", "domain", "seed"], keep="last")
    terms.to_csv(path, index=False)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--city", choices=list(REDDIT_SUBREDDITS), help="One city (default: all)")
    parser.add_argument("--test", action="store_true", help="Dry run: no API calls, made-up numbers")
    args = parser.parse_args()
    cities = [args.city] if args.city else list(REDDIT_SUBREDDITS)

    client = None
    if not args.test:
        creds = credentials()
        if not creds:
            print("[Reddit] Skipping: REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET are not set "
                  "(environment or .env). See README, 'Reddit credentials'.")
            return 0
        client = Reddit(*creds)
        try:
            client.authenticate()
        except Exception as e:
            print(f"[Reddit] Skipping: couldn't log in to the Reddit API ({e}). Check the credentials in .env.")
            return 1

    failed = 0
    for city in cities:
        try:
            terms, posts = collect_reddit(city, client, dry_run=args.test)
        except Exception as e:  # one city failing shouldn't stop the others
            print(f"[Reddit] {CITIES[city]['display_name']} failed: {e}")
            failed += 1
            continue
        if terms.empty:
            continue
        save(city, terms, posts, dry_run=args.test)
        top = terms.drop_duplicates("reddit_query").sort_values(["posts", "comments"], ascending=False).head(5)
        print(f"  {len(terms)} terms, {len(posts)} distinct posts. Most talked about:")
        for r in top.itertuples():
            print(f"    [{r.domain:8}] {r.reddit_query:<32} {r.posts} posts, {r.upvotes} upvotes, {r.comments} comments")
    if client:
        print(f"[Reddit] {client.requests} API requests")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
