"""
Trend lifecycle for each city, from the seed terms in config.py.

The weekly tracker only keeps the last 12 months of Google Trends data
(TRENDS_TIMEFRAME), which is too short to see where a trend sits in its
lifecycle. This script pulls the same seed terms from 2015 to today at monthly
resolution, scores each term's own 12-month rolling shape, and renders an
infographic: the lifecycle curve plus one sparkline per term.

Usage:
    .venv/bin/python lifecycle.py --fetch           # pull long history (slow, resumable)
    .venv/bin/python lifecycle.py                  # chart from the stored pulls
    .venv/bin/python lifecycle.py --city berlin --top 14
"""

import argparse
import time
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

import pandas as pd

from collect import HEADERS, fetch_with_retry, search_key
from config import CITIES, TRENDS_ANCHOR, get_seeds

# ── Fetch ─────────────────────────────────────────────────────────────────────

TIMEFRAME_START = "2015-01-01"
SLEEP_BETWEEN_BATCHES = 5
BATCH_SIZE = 4  # plus the anchor, Trends allows 5 terms per request


def history_path(city_key: str) -> Path:
    return Path("data") / city_key / "lifecycle_history.csv"


def load_history(city_key: str) -> pd.DataFrame:
    path = history_path(city_key)
    if not path.exists():
        return pd.DataFrame()
    return pd.read_csv(path)


def known_levels(city_key: str) -> dict:
    """
    Mean interest relative to the anchor per query from the weekly tracker,
    used only to batch similar-sized terms together (same idea as collect.py).
    """
    path = Path("data") / city_key / "trends_all.csv"
    if not path.exists():
        return {}
    df = pd.read_csv(path)
    if "anchor_score" not in df.columns:
        return {}
    df = df[df["source"] == "google_trends_anchored"]
    if df.empty:
        return {}
    ratio = df["interest_score"] / df["anchor_score"].where(df["anchor_score"] > 0)
    return ratio.groupby(df["query"]).mean().fillna(0).to_dict()


def fetch_history(city_key: str, only: list = None, force: bool = False) -> None:
    """
    Pulls 2015-now monthly Trends for every seed term, appending to disk per batch.
    `only` limits it to those exact queries; with `force` their old rows are
    replaced (small terms batched with big ones lose resolution, so a focused
    refetch gives them a cleaner series).
    """
    from pytrends.request import TrendReq

    city = CITIES[city_key]
    display = city["display_name"]
    timeframe = f"{TIMEFRAME_START} {date.today().isoformat()}"
    path = history_path(city_key)
    path.parent.mkdir(parents=True, exist_ok=True)

    searches = {}
    for domain, queries in get_seeds(city_key).items():
        for q in queries:
            searches.setdefault(search_key(q), []).append((domain, q))

    if only:
        wanted = set(only)
        searches = {k: v for k, v in searches.items() if any(q in wanted for _, q in v)}
        unknown = wanted - {q for v in searches.values() for _, q in v}
        if unknown:
            print(f"  Not a seed in {display}: {sorted(unknown)}")

    if force and only and path.exists():
        kept = load_history(city_key)
        kept = kept[~kept["query"].isin(only)]
        kept.to_csv(path, index=False)
        print(f"  Dropped old rows for {len(only)} refetched searches")

    done = set(load_history(city_key)["query"].unique()) if path.exists() else set()
    level = known_levels(city_key)
    pending = [pairs[0][1] for pairs in searches.values() if pairs[0][1] not in done]
    pending.sort(key=lambda q: -max(level.get(query, 0) for _, query in searches[search_key(q)]))

    print(f"[Lifecycle] {display}: {len(pending)} of {len(searches)} searches left to fetch "
          f"({len(done)} already stored)")

    pytrends = TrendReq(hl=city["hl_primary"], tz=city["tz"], requests_args={"headers": HEADERS})

    for i in range(0, len(pending), BATCH_SIZE):
        batch = pending[i:i + BATCH_SIZE]
        print(f"  [{i + 1}/{len(pending)}] {batch}")
        df = fetch_with_retry(pytrends, pytrends.interest_over_time,
                              batch + [TRENDS_ANCHOR], timeframe, city["geo_trends"])
        if df is None or df.empty:
            print("    No data returned")
            time.sleep(SLEEP_BETWEEN_BATCHES)
            continue

        df = df.drop(columns=["isPartial"], errors="ignore").reset_index()
        rows = []
        for q in batch:
            if q not in df.columns:
                continue
            for _, row in df.iterrows():
                rows.append({
                    "date": row["date"].strftime("%Y-%m-%d"),
                    "city": city_key,
                    "geo": city["geo_trends"],
                    "query": q,
                    "interest": int(row[q]),
                    "anchor": TRENDS_ANCHOR,
                    "anchor_score": int(row[TRENDS_ANCHOR]),
                })
        out = pd.DataFrame(rows)
        out.to_csv(path, mode="a", header=not path.exists(), index=False)
        time.sleep(SLEEP_BETWEEN_BATCHES)

    print(f"[Lifecycle] {display}: done, stored in {path}")


# ── Score ────────────────────────────────────────────────────────────────────

MIN_PEAK = 2.0          # at some point at least this % of the anchor's interest
MIN_ACTIVE_MONTHS = 12  # a full year of real interest; young AI terms have little more


def score_terms(city_key: str) -> pd.DataFrame:
    """
    One row per query: 12-month rolling interest, its peak, where the last 12
    months sit against that peak, and the change against the 12 months before.

    The shape metrics (peak, % of peak, growth) use the term's own raw series.
    Within one Trends request every term is scaled by the same constant, so a
    term's shape over time is exact, while the anchor only says how big it is
    relative to other batches (used for ranking). Dividing by the anchor would
    make every term look past-peak just because Duolingo grew since 2015.
    """
    df = load_history(city_key)
    if df.empty:
        return pd.DataFrame()

    df["date"] = pd.to_datetime(df["date"])
    df["rel"] = df["interest"] / df["anchor_score"].where(df["anchor_score"] > 0) * 100
    index = pd.date_range(df["date"].min(), df["date"].max(), freq="MS")
    # The last month is month-to-date (Trends marks it partial): drop it.
    if index[-1] == pd.Timestamp(date.today()).to_period("M").to_timestamp():
        index = index[:-1]

    raw = df.pivot_table(index="date", columns="query", values="interest", aggfunc="mean")
    rel = df.pivot_table(index="date", columns="query", values="rel", aggfunc="mean")
    raw, rel = raw.sort_index().reindex(index), rel.sort_index().reindex(index)

    rows = []
    for query in raw.columns:
        s = raw[query].ffill()
        if s.notna().sum() < 12 or rel[query].max() < MIN_PEAK:
            continue
        rolling = s.rolling(12, min_periods=6).mean().dropna()
        if rolling.empty or rolling.max() < 1 or (s > 0).sum() < MIN_ACTIVE_MONTHS:
            continue
        peak = rolling.max()
        last12 = rolling.iloc[-12:].mean()
        prev12 = rolling.iloc[-24:-12].mean()
        rows.append({
            "query": query,
            "series": s,
            "rolling": rolling,
            "peak": peak,
            "peak_date": rolling.idxmax(),
            "last12": last12,
            "pct_peak": last12 / peak if peak else 0,
            "growth": last12 / prev12 - 1 if prev12 else float("nan"),
            "level": rel[query].iloc[-12:].mean(),  # current size vs the anchor, for ranking
        })
    return pd.DataFrame(rows)


MIN_CHART_PEAK = 8.0   # to appear on the chart, at least 8% of its batch's biggest term


def select_terms(terms: pd.DataFrame, top: int = 14) -> pd.DataFrame:
    """
    Spread the picks across the lifecycle instead of taking the biggest terms
    overall (which is all past-peak culture in Berlin and all AI in New York).
    Quotas by stage, ranked by current size, shortfalls filled from the rest.
    """
    terms = terms[terms["peak"] >= MIN_CHART_PEAK].copy()
    terms["stage"] = terms.apply(stage_of, axis=1)
    quotas = {"growing": 0.42, "peak": 0.21, "past": 0.37}
    picked = []
    for stage, share in quotas.items():
        n = max(1, round(top * share))
        picked.append(terms[terms["stage"] == stage].nlargest(n, "level"))
    out = pd.concat(picked).drop_duplicates(subset="query")
    if len(out) < top:
        rest = terms[~terms["query"].isin(out["query"])].nlargest(top - len(out), "level")
        out = pd.concat([out, rest])
    return out.nlargest(top, "level")


def stage_of(row) -> str:
    """Where the term sits: at its high, rising, or on the way down."""
    if row["pct_peak"] >= 0.85:
        return "peak"
    if row["pct_peak"] >= 0.4 and row["growth"] == row["growth"] and row["growth"] > 0.05:
        return "growing"
    return "past"


# ── Chart ────────────────────────────────────────────────────────────────────

W = 1600
MARGIN = 90
INK = "#161616"
GRAY = "#66615C"
LIGHT_GRAY = "#D8D3CC"
BG = "#F7F3EE"
LAVENDER = "#E9E4F6"
PEACH = "#F9E3D7"
NEUTRAL = "#F1EDE7"
VIOLET = "#3D22D8"
ORANGE = "#F0501E"
FONT = "Helvetica Neue, Helvetica, Arial, sans-serif"
STAGE_COLOR = {"growing": VIOLET, "peak": INK, "past": ORANGE}
STAGE_LABEL = {"growing": "Still growing", "peak": "At their peak", "past": "Past their peak"}


def text_width(s: str, size: float, bold: bool = False) -> float:
    return len(s) * size * (0.56 if bold else 0.52)


def wrap(s: str, size: float, max_w: float, bold: bool = False) -> list:
    words, lines, line = s.split(), [], ""
    for word in words:
        trial = f"{line} {word}".strip()
        if line and text_width(trial, size, bold) > max_w:
            lines.append(line)
            line = word
        else:
            line = trial
    if line:
        lines.append(line)
    return lines


def txt(x, y, s, size, weight=400, fill=INK, anchor="start", extra=""):
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-family="{FONT}" font-size="{size}" '
            f'font-weight="{weight}" fill="{fill}" text-anchor="{anchor}"{extra}>{escape(s)}</text>')


def shape(t: float, peak: float = 0.38) -> float:
    """Bell shape of the decorative lifecycle curve: fast rise, long tail."""
    if t <= peak:
        s = t / peak
        return s * s * (3 - 2 * s)
    u = (t - peak) / (1 - peak)
    return (1 - u) ** 1.7


def month_label(d) -> str:
    return d.strftime("%b %Y")


def metric_line(row) -> str:
    if row["stage"] == "growing" and row["growth"] == row["growth"]:
        return f"up {row['growth'] * 100:.0f}%"
    if row["stage"] == "peak":
        return "at its high" if row["pct_peak"] >= 0.97 else f"{row['pct_peak'] * 100:.0f}% of peak"
    return f"{row['pct_peak'] * 100:.0f}% of peak"


def status_line(row) -> str:
    if row["stage"] == "growing":
        return f"Up {row['growth'] * 100:.0f}% on a year ago"
    if row["stage"] == "peak":
        return "At its high" if row["pct_peak"] >= 0.97 else f"Near its high ({row['pct_peak'] * 100:.0f}%)"
    return f"{row['pct_peak'] * 100:.0f}% of peak"


def place_on_curve(rows: pd.DataFrame) -> pd.DataFrame:
    """Rank-based spot on the curve per stage, so dots don't bunch up."""
    rows = rows.copy()
    rows["stage"] = rows.apply(stage_of, axis=1)
    rows["t"] = 0.0
    groups = [
        ("growing", 0.10, 0.27, "growth"),
        ("peak", 0.33, 0.45, "pct_peak"),
    ]
    for stage, lo, hi, key in groups:
        idx = rows[rows["stage"] == stage].sort_values(key).index
        n = len(idx)
        for i, ix in enumerate(idx):
            frac = i / (n - 1) if n > 1 else 0.5
            rows.loc[ix, "t"] = lo + (hi - lo) * frac
    # Past peak: closer to the peak means a higher share of it, so further left.
    past = rows[rows["stage"] == "past"].sort_values("pct_peak", ascending=False).index
    n = len(past)
    for i, ix in enumerate(past):
        frac = i / (n - 1) if n > 1 else 0.5
        rows.loc[ix, "t"] = 0.52 + 0.40 * frac
    return rows.sort_values("t")


def lifecycle_panel(rows: pd.DataFrame, x: float, y: float, w: float, h: float) -> list:
    parts = []
    base_y = y + h - 70
    top_y = y + 30
    height = base_y - top_y

    def pos(t):
        return x + t * w, base_y - shape(t) * height

    # Stage bands behind the curve.
    b1, b2 = 0.32, 0.52
    parts.append(f'<rect x="{x:.0f}" y="{y:.0f}" width="{w * b1:.0f}" height="{h:.0f}" fill="{LAVENDER}"/>')
    parts.append(f'<rect x="{x + w * b1:.0f}" y="{y:.0f}" width="{w * (b2 - b1):.0f}" height="{h:.0f}" fill="{NEUTRAL}"/>')
    parts.append(f'<rect x="{x + w * b2:.0f}" y="{y:.0f}" width="{w * (1 - b2):.0f}" height="{h:.0f}" fill="{PEACH}"/>')

    # The curve.
    path = " ".join(f"{'M' if i == 0 else 'L'}{pos(i / 200)[0]:.1f},{pos(i / 200)[1]:.1f}"
                    for i in range(201))
    parts.append(f'<path d="{path}" fill="none" stroke="{INK}" stroke-width="5" stroke-linejoin="round"/>')

    # Dots and labels.
    blocks = {"left": [], "right": []}
    dots = []
    for rank, (_, row) in enumerate(rows.iterrows()):
        dx, dy = pos(row["t"])
        color = STAGE_COLOR[row["stage"]]
        side = "left" if row["t"] < 0.45 else "right"
        if row["stage"] == "peak":
            side = "left" if rank % 2 == 0 else "right"
        name_size, sub_size = 34, 28
        lines = wrap(row["query"], name_size, 360, bold=True)[:2]
        block_h = len(lines) * 40 + 34
        blocks[side].append({"center": dy, "h": block_h, "x": dx, "lines": lines,
                             "sub": metric_line(row), "color": color})
        dots.append((dx, dy, color))

    for side, items in blocks.items():
        items.sort(key=lambda b: b["center"])
        last = top_y - 40
        for b in items:
            top = b["center"] - b["h"] / 2
            if top < last + 24:
                top = last + 24
            b["top"] = top
            last = top + b["h"]
        # If the stack ran past the panel, shift the whole side up.
        overflow = last - (base_y + 10)
        if overflow > 0:
            for b in items:
                b["top"] -= overflow

    for side, items in blocks.items():
        for b in items:
            anchor = "end" if side == "left" else "start"
            lx = b["x"] - 30 if side == "left" else b["x"] + 30
            ty = b["top"] + 30
            for line in b["lines"]:
                parts.append(txt(lx, ty, line, 34, 700, INK, anchor))
                ty += 40
            parts.append(txt(lx, ty, b["sub"], 28, 400, GRAY, anchor))

    for dx, dy, color in dots:
        parts.append(f'<circle cx="{dx:.1f}" cy="{dy:.1f}" r="13" fill="{color}" stroke="{BG}" stroke-width="4"/>')

    # Band labels under the curve.
    ly = y + h - 24
    parts.append(txt(x, ly, STAGE_LABEL["growing"], 34, 700, VIOLET))
    parts.append(txt(x + w * (b1 + b2) / 2, ly, STAGE_LABEL["peak"], 34, 700, INK, "middle"))
    parts.append(txt(x + w, ly, STAGE_LABEL["past"], 34, 700, ORANGE, "end"))
    return parts


def sparkline(values, x, y, w, h, color, top=None) -> list:
    values = list(values)
    vals = [v for v in values if v == v]
    if not vals:
        return []
    top = top or max(vals)
    n = len(values)
    pts = []
    for i, v in enumerate(values):
        if v != v:  # NaN before the term existed
            continue
        px = x + w * i / (n - 1)
        py = y + h - (v / top) * h
        pts.append((px, py))
    if not pts:
        return []
    d = " ".join(f"{'M' if i == 0 else 'L'}{px:.1f},{py:.1f}" for i, (px, py) in enumerate(pts))
    ex, ey = pts[-1]
    return [
        f'<line x1="{x:.0f}" y1="{y + h:.0f}" x2="{x + w:.0f}" y2="{y + h:.0f}" stroke="{LIGHT_GRAY}" stroke-width="2"/>',
        f'<path d="{d}" fill="none" stroke="{color}" stroke-width="4" stroke-linejoin="round" stroke-linecap="round"/>',
        f'<circle cx="{ex:.1f}" cy="{ey:.1f}" r="8" fill="{color}"/>',
    ]


def small_multiple(row, x, y, w, h) -> list:
    parts = []
    color = STAGE_COLOR[row["stage"]]
    ty = y + 30
    for line in wrap(row["query"], 30, w, bold=True)[:2]:
        parts.append(txt(x, ty, line, 30, 700, INK))
        ty += 36
    parts.append(txt(x, ty, status_line(row), 27, 400, color))
    sy = ty + 24
    sh = h - (sy - y) - 56
    parts.extend(sparkline(list(row["rolling"]), x, sy, w, sh, color))
    if row["pct_peak"] >= 0.97:
        caption = "Highest: now"
    else:
        caption = f"Highest: 12 months to {month_label(row['peak_date'])}"
    parts.append(txt(x, y + h - 10, caption, 23, 400, GRAY))
    return parts


def render(city_key: str, rows: pd.DataFrame) -> str:
    display = CITIES[city_key]["display_name"]
    geo = CITIES[city_key]["geo_trends"]
    period = f"2015 to {month_label(rows['series'].iloc[0].index[-1])}"
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" viewBox="0 0 {W} {{H}}" font-family="{FONT}">',
             f'<rect x="0" y="0" width="{W}" height="{{H}}" fill="{BG}"/>']

    y = 110
    title = f"Where {display} search trends are in their lifecycle"
    for line in wrap(title, 92, W - 2 * MARGIN, bold=True):
        parts.append(txt(MARGIN, y, line, 92, 800))
        y += 104
    y += 10
    parts.append(txt(MARGIN, y, f"Based on Google searches in {display}, {period}", 40, 400, GRAY))
    y += 60

    panel_h = 720
    parts.extend(lifecycle_panel(rows, MARGIN, y, W - 2 * MARGIN, panel_h))
    y += panel_h + 110

    parts.append(txt(MARGIN, y, "The search data behind it", 76, 800))
    y += 70
    parts.append(txt(MARGIN, y, f"{display} Google searches for each trend, {period}", 36, 400, GRAY))
    y += 60

    cols, gap, row_h = 4, 40, 330
    cell_w = (W - 2 * MARGIN - gap * (cols - 1)) / cols
    for i, (_, row) in enumerate(rows.iterrows()):
        cx = MARGIN + (i % cols) * (cell_w + gap)
        cy = y + (i // cols) * row_h
        parts.extend(small_multiple(row, cx, cy, cell_w, row_h - 40))

    y += ((len(rows) - 1) // cols + 1) * row_h + 40

    note = (f"Each line is a rolling 12-month average of Google searches for that term, scaled "
            f"so its own best 12 months = 100. Terms are chosen by current interest relative to "
            f"a fixed anchor term. Growing: searches in the last 12 months vs the 12 months "
            f"before. Past their peak: last 12 months as a % of that trend's best 12 months "
            f"since 2015. Source: Google Trends, {display} ({geo}), January 2015 to "
            f"{month_label(rows['series'].iloc[0].index[-1])}.")
    for line in wrap(note, 24, W - 2 * MARGIN):
        parts.append(txt(MARGIN, y, line, 24, 400, GRAY))
        y += 32

    height = int(y + 40)
    parts[0] = parts[0].replace("{H}", str(height))
    parts[1] = parts[1].replace("{H}", str(height))
    parts.append("</svg>")
    return "\n".join(parts)


# ── Compare ────────────────────────────────────────────────────────────────

# The agreed shortlist (2026-12-15): (label, Berlin query, New York query).
# Edit here to change what the comparison chart shows.
COMPARE_ROWS = [
    ("Claude Code", "Claude Code", "Claude Code"),
    ("AI agent", "AI agent", "AI agent"),
    ("AI safety", "AI safety", "AI safety"),
    ("world model", "world model", "world model"),
    ("agentic AI", "agentic AI", "agentic AI"),
    ("quantum computing", "quantum computing", "quantum computing"),
    ("EU AI Act", "EU AI Act", "EU AI Act"),
    ("humanoid robot", "humanoid robot", "humanoid robot"),
    ("startups", "Berlin startups", "New York startups"),
    ("fintech", "Berlin fintech", "New York fintech"),
    ("VC", "VC Berlin", "VC firms New York"),
]


def show_level(v: float) -> str:
    return f"{v:.0f}" if v >= 10 else f"{v:.1f}"


def render_compare(city_a: str, city_b: str) -> str:
    """One row per concept: both cities' 12-month rolling lines on a shared scale."""
    scores = {c: score_terms(c).set_index("query") for c in (city_a, city_b)}
    rows = []
    for label, qa, qb in COMPARE_ROWS:
        ra = scores[city_a].loc[qa] if qa in scores[city_a].index else None
        rb = scores[city_b].loc[qb] if qb in scores[city_b].index else None
        rows.append((label, ra, rb))

    display = {city_a: CITIES[city_a]["display_name"], city_b: CITIES[city_b]["display_name"]}
    color = {city_a: VIOLET, city_b: ORANGE}
    last_month = max(s["rolling"].index[-1] for _, ra, rb in rows for s in (ra, rb) if s is not None)

    leads_a = sum(1 for _, ra, rb in rows if ra is not None and rb is not None and ra["level"] > rb["level"])
    leads_b = sum(1 for _, ra, rb in rows if ra is not None and rb is not None and rb["level"] > ra["level"])

    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" viewBox="0 0 {W} {{H}}" font-family="{FONT}">',
             f'<rect x="0" y="0" width="{W}" height="{{H}}" fill="{BG}"/>']

    y = 110
    for line in wrap(f"{display[city_a]} vs {display[city_b]}: the AI and startup search wave",
                     88, W - 2 * MARGIN, bold=True):
        parts.append(txt(MARGIN, y, line, 88, 800))
        y += 100
    y += 14
    parts.append(txt(MARGIN, y, f"Google searches in each city, 2015 to {month_label(last_month)}. "
                                f"Berlin is violet, New York is orange.", 38, 400, GRAY))
    y += 56
    parts.append(txt(MARGIN, y,
                     f"{display[city_b]} runs hotter on {leads_b} of {leads_a + leads_b} concepts, "
                     f"{display[city_a]} on {leads_a}.", 38, 700, INK))
    y += 70

    name_w, block_w, block_x = 380, 460, [520, 1040]
    row_h = 220
    for label, ra, rb in rows:
        top = y
        for line_i, line in enumerate(wrap(label, 40, name_w, bold=True)[:2]):
            parts.append(txt(MARGIN, top + 86 + line_i * 48, line, 40, 700, INK))

        pair_top = None
        for city_key, r, bx in ((city_a, ra, block_x[0]), (city_b, rb, block_x[1])):
            parts.append(txt(bx, top + 32, display[city_key].upper(), 22, 700, GRAY, extra=' letter-spacing="2"'))
            if r is None:
                parts.append(txt(bx, top + 82, "no data", 40, 700, LIGHT_GRAY))
                continue
            parts.append(txt(bx, top + 82, show_level(r["level"]), 46, 800, color[city_key]))
            if pair_top is None or r["rolling"].max() > pair_top:
                pair_top = r["rolling"].max()

        for city_key, r, bx in ((city_a, ra, block_x[0]), (city_b, rb, block_x[1])):
            if r is None:
                continue
            parts.extend(sparkline(list(r["rolling"]), bx, top + 100, block_w, 80, color[city_key], top=pair_top))
            parts.append(txt(bx + block_w, top + 208, f"{r['pct_peak'] * 100:.0f}% of its peak",
                             22, 400, GRAY, anchor="end"))

        parts.append(f'<line x1="{MARGIN}" y1="{top + row_h - 6}" x2="{W - MARGIN}" y2="{top + row_h - 6}" stroke="{LIGHT_GRAY}" stroke-width="1.5"/>')
        y += row_h

    y += 60
    note = ("How to read: the two lines in a row share one scale (the bigger city's peak = 100), so "
            "their heights compare directly. The number is average interest over the last 12 "
            "months, with the same fixed anchor term set to 100 in each city. Year-over-year "
            "changes are left out on purpose: most of these terms barely existed a year ago, so "
            "the % is mostly a base effect. Source: Google Trends, "
            f"{display[city_a]} ({CITIES[city_a]['geo_trends']}) and {display[city_b]} "
            f"({CITIES[city_b]['geo_trends']}), January 2015 to {month_label(last_month)}.")
    for line in wrap(note, 24, W - 2 * MARGIN):
        parts.append(txt(MARGIN, y, line, 24, 400, GRAY))
        y += 32

    height = int(y + 40)
    parts[0] = parts[0].replace("{H}", str(height))
    parts[1] = parts[1].replace("{H}", str(height))
    parts.append("</svg>")
    return "\n".join(parts)


def svg_to_png(svg_path: Path, png_path: Path, width: int, height: int, scale: int = 2) -> None:
    import subprocess
    chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    subprocess.run([chrome, "--headless", "--disable-gpu", "--hide-scrollbars",
                    f"--window-size={width},{height}", f"--force-device-scale-factor={scale}",
                    f"--screenshot={png_path}", svg_path.resolve().as_uri()],
                   check=True, capture_output=True)


# ── Main ─────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="Trend lifecycle infographic per city")
    parser.add_argument("--city", choices=list(CITIES) + ["all"], default="all")
    parser.add_argument("--fetch", action="store_true", help="pull long history (slow, resumable)")
    parser.add_argument("--only", help="comma-separated queries to fetch, instead of every seed")
    parser.add_argument("--force", action="store_true", help="refetch --only queries and replace their rows")
    parser.add_argument("--top", type=int, default=14, help="terms on the chart")
    parser.add_argument("--compare", help="two cities, e.g. berlin,new_york: render them side by side")
    args = parser.parse_args()

    cities = list(CITIES) if args.city == "all" else [args.city]
    only = [q.strip() for q in args.only.split(",")] if args.only else None
    if args.compare:
        a, b = [c.strip() for c in args.compare.split(",")]
        svg = render_compare(a, b)
        out_dir = Path("reports")
        out_dir.mkdir(exist_ok=True)
        svg_path = out_dir / f"compare_{a}_{b}.svg"
        png_path = out_dir / f"compare_{a}_{b}.png"
        svg_path.write_text(svg)
        height = int(svg.split('viewBox="0 0 ' + str(W) + ' ')[1].split('"')[0])
        svg_to_png(svg_path, png_path, W, height)
        print(f"[Compare] {a} vs {b}: {len(COMPARE_ROWS)} rows -> {png_path}")
        return
    for city_key in cities:
        if args.fetch:
            fetch_history(city_key, only=only, force=args.force)
            continue
        terms = score_terms(city_key)
        if terms.empty:
            print(f"{city_key}: no long history yet, run with --fetch first")
            continue
        rows = place_on_curve(select_terms(terms, args.top))
        svg = render(city_key, rows)
        out_dir = Path("reports")
        out_dir.mkdir(exist_ok=True)
        svg_path = out_dir / f"lifecycle_{city_key}.svg"
        png_path = out_dir / f"lifecycle_{city_key}.png"
        svg_path.write_text(svg)
        height = int(svg.split('viewBox="0 0 ' + str(W) + ' ')[1].split('"')[0])
        svg_to_png(svg_path, png_path, W, height)
        print(f"[Lifecycle] {city_key}: {len(rows)} terms -> {png_path}")


if __name__ == "__main__":
    main()
