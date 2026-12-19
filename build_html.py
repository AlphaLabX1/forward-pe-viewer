"""Generate the self-contained dashboard: forward + trailing P/E (with lens
toggle), plus a Fear & Greed gauge and an F&G / SPX dual-axis chart."""

from __future__ import annotations

import csv
import json
import statistics
from datetime import date, datetime, timedelta
from html import escape as html_escape
from pathlib import Path
from typing import TypedDict

from fetch import (
    AAII_ALLOCATION_CSV,
    AAII_SENTIMENT_CSV,
    BREADTH_CSV,
    CFTC_ES_CSV,
    CFTC_NQ_CSV,
    DATA_DIR as DATA,
    FEAR_GREED_CSV,
    NDX_BREADTH_CSV,
    QQQ_PE_CSV,
    QQQ_PRICE_CSV,
    QQEW_PRICE_CSV,
    RSP_PRICE_CSV,
    SERIES,
    SP500_AD_CSV,
    SPX_PRICE_CSV,
    US10Y_CSV,
    VIX_CSV,
    VIX3M_CSV,
    VIX9D_CSV,
    VIX6M_CSV,
    VX_SETTLE_CSV,
    UVXY_PRICE_CSV,
    load_status,
    pe_csv,
    read_rows,
)
from vix_signals import load_uvxy, load_vx, u1_replay, v2_replay

ROOT = Path(__file__).parent

# Forward P/E starts in 2003, so no price view reaches back further.
PRICE_VIEW_FROM = "2003-01-01"

SECTOR_COLORS = {
    20052: "#E9E3D4",  # S&P 500 - ivory (benchmark, reads white on dark)
    20517: "#3B6FB0",  # Information Technology - slate blue
    20518: "#5AA5C4",  # Communication Services - sky
    20519: "#4E7C59",  # Consumer Discretionary - moss
    20520: "#6E9A46",  # Financials - lime olive
    20521: "#CBA02B",  # Industrials - gold
    20522: "#3A5878",  # Utilities - steel
    20523: "#A6392B",  # Energy - rust
    20524: "#7A5AA6",  # Real Estate - violet
    20525: "#9A6A38",  # Materials - bronze
    20526: "#C77D3B",  # Consumer Staples - amber
    20527: "#3E8A86",  # Health Care - teal
}

SECTOR_INFO = {
    20052: {
        "def": "Market-cap weighted index of 500 leading U.S. large-caps across all sectors.",
        "holdings": [("NVDA", "NVIDIA"), ("AAPL", "Apple"), ("MSFT", "Microsoft"), ("GOOGL", "Alphabet"), ("AMZN", "Amazon")],
    },
    20517: {
        "def": "Software, hardware, semiconductors, and IT services.",
        "holdings": [("AAPL", "Apple"), ("MSFT", "Microsoft"), ("NVDA", "NVIDIA"), ("AVGO", "Broadcom"), ("ORCL", "Oracle")],
    },
    20518: {
        "def": "Interactive media, entertainment, and telecom services.",
        "holdings": [("GOOGL", "Alphabet"), ("META", "Meta"), ("NFLX", "Netflix"), ("VZ", "Verizon"), ("DIS", "Disney")],
    },
    20519: {
        "def": "Autos, retail, apparel, hotels & leisure — cyclically sensitive.",
        "holdings": [("AMZN", "Amazon"), ("TSLA", "Tesla"), ("HD", "Home Depot"), ("MCD", "McDonald's"), ("BKNG", "Booking")],
    },
    20520: {
        "def": "Banks, insurance, capital markets, diversified financials.",
        "holdings": [("BRK.B", "Berkshire Hathaway"), ("JPM", "JPMorgan Chase"), ("V", "Visa"), ("MA", "Mastercard"), ("BAC", "Bank of America")],
    },
    20521: {
        "def": "Aerospace & defense, machinery, transports, professional services.",
        "holdings": [("GE", "GE Aerospace"), ("RTX", "RTX"), ("CAT", "Caterpillar"), ("HON", "Honeywell"), ("UBER", "Uber")],
    },
    20522: {
        "def": "Electric, gas, water, and multi-utilities. Rate-sensitive defensives.",
        "holdings": [("NEE", "NextEra Energy"), ("SO", "Southern Co."), ("DUK", "Duke Energy"), ("CEG", "Constellation"), ("AEP", "American Electric")],
    },
    20523: {
        "def": "Oil & gas exploration, production, refining, and equipment.",
        "holdings": [("XOM", "ExxonMobil"), ("CVX", "Chevron"), ("COP", "ConocoPhillips"), ("EOG", "EOG Resources"), ("SLB", "Schlumberger")],
    },
    20524: {
        "def": "Equity REITs and real-estate management & development.",
        "holdings": [("PLD", "Prologis"), ("AMT", "American Tower"), ("WELL", "Welltower"), ("EQIX", "Equinix"), ("SPG", "Simon Property")],
    },
    20525: {
        "def": "Chemicals, metals & mining, construction materials, paper & forest.",
        "holdings": [("LIN", "Linde"), ("SHW", "Sherwin-Williams"), ("ECL", "Ecolab"), ("APD", "Air Products"), ("NEM", "Newmont")],
    },
    20526: {
        "def": "Food, beverage, household & personal-care — defensive staples.",
        "holdings": [("WMT", "Walmart"), ("COST", "Costco"), ("PG", "Procter & Gamble"), ("KO", "Coca-Cola"), ("PEP", "PepsiCo")],
    },
    20527: {
        "def": "Pharmaceuticals, biotech, medical devices, and health services.",
        "holdings": [("LLY", "Eli Lilly"), ("UNH", "UnitedHealth"), ("JNJ", "Johnson & Johnson"), ("MRK", "Merck"), ("ABBV", "AbbVie")],
    },
}

SECTOR_TICKERS = {
    20052: "SPX",
    20517: "IT",
    20518: "COMM",
    20519: "DISC",
    20520: "FIN",
    20521: "IND",
    20522: "UTIL",
    20523: "EGY",
    20524: "RE",
    20525: "MAT",
    20526: "STPL",
    20527: "HLTH",
}


def compute_5y(points):
    latest_date_str, current = points[-1]
    latest = date.fromisoformat(latest_date_str)
    cutoff = (latest - timedelta(days=365 * 5)).isoformat()
    window = [(d, v) for d, v in points if v is not None and d >= cutoff]
    # Same rule as computePctSeries in the page: under a year of history is
    # too little to rank against.
    if not window or (latest - date.fromisoformat(window[0][0])).days < 365:
        return None
    window_vals = [v for _, v in window]
    lower = sum(1 for v in window_vals if v <= current)
    return {
        "rank": lower / len(window_vals) * 100,
        "current": current,
        "min": min(window_vals),
        "median": statistics.median(window_vals),
        "max": max(window_vals),
        "n": len(window_vals),
    }


def pct_asof(points, asof: date):
    """5y percentile rank of the series as it stood on `asof` (using only
    points dated on or before it), or None if no data reaches back that far."""
    asof_str = asof.isoformat()
    for i in range(len(points) - 1, -1, -1):
        if points[i][0] <= asof_str:
            five = compute_5y(points[: i + 1])
            return five["rank"] if five else None
    return None


def assign_rows(rows_asc, row_count=4, min_gap=7.0):
    last = [-999.0] * row_count
    out = []
    for r in rows_asc:
        placed = None
        for ri in range(row_count):
            if r["rank_5y"] - last[ri] >= min_gap:
                placed = ri
                break
        if placed is None:
            placed = min(range(row_count), key=lambda i: last[i])
        last[placed] = r["rank_5y"]
        out.append({**r, "_row": placed})
    return out


def _holdings_html(sid):
    info = SECTOR_INFO.get(sid, {})
    items = "".join(
        f'<li><span class="tip-tk">{tk}</span><span class="tip-nm">{nm}</span></li>'
        for tk, nm in info.get("holdings", [])
    )
    return info.get("def", ""), items


def render_strip(rows_with_row):
    parts = []
    for r in rows_with_row:
        pct = r["rank_5y"]
        definition, holdings_html = _holdings_html(r["id"])
        parts.append(
            f'<div class="pin pin-row-{r["_row"]}" style="left:{pct:.2f}%" '
            f'data-id="{r["id"]}" data-rank="{pct:.0f}">'
            f'<span class="pin-dot" style="background:{r["color"]};color:{r["color"]}"></span>'
            f'<span class="pin-label">{r["ticker"]}'
            f'<span class="pin-pct">{pct:.0f}</span></span>'
            f'<div class="pin-tip">'
            f'<div class="pin-tip-name">{r["name"]}</div>'
            f'<div class="pin-tip-def">{definition}</div>'
            f'<div class="pin-tip-label">Largest constituents</div>'
            f'<ul class="tip-holdings">{holdings_html}</ul>'
            f'</div>'
            f'</div>'
        )
    return "\n".join(parts)


def render_table(rows, growth=None):
    growth = growth or {}
    parts = []
    for i, r in enumerate(rows, 1):
        pct = r["rank_5y"]
        heat = "hot" if pct >= 85 else "cold" if pct <= 45 else "mid"
        index_cls = " is-index" if r["isIndex"] else ""
        definition, holdings_html = _holdings_html(r["id"])
        g = growth.get(r["id"])
        if g is None:
            growth_html = '<span class="grw mono na">–</span>'
        else:
            g_cls = "pos" if g > 0.005 else "neg" if g < -0.005 else "na"
            growth_html = (
                f'<span class="grw mono {g_cls}" title="Trailing P/E ÷ forward P/E − 1: '
                f'the next-12-month earnings growth analyst estimates imply">{g:+.0%}</span>'
            )
        parts.append(f'''
<li class="row heat-{heat}{index_cls}" data-id="{r["id"]}">
  <span class="rank-num">{i:02d}</span>
  <span class="name-col">
    <span class="swatch" style="background:{r["color"]}"></span>
    <span class="name">{r["name"]}</span>
    <span class="ticker">{r["ticker"]}</span>
  </span>
  <span class="val mono">{r["latest"]:.2f}</span>
  {growth_html}
  <span class="bar-col">
    <span class="bar">
      <span class="bar-fill" style="width:{pct:.2f}%"></span>
      <span class="bar-marker" style="left:{pct:.2f}%"></span>
    </span>
  </span>
  <span class="pct mono">{pct:.0f}</span>
  <span class="range-col mono">
    <span>{r["min_5y"]:.1f}</span><span class="sep">–</span><span>{r["max_5y"]:.1f}</span>
  </span>
  <div class="tip">
    <div class="tip-def">{definition}</div>
    <div class="tip-label">Largest constituents</div>
    <ul class="tip-holdings">{holdings_html}</ul>
  </div>
</li>'''.strip())
    return "\n".join(parts)


def render_movers(rows):
    """Sector rows sorted by 1-week percentile move, richer-drifting first,
    with a diverging bar centered on zero."""
    usable = [r for r in rows if r.get("d1w") is not None]
    if not usable:
        return ""
    usable = sorted(usable, key=lambda r: -r["d1w"])
    scale = max(max(abs(r["d1w"]) for r in usable), 1.0)
    parts = []
    for r in usable:
        d1w, d1m = r["d1w"], r["d1m"]
        cls = "up" if d1w > 0.5 else "dn" if d1w < -0.5 else "flat"
        width = abs(d1w) / scale * 50
        anchor = "left:50%" if d1w >= 0 else "right:50%"
        bar_cls = "up" if d1w >= 0 else "dn"
        d1m_html = (
            f'<span class="mv-d mv-d1m mono {"up" if d1m > 0.5 else "dn" if d1m < -0.5 else "flat"}">{d1m:+.0f}</span>'
            if d1m is not None else '<span class="mv-d mv-d1m mono flat">–</span>'
        )
        parts.append(
            f'<li class="mv-row" data-id="{r["id"]}">'
            f'<span class="name-col">'
            f'<span class="swatch" style="background:{r["color"]}"></span>'
            f'<span class="name">{r["name"]}</span>'
            f'<span class="ticker">{r["ticker"]}</span>'
            f'</span>'
            f'<span class="mv-now mono">{r["rank_5y"]:.0f}</span>'
            f'<span class="mv-bar"><span class="mv-fill {bar_cls}" style="{anchor};width:{width:.1f}%"></span></span>'
            f'<span class="mv-d mono {cls}">{d1w:+.0f}</span>'
            f'{d1m_html}'
            f'</li>'
        )
    return "\n".join(parts)


def _load_csv_points(path: Path) -> list[tuple[str, float]]:
    out: list[tuple[str, float]] = []
    if not path.exists():
        return out
    with path.open() as f:
        r = csv.reader(f)
        next(r, None)  # header
        for row in r:
            if len(row) < 2 or not row[1]:
                continue
            try:
                out.append((row[0], float(row[1])))
            except ValueError:
                continue
    return out


def load_breadth_rows(path: Path) -> list[tuple[str, float | None, float | None]]:
    """(date, % above 50-day, % above 200-day), unrounded."""
    if not path.exists():
        return []
    with path.open() as f:
        r = csv.reader(f)
        next(r, None)
        num = lambda c: float(c) if c else None
        return [(d, num(b50), num(b200)) for d, b50, b200 in r]


def breadth_series(rows) -> dict[str, list[list]]:
    return {
        key: [[d, round(v[i], 1)] for d, *v in rows if v[i] is not None]
        for i, key in enumerate(("ma50", "ma200"))
    }


def ratio_series(equal_weight, cap_weight) -> list[list]:
    """Daily price ratio on dates present in both inputs."""
    cap = {d: float(v) for d, v in cap_weight}
    return [[d, float(v) / cap[d]] for d, v in equal_weight if d in cap and cap[d]]


def vix_episodes(points) -> list[dict]:
    episodes = []
    current = None
    for day, ratio in points:
        if ratio > 1:
            if current is None:
                current = {"start": day, "end": day, "sessions": 0, "exit": None}
                episodes.append(current)
            current["end"] = day
            current["sessions"] += 1
        elif current is not None:
            if current["sessions"] >= 3:
                current["exit"] = day
            current = None
    return episodes


def vix_return_stats(ratios, episodes, spy_points) -> list[dict]:
    spy = sorted(spy_points)
    positions = {d: i for i, (d, _) in enumerate(spy)}
    exits = {e["exit"] for e in episodes if e["exit"]}
    groups = {key: [] for key in ("all", "contango", "backwardation", "exits", "below", "above")}
    for day, ratio in ratios:
        i = positions.get(day)
        if i is None:
            continue
        close = spy[i][1]
        returns = {h: (spy[i + h][1] / close - 1) * 100 if i + h < len(spy) else None
                   for h in (21, 63)}
        groups["all"].append(returns)
        groups["backwardation" if ratio > 1 else "contango"].append(returns)
        if day in exits:
            groups["exits"].append(returns)
            if i >= 199:
                average = statistics.mean(v for _, v in spy[i - 199:i + 1])
                if close < average:
                    groups["below"].append(returns)
                elif close > average:
                    groups["above"].append(returns)
    out = []
    for key, label in (("all", "All sessions"), ("contango", "Contango sessions"),
                       ("backwardation", "Backwardation sessions"), ("exits", "Exits"),
                       ("below", "Exits · SPY below 200-session average"),
                       ("above", "Exits · SPY above 200-session average")):
        rows = groups[key]
        stat = {"key": key, "label": label, "n": len(rows)}
        for horizon in (21, 63):
            values = [r[horizon] for r in rows if r[horizon] is not None]
            stat[str(horizon)] = {
                "n": len(values),
                "mean": round(statistics.mean(values), 2) if values else None,
                "positive": round(sum(v > 0 for v in values) / len(values) * 100, 1) if values else None,
            }
        out.append(stat)
    return out


def vix_term_payload(vix, vix3m, vix9d, vix6m, spy_points) -> dict | None:
    ratios = ratio_series(vix, vix3m)
    if not ratios:
        return None
    episodes = vix_episodes(ratios)
    inverted = ratios[-1][1] > 1
    run = 0
    for _, value in reversed(ratios):
        if (value > 1) != inverted:
            break
        run += 1
    window = ratios[-252:]
    levels = [dict(points) for points in (vix9d, vix, vix3m, vix6m)]
    snapshots = []
    for offset in (0, 5, 21):
        if len(ratios) <= offset:
            continue
        day = ratios[-1 - offset][0]
        snapshots.append({"date": day, "points": [[tenor, round(level[day], 2)]
                         for tenor, level in zip(("9D", "30D", "3M", "6M"), levels) if day in level]})
    return {
        "points": _round_series(ratios, 4),
        "vix": _round_series([(d, v) for d, v in vix if d >= ratios[0][0]], 2),
        "episodes": episodes,
        "snapshots": snapshots,
        "stats": vix_return_stats(ratios, episodes, spy_points),
        "today": {
            "date": ratios[-1][0], "ratio": ratios[-1][1],
            "state": "Backwardation" if inverted else "Contango", "run": run,
            "backwardation_share": sum(v > 1 for _, v in window) / len(window) * 100,
            "window": len(window), "episode": episodes[-1] if episodes else None,
        },
    }


def render_vix_readout(payload) -> str:
    if not payload:
        return '<p style="color:var(--dim)">VIX readout unavailable.</p>'
    t = payload["today"]
    episode = t["episode"]
    recent = f'{episode["start"]} to {episode["end"]}' if episode else "–"
    return (
        '<div class="ad-readout vix-readout" id="vix-readout">'
        f'<div><span>VIX / VIX3M · {t["date"]}</span><strong>{t["ratio"]:.2f}</strong><small>{t["state"]}</small></div>'
        f'<div><span>Current {t["state"].lower()} run</span><strong>{t["run"]}</strong><small>sessions</small></div>'
        f'<div><span>Backwardation · last {t["window"]} sessions</span><strong>{t["backwardation_share"]:.1f}%</strong></div>'
        f'<div><span>Most recent backwardation episode</span><strong class="vix-episode">{recent}</strong></div>'
        '</div>'
    )


def render_vix_stats(payload) -> str:
    if not payload:
        return '<p style="color:var(--dim)">VIX return stats unavailable.</p>'

    def cell(value, n, signed=False):
        text = "–" if value is None else (f"{value:+.1f}%" if signed else f"{value:.1f}%")
        return f'<td><span class="sig-med">{text}</span><span class="sig-win">n={n}</span></td>'

    rows = []
    for s in payload["stats"]:
        cells = "".join(cell(s[h][key], s[h]["n"], key == "mean")
                        for h in ("21", "63") for key in ("mean", "positive"))
        rows.append(f'<tr><td>{s["label"]}</td><td>{s["n"]}</td>{cells}</tr>')
    return (
        '<div class="sig-wrap" id="vix-stats"><table class="sig-table">'
        '<caption class="div-note">SPY price returns · window starts 2009-09 (VIX3M launch). '
        'Sessions overlap, so n overstates independent samples. '
        '1M = 21 SPY sessions; 3M = 63. n counts matched sessions; each return column shows its completed samples. '
        'Exits follow at least 3 consecutive backwardation sessions; SPY equal to its average is in neither split.</caption>'
        '<thead><tr><th>Sessions</th><th>n</th><th>1M mean</th><th>1M positive</th>'
        '<th>3M mean</th><th>3M positive</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div>'
    )


def equal_weight_ratio_stats(points) -> dict | None:
    if not points:
        return None
    latest_date, latest = points[-1]
    latest_d = date.fromisoformat(latest_date)
    changes = {}
    for label, days in (("1m", 30), ("3m", 91), ("1y", 365)):
        prior = _nearest_on_or_before(points, latest_d - timedelta(days=days))
        changes[label] = ((latest / prior[1] - 1) * 100) if prior and prior[1] else None
    cutoff = (latest_d - timedelta(days=365 * 5)).isoformat()
    window = [v for d, v in points if d >= cutoff]
    percentile = sum(v <= latest for v in window) / len(window) * 100
    return {
        "date": latest_date,
        "changes": {k: round(v, 1) if v is not None else None for k, v in changes.items()},
        "percentile_5y": round(percentile, 1),
    }


def render_equal_weight_stats(stats: dict[str, dict | None]) -> str:
    def cell(value, signed=True):
        if value is None:
            return "–"
        return f"{value:+.1f}%" if signed else f"{value:.1f}%"

    rows = []
    for key, label in (("rsp_spy", "RSP / SPY"), ("qqew_qqq", "QQEW / QQQ")):
        stat = stats.get(key)
        if not stat:
            continue
        ch = stat["changes"]
        rows.append(
            f'<tr><td>{label}<span class="sig-cond-sub">price ratio</span></td>'
            f'<td>{cell(ch["1m"])}</td><td>{cell(ch["3m"])}</td>'
            f'<td>{cell(ch["1y"])}</td><td>{cell(stat["percentile_5y"], False)}</td></tr>'
        )
    if not rows:
        return '<p style="color:var(--dim)">Equal-weight stats unavailable.</p>'
    return (
        '<div class="sig-wrap ratio-stats"><table class="sig-table ratio-table">'
        '<thead><tr><th>Ratio</th><th>1 month</th><th>3 months</th>'
        '<th>1 year</th><th>5Y percentile</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div>'
    )


def load_advance_decline_rows(path: Path) -> list[tuple[str, float, float, float]]:
    if not path.exists():
        return []
    out = []
    with path.open() as f:
        reader = csv.reader(f)
        next(reader, None)
        for row in reader:
            if len(row) < 4 or not row[1] or not row[3]:
                continue
            out.append((row[0], float(row[1]), float(row[2] or 0), float(row[3])))
    return out


class AdvanceDeclinePoint(TypedDict):
    date: str
    net: float
    rana: float
    oscillator: float
    summation: float
    ad_line: float
    warmup: bool


def mcclellan_series(rows) -> list[AdvanceDeclinePoint]:
    """Compute the ratio-adjusted McClellan and cumulative A/D series."""
    out: list[AdvanceDeclinePoint] = []
    ema19 = ema39 = None
    summation = ad_line = 0.0
    for i, (day, advancers, _unchanged, decliners) in enumerate(rows):
        net = float(advancers) - float(decliners)
        total = float(advancers) + float(decliners)
        rana = net / total * 1000 if total else 0.0
        ema19 = rana if ema19 is None else 0.10 * rana + 0.90 * ema19
        ema39 = rana if ema39 is None else 0.05 * rana + 0.95 * ema39
        oscillator = ema19 - ema39
        summation += oscillator
        ad_line += net
        out.append({
            "date": day,
            "net": net,
            "rana": rana,
            "oscillator": oscillator,
            "summation": summation,
            "ad_line": ad_line,
            "warmup": i < 39,
        })
    return out


def _percentile_value(values, percentile: float) -> float:
    ordered = sorted(values)
    if not ordered:
        raise ValueError("percentile requires at least one value")
    pos = (len(ordered) - 1) * percentile
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    weight = pos - lo
    return ordered[lo] * (1 - weight) + ordered[hi] * weight


def advance_decline_payload(rows, spy_points) -> dict | None:
    computed = mcclellan_series(rows)
    ready = [p for p in computed if not p["warmup"]]
    if not computed or not ready:
        return None
    oscillators = [p["oscillator"] for p in ready]
    latest = computed[-1]
    latest_d = date.fromisoformat(latest["date"])
    prior = next((p for p in reversed(computed)
                  if p["date"] <= (latest_d - timedelta(days=30)).isoformat()), None)
    osc_percentile = sum(v <= latest["oscillator"] for v in oscillators) / len(oscillators) * 100
    first_date = computed[0]["date"]
    return {
        "points": [
            [p["date"], round(p["net"]),
             None if p["warmup"] else round(p["oscillator"], 2),
             round(p["ad_line"])]
            for p in computed
        ],
        "spy": [[d, round(v, 2)] for d, v in spy_points if first_date <= d <= latest["date"]],
        "guides": {
            "p10": round(_percentile_value(oscillators, 0.10), 2),
            "p90": round(_percentile_value(oscillators, 0.90), 2),
        },
        "today": {
            "date": latest["date"],
            "net": round(latest["net"]),
            "oscillator": round(latest["oscillator"], 2),
            "oscillator_percentile": round(osc_percentile, 1),
            "ad_line_1m_change": round(latest["ad_line"] - prior["ad_line"]) if prior else None,
        },
    }


def render_advance_decline_readout(payload) -> str:
    if not payload:
        return '<p style="color:var(--dim)">Advance/decline readout unavailable.</p>'
    today = payload["today"]
    ad_change = today["ad_line_1m_change"]
    ad_text = "–" if ad_change is None else f"{ad_change:+,.0f}"
    return (
        '<div class="ad-readout">'
        f'<div><span>Net advancers</span><strong>{today["net"]:+,.0f}</strong></div>'
        f'<div><span>McClellan oscillator</span><strong>{today["oscillator"]:+.1f}</strong>'
        f'<small>percentile {today["oscillator_percentile"]:.1f}</small></div>'
        f'<div><span>A/D line, 1 month</span><strong>{ad_text}</strong></div>'
        '</div>'
    )


DIVERGENCE_NEAR_HIGH = -3.0
DIVERGENCE_BREADTH = 50.0
DIVERGENCE_EPISODE_GAP = 20
HIGH_WINDOW = 252
FWD_SESSIONS = 63
DRAWDOWN_SESSIONS = 252
DRAWDOWN_PCT = -10.0


def _divergence_stats(rows, in_zone) -> dict:
    """rows: dicts with fwd63 and dd (None when unknown). in_zone: parallel
    bools. An episode starts at a zone day that follows at least
    DIVERGENCE_EPISODE_GAP sessions without one."""
    picked = [r for r, z in zip(rows, in_zone) if z]
    fwd = [r["fwd63"] for r in picked if r["fwd63"] is not None]
    dd = [r["dd"] for r in picked if r["dd"] is not None]
    starts, last = [], None
    for i, z in enumerate(in_zone):
        if not z:
            continue
        if last is None or i - last - 1 >= DIVERGENCE_EPISODE_GAP:
            starts.append(i)
        last = i
    episode_fwd = [rows[i]["fwd63"] for i in starts if rows[i]["fwd63"] is not None]
    r1 = lambda v: round(v, 1) if v is not None else None
    return {
        "days": len(picked),
        "episodes": len(starts),
        "n_fwd": len(fwd),
        "median_fwd63": r1(statistics.median(fwd) if fwd else None),
        "pos_share": r1(sum(1 for x in fwd if x > 0) / len(fwd) * 100 if fwd else None),
        "n_dd": len(dd),
        "dd_share": r1(sum(dd) / len(dd) * 100 if dd else None),
        "n_episode_fwd": len(episode_fwd),
        "episode_median_fwd63": r1(statistics.median(episode_fwd) if episode_fwd else None),
    }


def divergence_payload(spy_points, breadth_rows) -> dict | None:
    """Each session with both SPY and breadth: distance of SPY below its
    252-session high against % of S&P 500 stocks above their 50/200-day
    averages, the next-63-session SPY return, and whether a 10% drawdown
    followed within 252 sessions. Forward windows overlap; stats are
    descriptive."""
    closes = [v for _, v in spy_points]
    index_of = {d: i for i, (d, _) in enumerate(spy_points)}
    rows = []
    for d, b50, b200 in breadth_rows:
        i = index_of.get(d)
        if i is None or i < HIGH_WINDOW:
            continue
        c = closes[i]
        off = (c / max(closes[i - HIGH_WINDOW + 1:i + 1]) - 1) * 100
        fwd = (closes[i + FWD_SESSIONS] / c - 1) * 100 if i + FWD_SESSIONS < len(closes) else None
        dd = None
        if i + DRAWDOWN_SESSIONS < len(closes):
            dd = (min(closes[i + 1:i + DRAWDOWN_SESSIONS + 1]) / c - 1) * 100 <= DRAWDOWN_PCT
        rows.append({"date": d, "off": off, "b50": b50, "b200": b200, "fwd63": fwd, "dd": dd})
    if not rows:
        return None

    def zone(r, key):
        return r["off"] >= DIVERGENCE_NEAR_HIGH and r[key] is not None and r[key] < DIVERGENCE_BREADTH

    zones = {}
    for key in ("b200", "b50"):
        present = [r[key] is not None for r in rows]
        zones[key] = {
            "zone": _divergence_stats(rows, [zone(r, key) for r in rows]),
            "all": _divergence_stats(rows, present),
        }
    last = rows[-1]
    r1 = lambda v: round(v, 1) if v is not None else None
    return {
        "points": [
            [r["date"], round(r["off"], 1), r1(r["b50"]), r1(r["b200"]), r1(r["fwd63"])]
            for r in rows
        ],
        "zones": zones,
        "zone_box": {"off_high_pct": DIVERGENCE_NEAR_HIGH, "breadth": DIVERGENCE_BREADTH},
        "today": {
            "date": last["date"],
            "off_high_pct": round(last["off"], 2),
            "b50": r1(last["b50"]),
            "b200": r1(last["b200"]),
            "in_zone": {key: zone(last, key) for key in ("b200", "b50")},
        },
    }


def render_divergence_stats(div) -> str:
    if not div:
        return "<p style='color:var(--dim)'>Not enough data for divergence stats.</p>"

    def pct(v, signed=False):
        return "–" if v is None else (f"{v:+.1f}%" if signed else f"{v:.0f}%")

    def med(s):
        v = s["median_fwd63"]
        cls = "" if v is None else (" pos" if v > 0 else " neg")
        return f'<span class="sig-med{cls}">{pct(v, True)}</span><span class="sig-win">n={s["n_fwd"]}</span>'

    def sample(s, episodes):
        head = f'{s["episodes"]} episodes' if episodes else f'{s["days"]} days'
        sub = f'{s["days"]} days' if episodes else "since " + div["points"][0][0][:4]
        return f'<span class="sig-med">{head}</span><span class="sig-win">{sub}</span>'

    metrics = [
        ("Median return, next 3 months", "SPY price, 63 sessions", med),
        ("Up after 3 months", "share of days",
         lambda s: f'<span class="sig-med">{pct(s["pos_share"])}</span><span class="sig-win">n={s["n_fwd"]}</span>'),
        ("Fell 10% within a year", "close to later low, 252 sessions",
         lambda s: f'<span class="sig-med">{pct(s["dd_share"])}</span><span class="sig-win">n={s["n_dd"]}</span>'),
    ]
    tables = []
    for key, label in (("b200", "200-day"), ("b50", "50-day")):
        z, a = div["zones"][key]["zone"], div["zones"][key]["all"]
        body = "".join(
            f'<tr><td>{name}<span class="sig-cond-sub">{sub}</span></td>'
            f'<td>{fn(z)}</td><td class="sig-base-cell">{fn(a)}</td></tr>'
            for name, sub, fn in metrics
        )
        body += (
            f'<tr><td>Sample<span class="sig-cond-sub">new episode after {DIVERGENCE_EPISODE_GAP} quiet sessions</span></td>'
            f'<td>{sample(z, True)}</td><td class="sig-base-cell">{sample(a, False)}</td></tr>'
        )
        hidden = "" if key == "b200" else " hidden"
        tables.append(
            f'<div class="sig-wrap div-stats" data-div-stats="{key}"{hidden}>'
            '<table class="sig-table">'
            f'<thead><tr><th></th><th>In the zone</th><th>All days</th></tr></thead>'
            f'<tbody>{body}</tbody></table>'
            f'<p class="div-note">Zone: SPY within {-DIVERGENCE_NEAR_HIGH:g}% of its 52-week high and under half of stocks above their {label} average.</p>'
            '</div>'
        )
    return "".join(tables)


def build_family_payload(points_by_sid: dict[int, list[tuple[str, float]]]):
    """Given raw points per series ID, produce the series / summary / strip
    HTML fragments for one P/E family (forward or trailing)."""
    series_payload: list[dict] = []
    summary_rows: list[dict] = []
    for sid, name in SERIES.items():
        points = points_by_sid.get(sid) or []
        if not points:
            continue
        latest_date_str, latest_val = points[-1]
        five = compute_5y(points)
        if not five:
            continue
        latest_d = date.fromisoformat(latest_date_str)
        p1w = pct_asof(points, latest_d - timedelta(days=7))
        p1m = pct_asof(points, latest_d - timedelta(days=30))
        series_payload.append({
            "id": sid,
            "name": name,
            "ticker": SECTOR_TICKERS[sid],
            "color": SECTOR_COLORS[sid],
            "points": _round_series(points, 2),
            "isIndex": sid == 20052,
        })
        summary_rows.append({
            "id": sid,
            "name": name,
            "ticker": SECTOR_TICKERS[sid],
            "color": SECTOR_COLORS[sid],
            "isIndex": sid == 20052,
            "latest_date": latest_date_str,
            "latest": latest_val,
            "rank_5y": five["rank"],
            "min_5y": five["min"],
            "median_5y": five["median"],
            "max_5y": five["max"],
            "n_5y": five["n"],
            "d1w": five["rank"] - p1w if p1w is not None else None,
            "d1m": five["rank"] - p1m if p1m is not None else None,
        })
    summary_rows.sort(key=lambda r: -r["rank_5y"])
    strip_rows = assign_rows(sorted(summary_rows, key=lambda r: r["rank_5y"]))
    latest_date_str = max((r["latest_date"] for r in summary_rows), default="")
    return {
        "series": series_payload,
        "summary": summary_rows,
        "strip_html": render_strip(strip_rows),
        "movers_html": render_movers(summary_rows),
        "latest_date": latest_date_str,
    }


def _nearest_on_or_before(points: list[tuple[str, float]], target: date):
    target_str = target.isoformat()
    # Points are chronological; find last date <= target.
    for d_str, v in reversed(points):
        if d_str <= target_str:
            return d_str, v
    return None


def valuation_payload(spx_fwd_pe: list, us10y: list):
    """Derived series for the section 08 valuation chart, one per forward P/E
    date: the rolling 5Y P20/P80 band, a 200-point SMA, and the spread of
    forward earnings yield (100 / P/E) over the 10Y yield on or before that
    date. The page already has the P/E and 10Y series and draws them itself.
    """
    if not spx_fwd_pe or not us10y:
        return None

    # Forward EY = 1 / PE * 100 (in percent)
    pe_pts = [(d, float(v)) for d, v in spx_fwd_pe if v]
    ey_pts = [[d, 100.0 / v] for d, v in pe_pts]

    # 5Y rolling stats — date-based 1825-day trailing window. Works for either
    # monthly or daily input. Emit once at least 1 year of history is available.
    from bisect import insort, bisect_left
    from datetime import date as _date
    band_p20, band_p80 = [], []
    window_vals: list[float] = []
    window_dates: list[str] = []
    sorted_window: list[float] = []
    WINDOW_DAYS = 365 * 5
    MIN_DAYS = 365  # need ≥1Y of points before emitting a band

    for d, v in pe_pts:
        insort(sorted_window, v)
        window_vals.append(v)
        window_dates.append(d)
        # Drop expired points
        cutoff = _date.fromisoformat(d) - timedelta(days=WINDOW_DAYS)
        cutoff_str = cutoff.isoformat()
        while window_dates and window_dates[0] < cutoff_str:
            old_v = window_vals.pop(0)
            window_dates.pop(0)
            idx = bisect_left(sorted_window, old_v)
            sorted_window.pop(idx)
        if not window_dates:
            continue
        span_days = (_date.fromisoformat(d) - _date.fromisoformat(window_dates[0])).days
        if span_days < MIN_DAYS:
            continue
        n = len(sorted_window)
        def pct(p, _w=sorted_window, _n=n):
            idx = (_n - 1) * p
            lo = int(idx); hi = min(lo + 1, _n - 1)
            frac = idx - lo
            return _w[lo] * (1 - frac) + _w[hi] * frac
        band_p20.append([d, pct(0.20)])
        band_p80.append([d, pct(0.80)])

    # 200-point trailing simple moving average (~10 months of trading days).
    sma200 = []
    running_sum_sma = 0.0
    SMA_WINDOW = 200
    for i, (d, v) in enumerate(pe_pts):
        running_sum_sma += v
        if i >= SMA_WINDOW:
            running_sum_sma -= pe_pts[i - SMA_WINDOW][1]
        if i >= SMA_WINDOW - 1:
            sma200.append([d, running_sum_sma / SMA_WINDOW])

    # 10Y yield on or before each P/E date.
    yield_by_date = {d: float(v) for d, v in us10y if v}
    yield_dates_sorted = sorted(yield_by_date.keys())

    def yield_on_or_before(target_d: str):
        # Binary search the last date <= target_d.
        from bisect import bisect_right
        idx = bisect_right(yield_dates_sorted, target_d) - 1
        if idx < 0:
            return None
        return yield_by_date[yield_dates_sorted[idx]]

    spread_pts = []
    for d, ey in ey_pts:
        y10 = yield_on_or_before(d)
        if y10 is not None:
            spread_pts.append([d, ey - y10])

    return {
        "spread": _round_series(spread_pts, 2),
        "band_p20": _round_series(band_p20, 2),
        "band_p80": _round_series(band_p80, 2),
        "sma200": _round_series(sma200, 2),
    }


def gauge_payload(fg_points: list[tuple[str, float]]):
    if not fg_points:
        return None
    latest_d, latest_v = fg_points[-1]
    latest_date = date.fromisoformat(latest_d)
    markers = []
    for label, delta_days in [("1W", 7), ("1M", 30), ("3M", 91), ("1Y", 365)]:
        hit = _nearest_on_or_before(fg_points, latest_date - timedelta(days=delta_days))
        if hit:
            markers.append({"label": label, "date": hit[0], "value": round(hit[1], 1)})
    return {
        "current": {"date": latest_d, "value": round(latest_v, 1)},
        "markers": markers,
    }


def fg_stats_payload(fg_points, spx_points):
    """Forward SPX price returns conditioned on the F&G reading of the day.
    Horizons are counted in trading sessions on the price series (63/126/252
    ≈ 3/6/12 months). Overlapping windows — descriptive stats, not a backtest."""
    if not fg_points or not spx_points:
        return None
    from bisect import bisect_right
    pdates = [d for d, _ in spx_points]
    pvals = [v for _, v in spx_points]
    horizons = [("3M", 63), ("6M", 126), ("12M", 252)]
    buckets = [
        ("fear", "Extreme fear", "F&G below 25", lambda v: v < 25),
        ("greed", "Extreme greed", "F&G above 75", lambda v: v > 75),
        ("all", "Any reading", "every day since 2021", lambda v: True),
    ]
    rets = {b: {h: [] for h, _ in horizons} for b, *_ in buckets}
    days = {b: 0 for b, *_ in buckets}
    for d, v in fg_points:
        i = bisect_right(pdates, d) - 1
        if i < 0 or (date.fromisoformat(d) - date.fromisoformat(pdates[i])).days > 7:
            continue
        for key, _, _, cond in buckets:
            if cond(v):
                days[key] += 1
        for h, n in horizons:
            j = i + n
            if j >= len(pvals):
                continue
            r = pvals[j] / pvals[i] - 1
            for key, _, _, cond in buckets:
                if cond(v):
                    rets[key][h].append(r)
    out = []
    for key, label, sub, _ in buckets:
        cells = []
        for h, _ in horizons:
            rr = rets[key][h]
            cells.append({
                "h": h,
                "n": len(rr),
                "median": statistics.median(rr) * 100 if rr else None,
                "win": sum(1 for x in rr if x > 0) / len(rr) * 100 if rr else None,
            })
        out.append({"key": key, "label": label, "sub": sub, "days": days[key], "cells": cells})
    return {"rows": out, "since": fg_points[0][0]}


def render_fg_stats(stats):
    if not stats:
        return "<p style='color:var(--dim)'>Not enough data for conditional stats.</p>"
    head = "".join(f"<th>{h} later</th>" for h in ("3M", "6M", "12M"))
    body = []
    for row in stats["rows"]:
        cells = []
        for c in row["cells"]:
            if c["median"] is None:
                cells.append('<td><span class="sig-med">–</span></td>')
                continue
            m_cls = "pos" if c["median"] > 0 else "neg"
            cells.append(
                f'<td><span class="sig-med {m_cls}">{c["median"]:+.1f}%</span>'
                f'<span class="sig-win">{c["win"]:.0f}% up · n={c["n"]}</span></td>'
            )
        base_cls = ' class="sig-base"' if row["key"] == "all" else ""
        body.append(
            f'<tr{base_cls}><td>{row["label"]}'
            f'<span class="sig-cond-sub">{row["sub"]}</span></td>'
            f'<td><span class="sig-med">{row["days"]}</span>'
            f'<span class="sig-win">days</span></td>'
            f'{"".join(cells)}</tr>'
        )
    return (
        '<div class="sig-wrap"><table class="sig-table">'
        f'<thead><tr><th>Condition</th><th>Sample</th>{head}</tr></thead>'
        f'<tbody>{"".join(body)}</tbody></table></div>'
    )


QUINTILE_HORIZONS = (("1M", 21), ("3M", 63), ("6M", 126), ("12M", 252))


def breadth_quintile_payload(
    readings: list[tuple[str, float]], price_points: list[tuple[str, float]],
) -> dict | None:
    """Group ascending, non-null breadth readings by full-history quintile."""
    if not readings or not price_points:
        return None
    from bisect import bisect_right

    values = sorted(v for _, v in readings)
    cuts = [values[len(values) * k // 5] for k in range(1, 5)]

    def quintile(v):
        return 5 - bisect_right(cuts, v)

    dates = [d for d, _ in price_points]
    prices = [p for _, p in price_points]
    keys = (1, 2, 3, 4, 5, "all")
    days = dict.fromkeys(keys, 0)
    returns = {key: {h: [] for h, _ in QUINTILE_HORIZONS} for key in keys}
    for d, v in readings:
        i = bisect_right(dates, d) - 1
        if i < 0 or (date.fromisoformat(d) - date.fromisoformat(dates[i])).days > 7:
            continue
        q = quintile(v)
        days[q] += 1
        days["all"] += 1
        for h, sessions in QUINTILE_HORIZONS:
            if i + sessions >= len(prices):
                continue
            r = (prices[i + sessions] / prices[i] - 1) * 100
            returns[q][h].append(r)
            returns["all"][h].append(r)

    # Round only for display, after assigning ties and counting positive returns.
    edges = [0.0, *(round(c * 10) / 10 for c in cuts), 100.0]
    buckets = []
    for key in keys:
        lo, hi = (0.0, 100.0) if key == "all" else (edges[5 - key], edges[6 - key])
        cells = []
        for h, rr in returns[key].items():
            cells.append({
                "h": h, "n": len(rr),
                "mean": round(statistics.fmean(rr), 1) if rr else None,
                "median": round(statistics.median(rr), 1) if rr else None,
                "win": round(100 * sum(r > 0 for r in rr) / len(rr), 1) if rr else None,
            })
        buckets.append({"key": key, "lo": lo, "hi": hi, "days": days[key], "cells": cells})
    latest, value = readings[-1]
    return {
        "start": readings[0][0], "end": latest, "cuts": edges[1:-1], "buckets": buckets,
        "today": {"date": latest, "value": round(value * 10) / 10, "q": quintile(value)},
    }


def render_breadth_quintile_stats(payloads):
    head = "".join(f"<th>{h} median</th>" for h, _ in QUINTILE_HORIZONS)
    tables = []
    for index, measures in payloads.items():
        for measure, stats in measures.items():
            hidden = "" if (index, measure) == ("sp500", "b200") else " hidden"
            wrap = f'<div class="sig-wrap" data-bq-stats="{index}-{measure}"{hidden}>'
            if not stats:
                tables.append(wrap + "<p style='color:var(--dim)'>Not enough data for breadth quintiles.</p></div>")
                continue
            rows = []
            for b in stats["buckets"]:
                today = b["key"] == stats["today"]["q"]
                label = "All days" if b["key"] == "all" else f'Q{b["key"]}'
                if today:
                    label += " · Today"
                cells = []
                for c in b["cells"]:
                    if c["median"] is None:
                        cells.append('<td><span class="sig-med">–</span></td>')
                        continue
                    cls = "pos" if c["median"] > 0 else "neg" if c["median"] < 0 else ""
                    cells.append(
                        f'<td><span class="sig-med {cls}">{c["median"]:+.1f}%</span>'
                        f'<span class="sig-win">{c["win"]:.0f}% up · n={c["n"]}</span></td>'
                    )
                row_cls = "bq-today" if today else "sig-base" if b["key"] == "all" else ""
                rows.append(
                    f'<tr class="{row_cls}"><td>{label}'
                    f'<span class="sig-cond-sub">{b["lo"]:.1f}–{b["hi"]:.1f}%</span></td>'
                    f'<td><span class="sig-med">{b["days"]:,}</span></td>{"".join(cells)}</tr>'
                )
            tables.append(
                f'{wrap}<table class="sig-table"><thead><tr><th>Quintile</th><th>Days</th>{head}</tr></thead>'
                f'<tbody>{"".join(rows)}</tbody></table></div>'
            )
    return "".join(tables)


def positioning_payload(cftc_es, cftc_nq, aaii_alloc, aaii_sent) -> dict | None:
    """Rank each measure against its own history, independent of the chart window."""
    from bisect import bisect_right

    def percentile(values):
        # Ignore floating-point noise in ties between differences of percentages.
        last = round(values[-1], 10)
        return 100 * sum(round(v, 10) < last for v in values) / len(values)

    def latest(day, values):
        return {"date": day, "value": round(values[-1], 1), "percentile": percentile(values)}

    def futures(rows):
        points, levels, dates = [], [], []
        for day, oi, am_long, am_short, lev_long, lev_short in rows or []:
            if not oi or float(oi) <= 0:
                continue
            net = (float(am_long) - float(am_short)) / float(oi) * 100
            lev = (float(lev_long) - float(lev_short)) / float(oi) * 100
            points.append([day, round(net, 1), round(lev, 1)])
            levels.append(net)
            dates.append(date.fromisoformat(day))
        if not points:
            return None
        # Reports can shift within a week or skip one altogether.
        changes = []
        for i, day in enumerate(dates):
            j = bisect_right(dates, day - timedelta(days=70)) - 1
            if j >= 0:
                changes.append(levels[i] - levels[j])
        return {
            "points": points, "latest": latest(points[-1][0], levels),
            "median": statistics.median(levels),
            "change_10w": latest(points[-1][0], changes) if changes else None,
        }

    cftc = {"es": futures(cftc_es), "nq": futures(cftc_nq)}
    allocation = sentiment = None
    alloc = [[day, float(stocks), float(bonds) if bonds not in (None, "") else None,
              float(cash) if cash not in (None, "") else None]
             for day, stocks, bonds, cash in aaii_alloc or [] if stocks not in (None, "")]
    if alloc:
        allocation = {"points": alloc, "latest": latest(alloc[-1][0], [p[1] for p in alloc])}

    spreads, averages, points = [], [], []
    for day, bull, _, bear in aaii_sent or []:
        if bull in (None, "") or bear in (None, ""):
            continue
        spreads.append(float(bull) - float(bear))
        avg = None
        if len(spreads) >= 4:
            avg = statistics.fmean(spreads[-4:])
            averages.append(avg)
        points.append([day, round(spreads[-1], 1), round(avg, 1) if avg is not None else None])
    if points:
        reading = latest(points[-1][0], spreads)
        reading["avg4"] = points[-1][2]
        reading["avg4_percentile"] = percentile(averages) if averages else None
        sentiment = {"points": points, "latest": reading}

    if not (any(cftc.values()) or allocation or sentiment):
        return None
    return {"cftc": cftc, "aaii_alloc": allocation, "aaii_sent": sentiment}


def render_positioning_stats(payload):
    if not payload:
        return '<p class="lede">Positioning data is unavailable.</p>'

    def cell(value, rank, highlight=False):
        cls = " neg" if highlight else ""
        return (f'<td><span class="sig-med{cls}">{value}</span>'
                f'<span class="sig-win">{_ordinal(round(rank))} percentile</span></td>')

    rows = []
    for label, series in (
        ("Asset managers · S&amp;P 500 (ES)", payload["cftc"]["es"]),
        ("Asset managers · Nasdaq-100 (NQ)", payload["cftc"]["nq"]),
        ("AAII stock allocation", payload["aaii_alloc"]),
        ("AAII bull − bear · 4-week average", payload["aaii_sent"]),
    ):
        if not series:
            rows.append(f'<tr><td>{label}</td><td>Unavailable</td><td>–</td></tr>')
            continue
        reading = series["latest"]
        if "avg4" in reading:
            level = (cell(f'{reading["avg4"]:+.1f} pp', reading["avg4_percentile"])
                     if reading["avg4"] is not None else "<td>Need 4 weeks</td>")
        else:
            level = cell(f'{reading["value"]:.1f}%', reading["percentile"])
        change = series.get("change_10w")
        delta = (cell(f'{change["value"]:+.1f} pp', change["percentile"], change["percentile"] <= 5)
                 if change else "<td>–</td>")
        rows.append(f'<tr><td>{label}<span class="sig-cond-sub">{reading["date"]}</span></td>'
                    f'{level}{delta}</tr>')
    return (
        '<div class="sig-wrap"><table class="sig-table pos-table"><thead>'
        '<tr><th>Measure</th><th>Latest</th><th>10-week change</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div>'
        '<p class="div-note">The dotted line shows the full-history median net position. '
        'The bold sentiment line is the four-week average. Percentiles use each measure’s full history. '
        'Red marks changes at or below the 5th percentile. pp = percentage points.</p>'
    )


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def standfirst(rows: list[dict], fg: tuple[str, float] | None) -> str:
    """Today's read from the forward summary rows: the richest and cheapest
    sector against their own five years, the biggest one-week percentile
    move, and Fear & Greed. "Richest/cheapest in five years" is claimed only
    at the 95th / 5th percentile or beyond."""
    sectors = sorted((r for r in rows if not r["isIndex"]), key=lambda r: -r["rank_5y"])
    if not sectors:
        return ""
    rich, cheap = sectors[0], sectors[-1]
    rich_pct, cheap_pct = round(rich["rank_5y"]), round(cheap["rank_5y"])
    if rich_pct >= 95:
        rich_s = f"{rich['name']} trades at its richest in five years, at the {_ordinal(rich_pct)} percentile"
    else:
        rich_s = (f"{rich['name']} is the richest sector against its own five years, "
                  f"at the {_ordinal(rich_pct)} percentile")
    parts = [f"{rich_s} and {rich['latest']:.1f} times forward earnings."]
    if cheap_pct <= 5:
        parts.append(f"{cheap['name']} trades at its cheapest in five years, "
                     f"at the {_ordinal(cheap_pct)} percentile.")
    else:
        parts.append(f"{cheap['name']} is the cheapest, at the {_ordinal(cheap_pct)} percentile.")
    movers = [r for r in rows if r.get("d1w") is not None and round(r["d1w"]) != 0]
    if movers:
        m = max(movers, key=lambda r: abs(r["d1w"]))
        points = round(abs(m["d1w"]))
        parts.append(f"{m['name']} moved most this week, {points} percentile "
                     f"point{'s' if points != 1 else ''} {'richer' if m['d1w'] > 0 else 'cheaper'}.")
    if fg:
        parts.append(f"Fear & Greed reads {fg[1]:.0f}, {_fg_word(fg[1]).lower()}.")
    return " ".join(parts)


def render_standfirst(text: str) -> str:
    if not text:
        return ""
    return (
        '<div class="read">'
        '<p class="read-kicker">Today\'s read</p>'
        f'<p class="read-body">{html_escape(text)}</p>'
        '</div>'
    )


def load_pe(lens: str) -> dict[int, list]:
    """P/E points per series id for one lens. A missing CSV drops that series."""
    out = {}
    for sid in SERIES:
        pts = _round_series(_load_csv_points(pe_csv(lens, sid)), 4)
        if pts:
            out[sid] = pts
    return out


def _families():
    """Forward and trailing family payloads (None when a lens has no data)."""
    out = {}
    for lens in ("forward", "trailing"):
        pts = load_pe(lens)
        out[lens] = build_family_payload(pts) if pts else None
    return out


def table_brief(fams=None) -> tuple[str, set[str], str]:
    """Brief covering both lenses for the section-01 findings.

    Every figure the model might reasonably cite — including derived ones like
    the forward-vs-trailing percentile gap and the multiple compression — is
    computed here and listed. The model is told to quote, never to calculate,
    because a number it computes itself cannot be checked against the data.
    """
    fams = fams or _families()
    fwd, trl = fams["forward"], fams["trailing"]
    if not fwd:
        return "", set(), ""
    trl_by_id = {r["id"]: r for r in (trl["summary"] if trl else [])}

    allowed: set[str] = set()

    def num(v, nd=0):
        s = f"{v:.{nd}f}"
        allowed.add(s.lstrip("+-"))
        return s

    lines = [
        f"Date: {fwd['latest_date']}",
        "",
        "Per sector — forward lens (12-month analyst estimates) and trailing lens",
        "(reported TTM earnings). Percentile = rank within that sector's own",
        "trailing five years, 0 cheapest to 100 richest.",
        "",
    ]
    for r in fwd["summary"]:
        t = trl_by_id.get(r["id"])
        tk = SECTOR_TICKERS[r["id"]]
        seg = [
            f"{r['name']} ({tk}):",
            f"  forward P/E {num(r['latest'], 2)}, percentile {num(r['rank_5y'])}",
        ]
        if r.get("d1w") is not None:
            seg.append(f"  forward percentile change: 1 week {num(abs(r['d1w']))} points "
                       f"{'richer' if r['d1w'] > 0 else 'cheaper'}")
        if r.get("d1m") is not None:
            seg.append(f"  forward percentile change: 1 month {num(abs(r['d1m']))} points "
                       f"{'richer' if r['d1m'] > 0 else 'cheaper'}")
        if t:
            seg.append(f"  trailing P/E {num(t['latest'], 2)}, percentile {num(t['rank_5y'])}")
            gap = r["rank_5y"] - t["rank_5y"]
            seg.append(f"  percentile gap between lenses: {num(abs(gap))} points "
                       f"({'forward richer' if gap > 0 else 'trailing richer'})")
            if t["latest"] and r["latest"]:
                growth = (t["latest"] / r["latest"] - 1) * 100
                seg.append(f"  implied next-12m earnings growth: {num(abs(growth))} percent"
                           f"{'' if growth >= 0 else ' decline'}")
                comp = (1 - r["latest"] / t["latest"]) * 100
                if comp > 0:
                    seg.append(f"  multiple compression forward vs trailing: {num(comp)} percent")
        lines.append("\n".join(seg))

    fg = _load_csv_points(FEAR_GREED_CSV)
    if fg:
        lines += ["", f"Fear & Greed: {num(fg[-1][1])} ({_fg_word(fg[-1][1])})"]
    return "\n".join(lines), allowed, fwd["latest_date"]


def ask_chips(rows) -> tuple[str, str]:
    """Suggested questions and the input placeholder. Two are evergreen; the
    rest name whichever sectors are actually at the extremes today, so the
    panel opens on something worth asking rather than a blank prompt."""
    if not rows:
        return "", "Ask about any sector in the table"
    richest = rows[0]["name"]
    cheapest = rows[-1]["name"]
    qs = [
        "What's the cleanest cheap-vs-expensive pair?",
        "Where do the two lenses disagree most?",
        f"What would change my mind on {richest}?",
        f"Is {cheapest} cheap or just falling?",
    ]
    chips = "".join(
        f'<button type="button" data-q="{html_escape(q, quote=True)}">{html_escape(q)}</button>'
        for q in qs
    )
    placeholder = f"Why is {richest} at the {rows[0]['rank_5y']:.0f}th percentile?"
    return chips, placeholder


def render_insights(latest_date_str: str) -> str:
    """Section 01's machine read — findings written at build time by
    commentary.py. Same staleness contract as the masthead read: anything
    missing, malformed, or dated to an older build renders nothing."""
    path = DATA / "insights.json"
    if not path.exists():
        return ""
    try:
        d = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return ""
    findings = d.get("findings") or []
    if not findings or d.get("as_of") != latest_date_str:
        return ""
    model = (d.get("model") or "").split("/")[-1]
    items = "".join(
        f'<div class="finding">'
        f'<h3>{html_escape(str(f.get("title", "")))}</h3>'
        f'<p>{html_escape(str(f.get("body", "")))}</p>'
        f'</div>'
        for f in findings
    )
    attr = (f"Written by {model}. Every figure is checked against the P/E tables; "
            "the reading of them is the model's and is not checked.")
    return (
        '<div class="findings">'
        f'{items}'
        f'<p class="findings-attr">{html_escape(attr)}</p>'
        '</div>'
    )


SOURCE_LABELS = {
    "koyfin_pe": "P/E",
    "koyfin_prices": "ETF prices",
    "us10y": "10Y yield",
    "fear_greed": "Fear & Greed",
    "breadth": "Breadth",
    "advance_decline": "Advancers/decliners",
    "cftc": "CFTC futures positions",
    "aaii_sentiment": "AAII sentiment",
    "aaii_allocation": "AAII allocation",
    "cboe_vix": "VIX (Cboe)",
    "cboe_vx": "VX settles (Cboe)",
}

CARD_SOURCES = {
    "01": ("koyfin_pe",),
    "02": ("koyfin_pe",),
    "03": ("koyfin_pe",),
    "04": ("koyfin_pe",),
    "05": ("fear_greed",),
    "06": ("fear_greed", "koyfin_prices"),
    "07": ("fear_greed", "koyfin_prices"),
    "08": ("koyfin_prices", "us10y"),
    "09": ("breadth", "koyfin_prices"),
    "10": ("breadth", "koyfin_prices"),
    "11": ("koyfin_prices",),
    "12": ("advance_decline", "koyfin_prices"),
    "13": ("cboe_vix", "koyfin_prices"),
    "14": ("cboe_vx", "koyfin_prices"),
    "14_v2": ("cboe_vx",),
    "14_u1": ("cboe_vx", "koyfin_prices"),
    "15": ("breadth", "koyfin_prices"),
    "16": ("cftc", "aaii_sentiment", "aaii_allocation", "koyfin_prices"),
}


def _series_label(name: str) -> str:
    lens, _, sid = name.partition("/")
    return f"{SERIES[int(sid)]} {lens}" if sid.isdigit() else name


# Allow for late daily closes, weekly reports and first-of-month allocation dates.
SOURCE_LAG_SESSIONS = {
    "advance_decline": 1, "cboe_vix": 1, "cboe_vx": 1,
    "cftc": 8, "aaii_sentiment": 6, "aaii_allocation": 50,
}


def _sessions_behind(as_of: str, page_date: str) -> int:
    d, end = date.fromisoformat(as_of), date.fromisoformat(page_date)
    n = 0
    while d < end:
        d += timedelta(days=1)
        n += d.weekday() < 5
    return n


def freshness(status: dict, page_date: str) -> dict[str, dict]:
    """Per source: as_of, whether it trails the page, and a short reason."""
    out = {}
    for source, entry in status["sources"].items():
        as_of = entry.get("as_of")
        missing = entry.get("missing") or []
        if not entry.get("ok") and missing and as_of and as_of >= page_date:
            why = "missing " + ", ".join(_series_label(m) for m in missing)
        elif not entry.get("ok"):
            why = "fetch failed"
        elif not as_of or _sessions_behind(as_of, page_date) > SOURCE_LAG_SESSIONS.get(source, 0):
            why = "no new data"
        else:
            why = ""
        out[source] = {"as_of": as_of, "stale": bool(why), "why": why}
    return out


def render_asof(card: str, fresh: dict[str, dict]) -> str:
    entries = [fresh[s] for s in CARD_SOURCES[card] if s in fresh]
    if not entries:
        return ""
    as_of = min((e["as_of"] for e in entries if e["as_of"]), default="unknown")
    stale = [e for e in entries if e["stale"]]
    cls = " stale" if stale else ""
    suffix = " · stale" if stale else ""
    return f'<span class="asof{cls}">as of {as_of}{suffix}</span>'


def render_stale_note(fresh: dict[str, dict]) -> str:
    items = [
        f"{SOURCE_LABELS.get(src, src)} ({f['why']}, last {f['as_of'] or 'never'})"
        for src, f in fresh.items() if f["stale"]
    ]
    if not items:
        return ""
    return f'<p class="stale-note">Not current: {html_escape("; ".join(items))}.</p>'


def _round_series(pts, ndigits=4):
    return [[d, round(float(v), ndigits)] for d, v in pts if v is not None]


def vix_signals_payload():
    panels = {}
    for key, run in (("v2", lambda: v2_replay(*load_vx(VX_SETTLE_CSV))),
                     ("u1", lambda: u1_replay(*load_vx(VX_SETTLE_CSV), load_uvxy(UVXY_PRICE_CSV)))):
        try:
            result = run()
            panels[key] = {"result": result, "error": "" if result.state.as_of else "Data unavailable."}
        except (ValueError, KeyError, IndexError) as exc:
            panels[key] = {"result": None, "error": f"Data unavailable: {exc}"}
    return panels


def signal_row(key, panel, fresh):
    """One table row for a rule: its two contracts, their settles and the difference, then its state."""
    result = panel["result"]
    sources = CARD_SOURCES[f"14_{key}"]
    replay_as_of = str(result.state.as_of) if result and result.state.as_of else None
    stale = not replay_as_of or any(fresh[n]["as_of"] and replay_as_of < fresh[n]["as_of"] or fresh[n]["stale"]
                                    for n in sources)
    name = key.upper() if key == "u1" else key
    if panel["error"] or "leg1" not in result.state.values:
        error = panel["error"] or "Data unavailable."
        return (f'<tr id="signal-{key}"><td>{name}</td><td colspan="4" class="stale">{html_escape(error)}</td></tr>', "")
    v, state = result.state.values, result.state
    month = lambda e: datetime.fromisoformat(e).strftime("%b %d")
    note = " · stale" if stale else ""
    row = (f'<tr id="signal-{key}"><td>{name}</td><td>{month(v["leg1"])} / {month(v["leg2"])}</td>'
           f'<td>{v["leg1_price"]:.2f} / {v["leg2_price"]:.2f}</td><td>{v["leg1_price"] - v["leg2_price"]:+.2f}</td>'
           f'<td><span class="signal-badge signal-{state.tag.value.lower()}">{state.tag.value}</span>{note}</td></tr>')
    return row, f'<p class="signal-action"><strong>{name}</strong> · {state.as_of} · next session: {html_escape(state.action)}</p>'


def render_vix_signals(payload, fresh):
    uvxy = _load_csv_points(UVXY_PRICE_CSV)
    rows, actions = zip(*(signal_row(key, payload[key], fresh) for key in ("v2", "u1")))
    price = (f'<tr id="signal-uvxy"><td>UVXY</td><td>close {uvxy[-1][0]}</td><td>{float(uvxy[-1][1]):.2f}</td><td></td><td></td></tr>'
             if uvxy else '<tr id="signal-uvxy"><td>UVXY</td><td colspan="4" class="stale">Data unavailable.</td></tr>')
    warning = ('<p class="asof stale">Fixture from cached research Cboe files; live fetch blocked by sandbox DNS.</p>'
               if fresh["cboe_vx"].get("fixture") else "")
    return ('<div class="sig-wrap"><table class="sig-table signal-table"><thead><tr><th scope="col">Rule</th>'
            '<th scope="col">Contracts</th><th scope="col">Settles</th><th scope="col">Difference</th>'
            f'<th scope="col">State</th></tr></thead><tbody>{price}{"".join(rows)}</tbody></table></div>'
            f'{warning}{"".join(actions)}')


def build() -> Path:
    fams = _families()
    forward, trailing = fams["forward"], fams["trailing"]
    spx_forward_pe = next((x["points"] for x in forward["series"] if x["id"] == 20052), [])

    # Implied next-12M earnings growth per sector: trailing P/E ÷ forward P/E − 1.
    growth = {}
    if trailing:
        fwd_latest = {r["id"]: r["latest"] for r in forward["summary"]}
        for r in trailing["summary"]:
            f = fwd_latest.get(r["id"])
            if f:
                growth[r["id"]] = r["latest"] / f - 1

    # Sentiment: Fear & Greed + SPX price.
    fg_points = _round_series(_load_csv_points(FEAR_GREED_CSV), 2)
    spx_raw = _load_csv_points(SPX_PRICE_CSV)
    spx_points = _round_series(spx_raw, 2)
    us10y_points = _round_series(_load_csv_points(US10Y_CSV), 3)
    gauge = gauge_payload(fg_points)
    fg_stats = fg_stats_payload(fg_points, spx_points)

    # Valuation panel (section 08), built per index, switchable in the UI.
    qqq_pe = _round_series(_load_csv_points(QQQ_PE_CSV), 4)
    qqq_raw = _load_csv_points(QQQ_PRICE_CSV)
    qqq_price = _round_series(qqq_raw, 2)
    rsp_price = _round_series(_load_csv_points(RSP_PRICE_CSV), 3)
    qqew_price = _round_series(_load_csv_points(QQEW_PRICE_CSV), 3)
    breadth_rows = load_breadth_rows(BREADTH_CSV)
    ndx_breadth_rows = load_breadth_rows(NDX_BREADTH_CSV)
    breadth_quintiles = {
        index: {
            "b200": breadth_quintile_payload([(d, v) for d, _, v in rows if v is not None], prices),
            "b50": breadth_quintile_payload([(d, v) for d, v, _ in rows if v is not None], prices),
        }
        for index, rows, prices in (("sp500", breadth_rows, spx_raw), ("ndx", ndx_breadth_rows, qqq_raw))
    }
    positioning = positioning_payload(
        read_rows(CFTC_ES_CSV), read_rows(CFTC_NQ_CSV),
        read_rows(AAII_ALLOCATION_CSV), read_rows(AAII_SENTIMENT_CSV),
    )
    divergence = divergence_payload(spx_points, breadth_rows)
    valuation_spy = valuation_payload(spx_forward_pe, us10y_points)
    valuation_qqq = valuation_payload(qqq_pe, us10y_points)
    rsp_spy = ratio_series(rsp_price, spx_points)
    qqew_qqq = ratio_series(qqew_price, qqq_price)
    ratio_stats = {
        "rsp_spy": equal_weight_ratio_stats(rsp_spy),
        "qqew_qqq": equal_weight_ratio_stats(qqew_qqq),
    }
    ad_payload = advance_decline_payload(load_advance_decline_rows(SP500_AD_CSV), spx_points)
    vix_payload = vix_term_payload(
        *(_load_csv_points(p) for p in (VIX_CSV, VIX3M_CSV, VIX9D_CSV, VIX6M_CSV)),
        spx_raw,
    )

    # The page is dated by its P/E data; every other source is judged against it.
    latest_date_str = forward["latest_date"]
    status = load_status()
    signal_payload = vix_signals_payload()
    for key in ("v2", "u1"):
        result = signal_payload[key]["result"]
        for source in CARD_SOURCES[f"14_{key}"]:
            status["sources"].setdefault(source, {
                "ok": bool(result and result.state.as_of),
                "as_of": str(result.state.as_of) if result and result.state.as_of else None,
            })
    fresh = freshness(status, latest_date_str)
    fresh["cboe_vx"]["fixture"] = status["sources"]["cboe_vx"].get("fixture", False)
    dt = datetime.fromisoformat(latest_date_str)
    latest_label = dt.strftime("%B ") + str(dt.day) + dt.strftime(", %Y")

    # The exact brief the build-time model read, handed to the browser so the
    # "ask the table" panel is grounded in the same text — what the page shows
    # and what the model sees can never drift apart.
    brief_text, _, _ = table_brief(fams)
    chips_html, placeholder = ask_chips(forward["summary"])

    since = lambda pts: [p for p in pts if p[0] >= PRICE_VIEW_FROM]
    payload = json.dumps({
        "brief": brief_text,
        "forward": {"series": forward["series"]},
        "trailing": {"series": trailing["series"]} if trailing else None,
        "fg": {"points": _round_series(fg_points, 1)},
        "spx": {"points": since(spx_points)},
        "qqq": {"price": since(qqq_price), "pe": _round_series(qqq_pe, 2)},
        "us10y": _round_series(since(us10y_points), 2),
        "valuation": {"spy": valuation_spy, "qqq": valuation_qqq},
        "breadth": {
            "sp500": breadth_series(breadth_rows),
            "ndx": breadth_series(ndx_breadth_rows),
        },
        "breadth_quintiles": breadth_quintiles,
        "positioning": positioning,
        "divergence": divergence,
        "equal_weight": {
            "rsp_spy": _round_series(rsp_spy, 6),
            "qqew_qqq": _round_series(qqew_qqq, 6),
        },
        "advance_decline": ad_payload,
        "vix_term": {key: vix_payload[key] for key in ("points", "vix", "episodes", "snapshots")} if vix_payload else None,
    }, separators=(",", ":"))

    html = (TEMPLATE
        .replace("__DATA__", payload)
        .replace("__LATEST_ISO__", latest_date_str)
        .replace("__LATEST_LABEL__", latest_label)
        .replace("__STRIP_FORWARD__", forward["strip_html"])
        .replace("__STRIP_TRAILING__", trailing["strip_html"] if trailing else "")
        .replace("__TABLE_FORWARD__", render_table(forward["summary"], growth))
        .replace("__TABLE_TRAILING__", render_table(trailing["summary"], growth) if trailing else "")
        .replace("__MOVERS_FORWARD__", forward["movers_html"])
        .replace("__MOVERS_TRAILING__", trailing["movers_html"] if trailing else "")
        .replace("__FG_STATS__", render_fg_stats(fg_stats))
        .replace("__DIV_STATS__", render_divergence_stats(divergence))
        .replace("__RATIO_STATS__", render_equal_weight_stats(ratio_stats))
        .replace("__AD_READOUT__", render_advance_decline_readout(ad_payload))
        .replace("__VIX_READOUT__", render_vix_readout(vix_payload))
        .replace("__VIX_STATS__", render_vix_stats(vix_payload))
        .replace("__VIX_SIGNALS__", render_vix_signals(signal_payload, fresh))
        .replace("__BQ_STATS__", render_breadth_quintile_stats(breadth_quintiles))
        .replace("__POS_STATS__", render_positioning_stats(positioning))
        .replace("__STANDFIRST__", render_standfirst(standfirst(forward["summary"], fg_points[-1] if fg_points else None)))
        .replace("__INSIGHTS__", render_insights(forward["latest_date"]))
        .replace("__ASK_CHIPS__", chips_html)
        .replace("__ASK_PLACEHOLDER__", html_escape(placeholder, quote=True))
        .replace("__GAUGE__", render_gauge(gauge))
        .replace("__STALE_NOTE__", render_stale_note(fresh)))
    for card in CARD_SOURCES:
        html = html.replace(f"__ASOF_{card}__", render_asof(card, fresh))

    out = ROOT / "index.html"
    out.write_text(html)
    return out


def _fg_word(v):
    if v < 25:
        return "Extreme fear"
    if v < 45:
        return "Fear"
    if v <= 55:
        return "Neutral"
    if v <= 75:
        return "Greed"
    return "Extreme greed"


def render_gauge(g):
    if not g:
        return "<p style='color:var(--dim)'>Fear &amp; Greed data unavailable.</p>"
    cur = g["current"]["value"]
    pointer_pos = max(0, min(100, cur))
    tile_names = {"1W": "1 week", "1M": "1 month", "3M": "3 months", "1Y": "1 year"}
    tiles = (
        f'<div class="gauge-tile"><div class="gt-label">Now</div>'
        f'<div class="gt-val mono">{cur:.0f}</div></div>'
    )
    tiles += "".join(
        f'<div class="gauge-tile" title="{m["date"]}">'
        f'<div class="gt-label">{tile_names.get(m["label"], m["label"])}</div>'
        f'<div class="gt-val mono">{m["value"]:.0f}</div></div>'
        for m in g["markers"]
    )
    return f'''
<div class="gauge">
  <div class="gauge-big">
    <div class="gauge-num">{cur:.0f}</div>
    <div class="gauge-word mono">{g["current"]["date"]} · {_fg_word(cur)}</div>
  </div>
  <div class="gauge-right">
    <div class="gauge-bar">
      <span class="gauge-pointer" style="left:{pointer_pos:.2f}%" title="{g["current"]["date"]}"></span>
    </div>
    <div class="gauge-scale mono">
      <span>Extreme fear</span><span>Fear</span><span>Neutral</span><span>Greed</span><span>Extreme greed</span>
    </div>
    <div class="gauge-tiles">{tiles}</div>
  </div>
</div>
'''.strip()


TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Valuation &amp; Mood · AlphaLabX1</title>
<link rel="icon" href="favicon.ico" sizes="48x48">
<link rel="icon" href="favicon.svg" type="image/svg+xml">
<link rel="apple-touch-icon" href="apple-touch-icon.png">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:ital,wght@0,400;0,500;0,600;0,700;0,800;1,400;1,500&family=Spline+Sans+Mono:wght@400;500;600&display=swap" rel="stylesheet">
<script defer src="https://cdn.plot.ly/plotly-2.35.2.min.js"></script>
<style>
  :root {
    --bg:           #060608;
    --shell-border: #1E2026;
    --card:         rgba(22,24,31,0.55);
    --card-border:  rgba(255,255,255,0.07);
    --inset:        rgba(10,11,14,0.5);
    --inset-border: rgba(255,255,255,0.04);
    --hair:         rgba(255,255,255,0.08);
    --text:         #EDEEF0;
    --text-2:       #DDE0E5;
    --soft:         #9BA0AB;
    --lede:         #868A93;
    --dim:          #6B7078;
    --dimmer:       #565C64;
    --accent:       #8B7CF6;
    --accent-hi:    #9B8CFA;
    --magenta:      #D66AE0;
    --hot:          #F87171;
    --cold:         #34D399;
    --font-body: "Plus Jakarta Sans", -apple-system, system-ui, sans-serif;
    --font-mono: "Spline Sans Mono", ui-monospace, "SF Mono", monospace;
  }
  *, *::before, *::after { box-sizing: border-box; }
  html, body {
    margin: 0; padding: 0;
    background: var(--bg);
    color: var(--text);
    font-family: var(--font-body);
    font-size: 14px;
    line-height: 1.5;
    -webkit-font-smoothing: antialiased;
    -moz-osx-font-smoothing: grayscale;
  }
  body { padding: 48px 24px; }
  a { color: var(--accent); text-decoration: none; }
  a:hover { text-decoration: underline; }
  .mono { font-family: var(--font-mono); font-variant-numeric: tabular-nums; }

  /* ─────────────────── Shell + ambient blobs ─────────────────── */
  .shell {
    position: relative;
    max-width: 1180px;
    margin: 0 auto;
    overflow: hidden;
    border-radius: 28px;
    background: linear-gradient(158deg, #0D0F16 0%, #0B0C0E 48%, #140B18 100%);
    border: 1px solid var(--shell-border);
    box-shadow: 0 40px 80px -40px rgba(0,0,0,0.7);
  }
  .blobs { position: absolute; inset: 0; z-index: 0; overflow: hidden; pointer-events: none; }
  .blobs i { position: absolute; border-radius: 50%; }
  .blob-1 { top: -120px; left: 4%; width: 480px; height: 480px; background: radial-gradient(circle, #7C5CF0, transparent 66%); opacity: 0.42; filter: blur(40px); }
  .blob-2 { top: 12%; right: -110px; width: 540px; height: 540px; background: radial-gradient(circle, #2E8FA0, transparent 66%); opacity: 0.28; filter: blur(48px); }
  .blob-3 { top: 31%; left: 38%; width: 560px; height: 560px; background: radial-gradient(circle, #B04AD6, transparent 66%); opacity: 0.24; filter: blur(52px); }
  .blob-4 { top: 52%; left: -140px; width: 520px; height: 520px; background: radial-gradient(circle, #7C5CF0, transparent 66%); opacity: 0.22; filter: blur(48px); }
  .blob-5 { top: 71%; right: -130px; width: 560px; height: 560px; background: radial-gradient(circle, #2E8FA0, transparent 66%); opacity: 0.2; filter: blur(50px); }
  .blob-6 { bottom: -160px; left: 28%; width: 540px; height: 540px; background: radial-gradient(circle, #B04AD6, transparent 66%); opacity: 0.22; filter: blur(50px); }
  .inner {
    position: relative; z-index: 1;
    padding: 44px 44px 40px;
    display: flex; flex-direction: column; gap: 22px;
  }

  /* ─────────────────── Masthead ─────────────────── */
  .masthead {
    display: flex; justify-content: space-between; align-items: flex-end; gap: 28px;
    border-bottom: 1px solid var(--hair);
    padding-bottom: 24px;
  }
  .kicker {
    font-family: var(--font-mono);
    font-size: 11px; letter-spacing: 0.16em; text-transform: uppercase;
    color: #7A7F8A; margin: 0;
  }
  .wordmark {
    margin: 12px 0 0;
    font-size: clamp(38px, 5.5vw, 58px);
    font-weight: 800;
    letter-spacing: -0.03em;
    line-height: 0.98;
    color: var(--text);
  }
  .wordmark em {
    font-style: normal;
    background: linear-gradient(120deg, #9B8CFA, #D66AE0);
    -webkit-background-clip: text; background-clip: text;
    -webkit-text-fill-color: transparent;
  }
  .standfirst {
    margin: 16px 0 0;
    font-size: 17px; line-height: 1.55;
    color: var(--soft);
    max-width: 640px;
  }
  .standfirst time { color: var(--dim); }
  .stale-note {
    margin: 10px 0 0; font-family: var(--font-mono); font-size: 11.5px;
    letter-spacing: 0.02em; color: var(--hot); max-width: 640px;
  }
  .stale-banner {
    margin: 0; padding: 10px 14px; border-radius: 12px;
    border: 1px solid rgba(248,113,113,0.35); background: rgba(248,113,113,0.08);
    color: var(--hot); font-size: 13px; font-weight: 600;
  }
  .stale-banner[hidden] { display: none; }
  .masthead-side { text-align: right; flex: 0 0 auto; }

  /* ── Today's read, templated from the day's numbers. ── */
  .read {
    margin: 18px 0 0;
    padding: 2px 0 2px 16px;
    border-left: 2px solid rgba(139,124,246,0.5);
    max-width: 640px;
    animation: rise .6s ease-out .45s both;
  }
  .read-kicker {
    font-family: var(--font-mono);
    font-size: 9.5px; letter-spacing: 0.18em; text-transform: uppercase;
    color: var(--accent-hi);
    margin: 0 0 6px;
  }
  .read-body { margin: 0; font-size: 15px; line-height: 1.55; color: var(--text-2); }

  /* ─────────────────── Lens toggle ─────────────────── */
  .lens {
    display: inline-flex;
    background: rgba(255,255,255,0.05);
    border: 1px solid rgba(255,255,255,0.1);
    border-radius: 12px;
    padding: 4px; gap: 2px;
    backdrop-filter: blur(10px); -webkit-backdrop-filter: blur(10px);
  }
  .lens button {
    border: 0; background: transparent; cursor: pointer;
    padding: 8px 18px;
    border-radius: 8px;
    font-family: var(--font-body); font-size: 13px; font-weight: 700;
    color: var(--dim);
    transition: color .15s ease-out, background .15s ease-out;
  }
  .lens button:hover { color: var(--text); }
  .lens button.active {
    background: linear-gradient(120deg, #8B7CF6, #6C5CE7);
    color: #FFF;
  }
  .lens-note {
    font-family: var(--font-mono);
    font-size: 11px; color: var(--dim);
    margin-top: 10px;
  }
  body[data-lens="forward"]  .lens-note::before { content: "12-month analyst estimates"; }
  body[data-lens="trailing"] .lens-note::before { content: "reported TTM earnings"; }

  /* Show/hide views based on body data-lens */
  .view-trailing { display: none; }
  body[data-lens="trailing"] .view-forward { display: none; }
  body[data-lens="trailing"] .view-trailing { display: block; }

  /* ─────────────────── Cards + section heads ─────────────────── */
  .card {
    position: relative;
    background: var(--card);
    backdrop-filter: blur(20px); -webkit-backdrop-filter: blur(20px);
    border: 1px solid var(--card-border);
    border-radius: 22px;
    padding: 26px 30px;
  }
  .card:hover { z-index: 30; } /* tooltips escape sibling stacking contexts */
  .card-head {
    display: flex; justify-content: space-between; align-items: flex-start;
    gap: 24px; margin-bottom: 6px;
  }
  .card-title { display: flex; gap: 14px; align-items: baseline; min-width: 0; }
  .card-num { font-family: var(--font-mono); font-size: 12px; font-weight: 600; color: var(--accent); }
  .card h2 { margin: 0; font-size: 22px; font-weight: 800; letter-spacing: -0.02em; color: var(--text); }
  .lede { margin: 6px 0 0; font-size: 14px; line-height: 1.5; color: var(--lede); max-width: 640px; }
  .lede strong { color: var(--soft); font-weight: 600; }
  .card-aside {
    flex: 0 0 auto; text-align: right;
    font-family: var(--font-mono); font-size: 11px; color: var(--dim);
    white-space: nowrap; padding-top: 4px;
  }
  .asof { display: block; margin-top: 4px; color: var(--dimmer); }
  .asof.stale { color: var(--hot); }
  .lens-echo {
    display: inline-block;
    padding: 4px 10px;
    border: 1px solid var(--hair); border-radius: 8px;
    color: var(--soft); letter-spacing: 0.06em;
  }
  body[data-lens="forward"]  .lens-echo::before { content: "forward · daily"; }
  body[data-lens="trailing"] .lens-echo::before { content: "trailing · daily"; }

  /* ─────────────────── Controls: seg pills + outline buttons ─────────────────── */
  .chart-controls {
    display: flex; justify-content: space-between; align-items: center;
    gap: 10px; margin: 14px 0; flex-wrap: wrap;
  }
  .ctrl-group { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; max-width: 100%; }
  .seg {
    display: inline-flex;
    background: rgba(255,255,255,0.05);
    border: 1px solid rgba(255,255,255,0.08);
    border-radius: 10px;
    padding: 3px; gap: 2px;
  }
  .seg button {
    border: 0; background: transparent; cursor: pointer;
    padding: 6px 12px; border-radius: 7px;
    font-family: var(--font-mono); font-size: 11px; font-weight: 600;
    letter-spacing: 0.02em;
    color: var(--dim);
    transition: color .12s ease-out, background .12s ease-out;
  }
  .seg button:hover { color: var(--text); }
  .seg button.active { background: var(--accent); color: #0B0C0E; }
  .obtn {
    border: 1px solid rgba(255,255,255,0.1); background: transparent;
    color: var(--lede);
    padding: 6px 12px; border-radius: 8px;
    font-family: var(--font-mono); font-size: 11px; font-weight: 600;
    cursor: pointer;
    transition: color .12s ease-out, border-color .12s ease-out;
  }
  .obtn:hover { border-color: var(--accent); color: var(--text); }

  .chart-wrap {
    background: var(--inset);
    border: 1px solid var(--inset-border);
    border-radius: 14px;
    padding: 14px 16px 6px;
  }
  #chart, #mood-chart { width: 100%; height: 560px; }
  #val-chart { width: 100%; height: 760px; }
  #breadth-chart { width: 100%; height: 640px; }
  #div-chart { width: 100%; height: 560px; }
  #ratio-chart { width: 100%; height: 480px; }
  #ad-chart { width: 100%; height: 760px; }
  #vix-chart { width: 100%; height: 620px; }
  #vix-curve-chart { width: 100%; height: 300px; }
  #bq-chart { width: 100%; height: 420px; }
  #pos-chart { width: 100%; height: 800px; }
  #positioning-card button:disabled { cursor: default; opacity: 0.45; }

  /* ─────────────────── Strip (dot distribution) ─────────────────── */
  .strip-frame {
    position: relative;
    height: 240px;
    margin-top: 18px;
    background: var(--inset);
    border: 1px solid var(--inset-border);
    border-radius: 14px;
  }
  .strip-frame::before { /* baseline */
    content: ""; position: absolute; left: 24px; right: 24px; bottom: 34px;
    height: 1px; background: rgba(255,255,255,0.1);
  }
  .strip-frame::after { /* dashed median */
    content: ""; position: absolute; left: 50%; top: 16px; bottom: 34px; width: 1px;
    background: repeating-linear-gradient(rgba(255,255,255,0.12), rgba(255,255,255,0.12) 3px, transparent 3px, transparent 7px);
  }
  .strip-labels {
    position: absolute; left: 24px; right: 24px; bottom: 10px;
    display: flex; justify-content: space-between;
    font-family: var(--font-mono);
    font-size: 10px; font-weight: 600;
    letter-spacing: 0.08em; text-transform: uppercase;
    color: var(--dimmer);
  }
  .strip-pins { position: absolute; left: 24px; right: 24px; top: 18px; bottom: 34px; }
  .pin {
    position: absolute;
    transform: translateX(-50%);
    display: flex; flex-direction: column; align-items: center; gap: 5px;
    cursor: pointer;
    animation: pinIn 0.6s cubic-bezier(.2,.7,.2,1) both;
  }
  .pin-row-0 { top: 2px; }
  .pin-row-1 { top: 48px; }
  .pin-row-2 { top: 94px; }
  .pin-row-3 { top: 140px; }
  .pin-dot {
    width: 12px; height: 12px; border-radius: 50%;
    border: 2px solid #141518;
    box-shadow: 0 0 8px -1px rgba(0,0,0,0.6);
    transition: transform .15s ease-out;
  }
  .pin-label {
    font-family: var(--font-mono); font-size: 9.5px; font-weight: 600;
    letter-spacing: 0.04em;
    color: var(--dim);
    background: rgba(10,11,14,0.7);
    padding: 2px 6px; border-radius: 6px;
    white-space: nowrap;
    display: flex; gap: 5px; align-items: baseline;
    transition: color .15s ease-out, background .15s ease-out;
  }
  .pin-pct { font-size: 9px; font-weight: 400; color: var(--dimmer); font-variant-numeric: tabular-nums; }
  .pin:hover .pin-dot { transform: scale(1.45); }
  .pin:hover .pin-label { color: var(--text); background: rgba(139,124,246,0.2); }
  .strip-frame.highlighting .pin:not(.highlighted) { opacity: 0.22; }
  .strip-frame.highlighting .pin.highlighted .pin-dot { transform: scale(1.6); }

  /* ─────────────────── Rank table ─────────────────── */
  .rank-table { list-style: none; margin: 12px 0 0; padding: 0; }
  .rank-head, .row {
    display: grid;
    grid-template-columns: 34px 2.2fr 84px 74px 1.9fr 54px 120px;
    gap: 16px;
    align-items: center;
  }
  .rank-head {
    padding: 0 8px 10px;
    font-family: var(--font-mono);
    font-size: 10px; letter-spacing: 0.08em; text-transform: uppercase;
    color: var(--dim);
    border-bottom: 1px solid var(--hair);
  }
  .row {
    padding: 11px 8px;
    border-bottom: 1px solid rgba(255,255,255,0.05);
    border-radius: 10px;
    cursor: pointer;
    position: relative;
    animation: rowIn 0.45s ease-out both;
    transition: background .15s;
  }
  .row:last-child { border-bottom: 0; }
  .row:hover { background: rgba(255,255,255,0.04); }
  .row.is-index { background: rgba(139,124,246,0.12); }
  .row.is-index:hover { background: rgba(139,124,246,0.18); }
  .rank-num { font-family: var(--font-mono); font-size: 11px; color: var(--dimmer); font-variant-numeric: tabular-nums; }
  .name-col { display: flex; align-items: center; gap: 10px; min-width: 0; }
  .swatch { width: 9px; height: 9px; border-radius: 3px; flex: 0 0 9px; }
  .name {
    font-size: 15px; font-weight: 600; color: var(--text-2);
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .ticker { font-family: var(--font-mono); font-size: 10px; color: var(--dimmer); letter-spacing: 0.06em; }
  .val { font-size: 15px; font-weight: 600; text-align: right; color: var(--text); }
  .bar-col { position: relative; display: block; }
  .bar { position: relative; display: flex; align-items: center; height: 14px; width: 100%; }
  .bar::before {
    content: ""; position: absolute; left: 0; right: 0;
    height: 2px; border-radius: 2px; background: rgba(255,255,255,0.1);
  }
  .bar-fill { position: absolute; left: 0; height: 3px; border-radius: 2px; }
  .bar-marker {
    position: absolute;
    width: 12px; height: 12px; border-radius: 50%;
    border: 2px solid #141518;
    box-shadow: 0 0 6px rgba(0,0,0,0.5);
    transform: translateX(-50%);
  }
  .heat-mid  .bar-fill { background: linear-gradient(90deg, #A78BFA, #7C6CF0); }
  .heat-mid  .bar-marker { background: var(--accent); }
  .heat-hot  .bar-fill { background: linear-gradient(90deg, #FB9B8B, #F87171); }
  .heat-hot  .bar-marker { background: var(--hot); }
  .heat-cold .bar-fill { background: linear-gradient(90deg, #5EEAB4, #34D399); }
  .heat-cold .bar-marker { background: var(--cold); }
  .pct { font-size: 17px; font-weight: 800; text-align: right; letter-spacing: -0.01em; }
  .heat-mid  .pct { color: var(--accent); }
  .heat-hot  .pct { color: var(--hot); }
  .heat-cold .pct { color: var(--cold); }
  .range-col {
    font-family: var(--font-mono);
    font-size: 12px; color: var(--dim);
    display: flex; gap: 6px; justify-content: flex-end;
  }
  .range-col .sep { color: #3A3D45; }

  /* ─────────────────── Row / pin tooltips ─────────────────── */
  .row .tip {
    position: absolute;
    top: calc(100% - 2px); right: 0;
    width: 380px; max-width: calc(100vw - 80px);
    z-index: 50;
    background: linear-gradient(180deg, #1A1C25, #14161D);
    border: 1px solid rgba(255,255,255,0.1);
    border-radius: 16px;
    color: var(--text);
    padding: 18px 22px 20px;
    opacity: 0; pointer-events: none;
    transform: translateY(-4px);
    transition: opacity .16s ease-out, transform .16s ease-out;
    box-shadow: 0 24px 60px -12px rgba(0,0,0,0.7);
    text-align: left;
    cursor: default;
  }
  .row:hover .tip { opacity: 1; transform: translateY(0); pointer-events: auto; }
  .row:nth-last-child(-n+4) .tip { top: auto; bottom: calc(100% - 2px); transform: translateY(4px); }
  .row:nth-last-child(-n+4):hover .tip { transform: translateY(0); }
  .tip-def {
    font-size: 13.5px; line-height: 1.5;
    color: var(--soft);
    margin: 0 0 14px; padding-bottom: 14px;
    border-bottom: 1px solid var(--hair);
  }
  .tip-label {
    font-family: var(--font-mono); font-size: 9.5px;
    letter-spacing: 0.18em; text-transform: uppercase;
    color: var(--dimmer);
    margin: 0 0 8px;
  }
  .tip-holdings { list-style: none; padding: 0; margin: 0; display: grid; grid-template-columns: 1fr; gap: 5px; }
  .tip-holdings li { display: grid; grid-template-columns: 68px 1fr; gap: 14px; align-items: baseline; }
  .tip-tk { font-family: var(--font-mono); font-weight: 500; font-size: 11px; letter-spacing: 0.08em; color: var(--accent-hi); }
  .tip-nm { font-size: 13px; font-weight: 400; color: var(--text-2); }

  .pin-tip {
    position: absolute; top: calc(100% + 14px); left: 50%;
    transform: translate(-50%, -6px);
    width: 260px; max-width: calc(100vw - 60px);
    background: linear-gradient(180deg, #1A1C25, #14161D);
    border: 1px solid rgba(255,255,255,0.1);
    border-radius: 16px;
    color: var(--text);
    padding: 14px 16px 16px;
    opacity: 0; pointer-events: none;
    transition: opacity .16s ease-out, transform .16s ease-out;
    box-shadow: 0 24px 60px -12px rgba(0,0,0,0.7);
    z-index: 100; text-align: left;
  }
  .pin:hover .pin-tip { opacity: 1; transform: translate(-50%, 0); }
  .pin-tip-name { font-weight: 700; font-size: 15px; letter-spacing: -0.005em; margin: 0 0 6px; }
  .pin-tip-def {
    font-size: 12.5px; line-height: 1.45;
    color: var(--soft);
    margin: 0 0 12px; padding-bottom: 10px;
    border-bottom: 1px solid var(--hair);
  }
  .pin-tip-label {
    font-family: var(--font-mono); font-size: 9px;
    letter-spacing: 0.16em; text-transform: uppercase;
    color: var(--dimmer);
    margin: 0 0 6px;
  }
  .pin-tip .tip-holdings li { grid-template-columns: 54px 1fr; gap: 10px; }
  .pin-tip .tip-tk { font-size: 10px; }
  .pin-tip .tip-nm { font-size: 12px; }

  /* ─────────────────── Section 01 AI block ─────────────────── */
  .ai-grid {
    display: grid; grid-template-columns: 1fr 1fr; gap: 30px;
    margin-top: 26px; padding-top: 24px;
    border-top: 1px solid var(--hair);
  }
  .ai-col { min-width: 0; display: flex; flex-direction: column; }
  .ai-col-head {
    display: flex; justify-content: space-between; align-items: baseline;
    gap: 12px; margin-bottom: 16px; min-height: 20px;
  }
  .ai-label {
    font-family: var(--font-mono);
    font-size: 9.5px; letter-spacing: 0.18em; text-transform: uppercase;
    color: var(--accent-hi);
  }
  .ai-note {
    font-family: var(--font-mono); font-size: 10px;
    color: var(--dimmer); letter-spacing: 0.04em;
  }

  .findings { display: flex; flex-direction: column; gap: 18px; }
  .finding { padding-left: 14px; border-left: 2px solid rgba(139,124,246,0.5); }
  .finding h3 {
    margin: 0 0 6px; font-size: 14.5px; font-weight: 700;
    letter-spacing: -0.005em; color: var(--text);
  }
  .finding p { margin: 0; font-size: 13.5px; line-height: 1.55; color: var(--soft); }
  .findings-attr {
    margin: 4px 0 0;
    font-family: var(--font-mono); font-size: 10px;
    letter-spacing: 0.04em; color: var(--dimmer);
  }

  /* Ask panel */
  .ask {
    background: var(--inset);
    border: 1px solid var(--inset-border);
    border-radius: 14px;
    padding: 18px 20px 18px;
  }
  .ask-body {
    flex: 1; min-height: 150px; max-height: 340px; overflow-y: auto;
    display: flex; flex-direction: column; gap: 12px;
    margin-bottom: 14px;
  }
  .ask-intro, .ask-answer, .ask-q {
    font-size: 13.5px; line-height: 1.55;
    border-radius: 12px; padding: 13px 15px;
  }
  .ask-intro {
    color: var(--soft);
    background: rgba(255,255,255,0.03);
    border: 1px solid rgba(255,255,255,0.05);
  }
  .ask-q {
    align-self: flex-end; max-width: 85%;
    background: rgba(139,124,246,0.18);
    border: 1px solid rgba(139,124,246,0.28);
    color: var(--text);
    font-weight: 500;
  }
  .ask-answer {
    background: rgba(255,255,255,0.03);
    border: 1px solid rgba(255,255,255,0.06);
    color: var(--text-2);
  }
  .ask-answer.err { border-color: rgba(248,113,113,0.35); color: #F8A6A6; }
  .ask-answer p { margin: 0 0 9px; }
  .ask-answer p:last-child { margin-bottom: 0; }
  .ask-thinking { display: inline-flex; gap: 4px; align-items: center; }
  .ask-thinking i {
    width: 5px; height: 5px; border-radius: 50%;
    background: var(--accent); display: inline-block;
    animation: askPulse 1.1s ease-in-out infinite;
  }
  .ask-thinking i:nth-child(2) { animation-delay: .16s; }
  .ask-thinking i:nth-child(3) { animation-delay: .32s; }
  @keyframes askPulse { 0%,100% { opacity: .25; } 50% { opacity: 1; } }

  /* Opt-in web lookup: the fast answer is data-only, this goes to the web. */
  .ask-why {
    margin-top: 11px; padding-top: 10px;
    border-top: 1px solid rgba(255,255,255,0.07);
    display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
  }
  .ask-why button {
    border: 1px solid rgba(139,124,246,0.4); background: transparent;
    color: var(--accent-hi);
    padding: 5px 11px; border-radius: 8px;
    font-family: var(--font-mono); font-size: 10.5px; font-weight: 600;
    cursor: pointer; transition: background .12s, color .12s;
  }
  .ask-why button:hover { background: rgba(139,124,246,0.16); color: #FFF; }
  .ask-why span { font-family: var(--font-mono); font-size: 10px; color: var(--dimmer); }
  .ask-cites { margin: 10px 0 0; padding: 0; list-style: none; display: flex; flex-direction: column; gap: 5px; }
  .ask-cites li { font-size: 11.5px; line-height: 1.4; }
  .ask-cites a { color: var(--accent-hi); }
  .ask-src-label {
    font-family: var(--font-mono); font-size: 9px;
    letter-spacing: 0.16em; text-transform: uppercase;
    color: var(--dimmer); margin: 12px 0 0;
  }

  .ask-chips { display: flex; flex-wrap: wrap; gap: 7px; margin-bottom: 12px; }
  .ask-chips button {
    border: 1px solid rgba(255,255,255,0.1); background: rgba(255,255,255,0.02);
    color: var(--lede);
    padding: 6px 11px; border-radius: 8px;
    font-family: var(--font-mono); font-size: 10.5px;
    cursor: pointer; text-align: left;
    transition: border-color .12s, color .12s;
  }
  .ask-chips button:hover { border-color: var(--accent); color: var(--text); }

  .ask-form { display: flex; gap: 8px; }
  .ask-form input {
    flex: 1; min-width: 0;
    background: rgba(255,255,255,0.04);
    border: 1px solid rgba(255,255,255,0.1);
    border-radius: 10px;
    padding: 10px 13px;
    color: var(--text);
    font-family: var(--font-body); font-size: 13.5px;
  }
  .ask-form input::placeholder { color: var(--dimmer); }
  .ask-form input:focus { outline: none; border-color: var(--accent); }
  .ask-form button {
    flex: 0 0 auto;
    background: linear-gradient(120deg, #8B7CF6, #6C5CE7);
    border: 0; border-radius: 10px;
    color: #FFF; font-family: var(--font-body); font-size: 13px; font-weight: 700;
    padding: 10px 20px; cursor: pointer;
  }
  .ask-form button:disabled { opacity: .5; cursor: default; }

  /* ─────────────────── Movers ─────────────────── */
  .mv-table { list-style: none; margin: 12px 0 0; padding: 0; }
  .mv-head, .mv-row {
    display: grid;
    grid-template-columns: 2.2fr 54px 1.9fr 74px 74px;
    gap: 16px;
    align-items: center;
  }
  .mv-head {
    padding: 0 8px 10px;
    font-family: var(--font-mono);
    font-size: 10px; letter-spacing: 0.08em; text-transform: uppercase;
    color: var(--dim);
    border-bottom: 1px solid var(--hair);
  }
  .mv-row {
    padding: 10px 8px;
    border-bottom: 1px solid rgba(255,255,255,0.05);
    border-radius: 10px;
    cursor: pointer;
    animation: rowIn 0.45s ease-out both;
    transition: background .15s;
  }
  .mv-row:hover { background: rgba(255,255,255,0.04); }
  .mv-row:last-child { border-bottom: 0; }
  .mv-now { font-size: 13px; text-align: right; color: var(--soft); font-variant-numeric: tabular-nums; }
  .mv-bar { position: relative; height: 14px; display: block; }
  .mv-bar::before {
    content: ""; position: absolute; left: 0; right: 0; top: 6px;
    height: 2px; border-radius: 2px; background: rgba(255,255,255,0.08);
  }
  .mv-bar::after {
    content: ""; position: absolute; left: 50%; top: 1px; bottom: 1px; width: 1px;
    background: rgba(255,255,255,0.22);
  }
  .mv-fill { position: absolute; top: 5px; height: 4px; border-radius: 2px; }
  .mv-fill.up { background: linear-gradient(90deg, #FB9B8B, #F87171); }
  .mv-fill.dn { background: linear-gradient(90deg, #34D399, #5EEAB4); }
  .mv-d { font-size: 15px; font-weight: 700; text-align: right; font-variant-numeric: tabular-nums; }
  .mv-d.up { color: var(--hot); }
  .mv-d.dn { color: var(--cold); }
  .mv-d.flat { color: var(--dim); }
  .mv-d1m { font-size: 12.5px; font-weight: 600; }

  /* ─────────────────── Implied-growth column ─────────────────── */
  .grw { font-size: 13px; font-weight: 600; text-align: right; font-variant-numeric: tabular-nums; }
  .grw.pos { color: var(--cold); }
  .grw.neg { color: var(--hot); }
  .grw.na { color: var(--dimmer); }

  /* ─────────────────── Conditional-returns table ─────────────────── */
  .sig-wrap { overflow-x: auto; margin-top: 16px; }
  .sig-table { width: 100%; border-collapse: collapse; font-family: var(--font-mono); min-width: 540px; }
  .sig-table th {
    text-align: right; padding: 0 10px 10px;
    font-size: 10px; letter-spacing: 0.08em; text-transform: uppercase;
    color: var(--dim); font-weight: 600;
    border-bottom: 1px solid var(--hair);
  }
  .sig-table th:first-child { text-align: left; }
  .sig-table td {
    padding: 13px 10px; text-align: right;
    border-bottom: 1px solid rgba(255,255,255,0.05);
    font-size: 14px; color: var(--text-2);
    font-variant-numeric: tabular-nums;
    vertical-align: top;
  }
  .sig-table tr:last-child td { border-bottom: 0; }
  .sig-table td:first-child {
    text-align: left; font-family: var(--font-body);
    font-weight: 600; font-size: 14px; color: var(--text-2);
  }
  .sig-cond-sub { display: block; font-family: var(--font-mono); font-size: 10.5px; font-weight: 400; color: var(--dim); margin-top: 3px; }
  .sig-med { font-weight: 700; }
  .sig-med.pos { color: var(--cold); }
  .sig-med.neg { color: var(--hot); }
  .sig-win { display: block; font-size: 10.5px; color: var(--dim); margin-top: 3px; }
  .sig-base td { opacity: 0.75; }
  .bq-today { background: rgba(139,124,246,0.12); }
  .sig-table .bq-today td:first-child { color: var(--accent-hi); }
  [data-bq-stats] td { white-space: nowrap; }
  .div-stats .sig-table { min-width: 0; }
  .div-stats .sig-base-cell { opacity: 0.75; }
  .div-note { font-family: var(--font-mono); font-size: 10.5px; color: var(--dim); margin: 10px 0 0; }
  .ratio-table { min-width: 0; }
  .ad-readout {
    display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px;
    margin-top: 16px;
  }
  .vix-readout { grid-template-columns: repeat(4, 1fr); }
  .signal-badge { font: 12px var(--font-mono); border: 1px solid var(--hair); border-radius: 20px; padding: 6px 12px; }
  .signal-armed { color: var(--cold); }
  .signal-signal, .signal-exit_due, .signal-cover_due, .signal-near_trigger, .signal-near_target { color: var(--hot); border-color: currentColor; }
  .signal-watch, .signal-short { color: var(--cold); }
  .signal-action { color: var(--text); line-height: 1.6; }
  .vix-readout .vix-episode { font-size: 13px; line-height: 1.6; }
  #vix-stats caption { text-align: left; caption-side: bottom; padding-top: 12px; line-height: 1.6; }
  .ad-readout > div {
    background: rgba(255,255,255,0.03); border: 1px solid var(--hair);
    border-radius: 10px; padding: 12px 14px;
  }
  .ad-readout span, .ad-readout small {
    display: block; font-family: var(--font-mono); color: var(--dim);
    font-size: 10px; line-height: 1.4;
  }
  .ad-readout strong {
    display: block; margin: 4px 0 2px; color: var(--text);
    font-family: var(--font-mono); font-size: 20px;
  }

  /* ─────────────────── Gauge (Fear & Greed) ─────────────────── */
  .gauge { display: flex; align-items: center; gap: 40px; margin-top: 20px; }
  .gauge-big { text-align: center; flex: 0 0 auto; }
  .gauge-num {
    font-size: 76px; font-weight: 800; line-height: 0.9; letter-spacing: -0.03em;
    background: linear-gradient(120deg, #9B8CFA, #D66AE0);
    -webkit-background-clip: text; background-clip: text;
    -webkit-text-fill-color: transparent;
  }
  .gauge-word {
    font-size: 11px; font-weight: 600;
    letter-spacing: 0.1em; text-transform: uppercase;
    color: var(--accent-hi);
    margin-top: 8px;
  }
  .gauge-right { flex: 1; min-width: 0; padding-top: 22px; }
  .gauge-bar {
    position: relative; height: 14px; border-radius: 8px;
    background: linear-gradient(90deg, #2E8B6E, #8FC9A0, #E0C97A, #E09A5A, #D6503C);
    box-shadow: inset 0 1px 3px rgba(0,0,0,0.4);
  }
  .gauge-pointer {
    position: absolute; top: -26px;
    width: 2px; height: 30px;
    background: var(--text);
    transform: translateX(-50%);
    animation: gaugeDrop 0.8s cubic-bezier(.2,.6,.3,1.2) both .2s;
  }
  .gauge-pointer::before {
    content: ""; position: absolute; top: -7px; left: 50%;
    transform: translateX(-50%);
    border-left: 6px solid transparent; border-right: 6px solid transparent;
    border-top: 8px solid var(--text);
  }
  .gauge-scale {
    display: flex; justify-content: space-between;
    font-size: 10px; letter-spacing: 0.06em; text-transform: uppercase;
    color: var(--dim);
    margin-top: 6px;
  }
  .gauge-tiles { display: flex; gap: 14px; margin-top: 18px; }
  .gauge-tile {
    flex: 1; text-align: center;
    background: rgba(255,255,255,0.04);
    border: 1px solid rgba(255,255,255,0.07);
    border-radius: 10px;
    padding: 10px;
  }
  .gt-label { font-size: 11px; color: var(--dim); font-weight: 600; }
  .gt-val { font-size: 18px; font-weight: 700; color: var(--text); }

  @keyframes gaugeDrop {
    from { opacity: 0; transform: translateX(-50%) translateY(-10px); }
    to   { opacity: 1; transform: translateX(-50%) translateY(0); }
  }

  /* ─────────────────── Footer ─────────────────── */
  footer {
    display: flex; justify-content: space-between; align-items: baseline;
    gap: 10px; flex-wrap: wrap;
    font-family: var(--font-mono);
    font-size: 10.5px; letter-spacing: 0.06em; text-transform: uppercase;
    color: var(--dim);
    border-top: 1px solid var(--hair);
    padding-top: 18px; margin-top: 4px;
  }
  footer .left { display: flex; gap: 12px; flex-wrap: wrap; }
  footer .dot { color: #3A3D45; }
  footer strong { color: var(--soft); font-weight: 600; }

  /* ─────────────────── Animations ─────────────────── */
  @keyframes rise { from { opacity: 0; transform: translateY(14px); } to { opacity: 1; transform: translateY(0); } }
  @keyframes pinIn { from { opacity: 0; transform: translateX(-50%) translateY(-8px); } to { opacity: 1; transform: translateX(-50%) translateY(0); } }
  @keyframes rowIn { from { opacity: 0; } to { opacity: 1; } }
  .kicker        { animation: rise .55s ease-out .00s both; }
  .wordmark      { animation: rise .80s cubic-bezier(.2,.6,.2,1) .10s both; }
  .standfirst    { animation: rise .60s ease-out .35s both; }
  .masthead-side { animation: rise .50s ease-out .55s both; }

  @media (max-width: 900px) {
    body { padding: 16px 10px; }
    .shell { border-radius: 20px; }
    .inner { padding: 24px 18px 24px; gap: 16px; }
    .masthead { flex-direction: column; align-items: flex-start; }
    .masthead-side { text-align: left; }
    .card { padding: 20px 16px; border-radius: 18px; }
    .card-head { flex-direction: column; gap: 8px; }
    .card-aside { text-align: left; padding-top: 0; }
    .rank-head, .row { grid-template-columns: 26px 1.6fr 60px 1fr 40px; gap: 10px; }
    .rank-head > *:nth-child(4), .row > *:nth-child(4),
    .rank-head > *:nth-child(7), .row > *:nth-child(7) { display: none; }
    .ai-grid { grid-template-columns: 1fr; gap: 24px; }
    .ask { padding: 16px 14px; }
    .ask-body { max-height: none; }
    .ask-chips button { font-size: 10px; }
    .mv-head, .mv-row { grid-template-columns: 1.6fr 1fr 48px; gap: 10px; }
    .mv-head > *:nth-child(2), .mv-row > *:nth-child(2),
    .mv-head > *:nth-child(5), .mv-row > *:nth-child(5) { display: none; }
    .name { font-size: 13px; }
    .val { font-size: 13px; }
    .pct { font-size: 15px; }
    .gauge { flex-direction: column; gap: 24px; align-items: stretch; }
    .gauge-right { padding-top: 30px; }
    .gauge-tiles { flex-wrap: wrap; }
    .gauge-tile { flex: 1 1 40%; }
    .gauge-scale span:nth-child(even) { display: none; }
    /* strip: dots only — labels collide at percentile spacing on narrow screens */
    .strip-frame { height: 150px; }
    .pin-label { display: none; }
    .pin-row-0 { top: 6px; }
    .pin-row-1 { top: 34px; }
    .pin-row-2 { top: 62px; }
    .pin-row-3 { top: 90px; }
    .strip-labels { font-size: 9px; }
    .strip-labels span:nth-child(2) { display: none; }
    #div-chart { height: 440px; }
    .div-stats .sig-table td, .div-stats .sig-table td:first-child { font-size: 12.5px; padding: 11px 6px; }
  }
  @media (max-width: 520px) {
    .chart-wrap { padding: 10px 6px 4px; }
    .chart-controls .seg button { padding: 5px 8px; font-size: 10px; }
    #ratio-chart { height: 390px; }
    #ad-chart { height: 600px; }
    #pos-chart { height: 680px; }
    .pos-table { min-width: 0; }
    .pos-table th, .pos-table td, .pos-table td:first-child { padding: 9px 3px; font-size: 11px; }
    .pos-table th { font-size: 10px; letter-spacing: 0; }
    .pos-table .sig-med { white-space: nowrap; }
    #vix-chart { height: 500px; }
    .ratio-table th, .ratio-table td, .ratio-table td:first-child { padding: 9px 4px; font-size: 10.5px; }
    .ratio-table .sig-cond-sub { display: none; }
    .ad-readout { grid-template-columns: 1fr; }
  }
</style>
</head>
<body data-lens="forward">

<div class="shell">
  <div class="blobs">
    <i class="blob-1"></i><i class="blob-2"></i><i class="blob-3"></i>
    <i class="blob-4"></i><i class="blob-5"></i><i class="blob-6"></i>
  </div>

  <div class="inner">
    <p class="stale-banner" id="stale-banner" hidden></p>
    <!-- ═══ Masthead ═══ -->
    <header class="masthead">
      <div>
        <p class="kicker">AlphaLabX1 — Internal Research · Vol. II</p>
        <h1 class="wordmark">Valuation <em>&amp; Mood</em></h1>
        <p class="standfirst">The S&amp;P 500 and its eleven sectors, seen through two P/E lenses — and the market's mood, plotted against the price beneath it. <time>Updated __LATEST_LABEL__.</time></p>
        __STALE_NOTE__
        __STANDFIRST__
      </div>
      <div class="masthead-side">
        <div class="lens" id="lens">
          <button data-lens="forward" class="active">Forward</button>
          <button data-lens="trailing">Trailing</button>
        </div>
        <div class="lens-note"></div>
      </div>
    </header>

    <!-- ═══ 01. Dot distribution ═══ -->
    <section class="card">
      <div class="card-head">
        <div class="card-title">
          <span class="card-num">01</span>
          <div>
            <h2>Where everyone stands today</h2>
            <p class="lede">Each dot is a sector's current P/E placed as a percentile of its own trailing five years. <strong>Right is expensive.</strong> A reading of 50 sits on the sector's own five-year median.</p>
          </div>
        </div>
        <div class="card-aside"><span class="lens-echo"></span>__ASOF_01__</div>
      </div>

      <div class="view-forward">
        <div class="strip-frame" id="strip-forward" data-family="forward">
          <div class="strip-pins">__STRIP_FORWARD__</div>
          <div class="strip-labels"><span>Cheap vs own 5y</span><span>Median</span><span>Expensive vs own 5y</span></div>
        </div>
      </div>

      <div class="view-trailing">
        <div class="strip-frame" id="strip-trailing" data-family="trailing">
          <div class="strip-pins">__STRIP_TRAILING__</div>
          <div class="strip-labels"><span>Cheap vs own 5y</span><span>Median</span><span>Expensive vs own 5y</span></div>
        </div>
      </div>

      <div class="ai-grid">
        <div class="ai-col">
          <div class="ai-col-head">
            <span class="ai-label">Machine read · both lenses</span>
          </div>
          __INSIGHTS__
        </div>

        <div class="ai-col ask" id="ask">
          <div class="ai-col-head">
            <span class="ai-label">Ask the table</span>
            <span class="ai-note">grounded in this page's data</span>
          </div>
          <div class="ask-body" id="ask-body">
            <div class="ask-intro" id="ask-intro">
              I've read both P/E tables — 12 sectors, current multiples, five-year
              percentiles and one-week / one-month drift. Ask me anything about what's
              rich, what's cheap, and where the two lenses disagree.
            </div>
          </div>
          <div class="ask-chips" id="ask-chips">__ASK_CHIPS__</div>
          <form class="ask-form" id="ask-form">
            <input id="ask-input" type="text" autocomplete="off"
                   placeholder="__ASK_PLACEHOLDER__" aria-label="Ask about the table">
            <button type="submit" id="ask-send">Ask</button>
          </form>
        </div>
      </div>
    </section>

    <!-- ═══ 02. Rank table ═══ -->
    <section class="card">
      <div class="card-head">
        <div class="card-title">
          <span class="card-num">02</span>
          <div>
            <h2>Five-year rank</h2>
            <p class="lede">Sectors ordered richest → cheapest against their own history. <strong>Click any row</strong> to isolate it on the chart below.</p>
          </div>
        </div>
        <div class="card-aside"><span class="lens-echo"></span>__ASOF_02__</div>
      </div>

      <div class="view-forward">
        <ul class="rank-table" data-family="forward">
          <li class="rank-head">
            <span></span><span>Sector</span><span style="text-align:right">P/E</span>
            <span style="text-align:right" title="Trailing P/E ÷ forward P/E − 1: the next-12-month earnings growth analyst estimates imply">Impl. growth</span>
            <span>5y percentile</span>
            <span style="text-align:right">Rank</span><span style="text-align:right">5y range</span>
          </li>
          __TABLE_FORWARD__
        </ul>
      </div>

      <div class="view-trailing">
        <ul class="rank-table" data-family="trailing">
          <li class="rank-head">
            <span></span><span>Sector</span><span style="text-align:right">P/E</span>
            <span style="text-align:right" title="Trailing P/E ÷ forward P/E − 1: the next-12-month earnings growth analyst estimates imply">Impl. growth</span>
            <span>5y percentile</span>
            <span style="text-align:right">Rank</span><span style="text-align:right">5y range</span>
          </li>
          __TABLE_TRAILING__
        </ul>
      </div>
    </section>

    <!-- ═══ 03. Movers ═══ -->
    <section class="card">
      <div class="card-head">
        <div class="card-title">
          <span class="card-num">03</span>
          <div>
            <h2>What moved</h2>
            <p class="lede">Each sector's five-year percentile against where it stood one week and one month ago, biggest richward drift first. <strong>Red grows right — getting richer;</strong> green grows left — getting cheaper.</p>
          </div>
        </div>
        <div class="card-aside"><span class="lens-echo"></span>__ASOF_03__</div>
      </div>

      <div class="view-forward">
        <ul class="mv-table">
          <li class="mv-head">
            <span>Sector</span><span style="text-align:right">Now</span><span>1w swing</span>
            <span style="text-align:right">Δ 1w</span><span style="text-align:right">Δ 1m</span>
          </li>
          __MOVERS_FORWARD__
        </ul>
      </div>

      <div class="view-trailing">
        <ul class="mv-table">
          <li class="mv-head">
            <span>Sector</span><span style="text-align:right">Now</span><span>1w swing</span>
            <span style="text-align:right">Δ 1w</span><span style="text-align:right">Δ 1m</span>
          </li>
          __MOVERS_TRAILING__
        </ul>
      </div>
    </section>

    <!-- ═══ 04. Historical chart ═══ -->
    <section class="card">
      <div class="card-head">
        <div class="card-title">
          <span class="card-num">04</span>
          <div>
            <h2>Historical path</h2>
            <p class="lede">Forward view shows 12-month analyst estimates; trailing view uses reported TTM earnings — both daily since 2003 (Real Estate 2016, Communication Services 2018; forward Financials from 2016, since the source is broken before). The percentile view replots every series as its rolling five-year rank, 0–100. The Y axis auto-scales to whichever window and series are visible.</p>
          </div>
        </div>
        <div class="card-aside"><span class="lens-echo"></span>__ASOF_04__</div>
      </div>
      <div class="chart-controls">
        <div class="ctrl-group">
        <div class="seg">
          <button data-view="pe" class="active">P/E</button>
          <button data-view="pct">5y percentile</button>
        </div>
        <div class="seg">
          <button data-range="all">All</button>
          <button data-range="10y">10Y</button>
          <button data-range="5y" class="active">5Y</button>
          <button data-range="3y">3Y</button>
          <button data-range="1y">1Y</button>
          <button data-range="ytd">YTD</button>
        </div>
        </div>
        <div class="ctrl-group">
          <button class="obtn" id="only-index">Index</button>
          <button class="obtn" id="only-sectors">Sectors</button>
          <button class="obtn" id="show-all">Reset</button>
        </div>
      </div>
      <div class="chart-wrap"><div id="chart"></div></div>
    </section>

    <!-- ═══ 05. Fear & Greed gauge ═══ -->
    <section class="card">
      <div class="card-head">
        <div class="card-title">
          <span class="card-num">05</span>
          <div>
            <h2>Sentiment, at a glance</h2>
            <p class="lede">CNN's Fear &amp; Greed index, read off MacroMicro, reduces the market's mood to a single 0–100 reading. Under 25 is panicked fear; over 75 is euphoric greed.</p>
          </div>
        </div>
        <div class="card-aside">Composite · 0–100__ASOF_05__</div>
      </div>
      __GAUGE__
    </section>

    <!-- ═══ 06. F&G vs SPY chart ═══ -->
    <section class="card">
      <div class="card-head">
        <div class="card-title">
          <span class="card-num">06</span>
          <div>
            <h2>Mood against price</h2>
            <p class="lede">Sentiment on the left axis, SPY on the right. Bear phases bottom with fear readings below 25; tops tend to coincide with extreme-greed plateaus — not coincidence, but also not a tradable signal on its own.</p>
          </div>
        </div>
        <div class="card-aside">Dual axis · shared X__ASOF_06__</div>
      </div>
      <div class="chart-controls">
        <div class="seg">
          <button data-mood-range="all">All</button>
          <button data-mood-range="10y">10Y</button>
          <button data-mood-range="5y" class="active">5Y</button>
          <button data-mood-range="3y">3Y</button>
          <button data-mood-range="1y">1Y</button>
          <button data-mood-range="ytd">YTD</button>
        </div>
      </div>
      <div class="chart-wrap"><div id="mood-chart"></div></div>
    </section>

    <!-- ═══ 07. F&G conditional forward returns ═══ -->
    <section class="card">
      <div class="card-head">
        <div class="card-title">
          <span class="card-num">07</span>
          <div>
            <h2>Has the mood meant anything?</h2>
            <p class="lede">SPY price return (ex-dividends) 3, 6, and 12 months after each daily Fear &amp; Greed reading. <strong>Descriptive, not a strategy:</strong> windows overlap heavily, the sample starts in 2021 and spans a single cycle — one bear market, one long bull run.</p>
          </div>
        </div>
        <div class="card-aside">Median · % positive__ASOF_07__</div>
      </div>
      __FG_STATS__
    </section>

    <!-- ═══ 08. Valuation: price, multiple, and yield gap ═══ -->
    <section class="card">
      <div class="card-head">
        <div class="card-title">
          <span class="card-num">08</span>
          <div>
            <h2>Are we expensive?</h2>
            <p class="lede">Three stacked panels on one time axis. Top: the ETF price (SPY or QQQ). Middle: its index's forward P/E against the 20th–80th percentile band of the trailing five years, plus a 200-day moving average. Bottom: forward earnings yield (1 ÷ forward P/E) next to the 10-year Treasury yield, with bars showing the spread — bars near zero mean stocks no longer offer much premium over bonds.</p>
          </div>
        </div>
        <div class="card-aside">3 panels · shared X__ASOF_08__</div>
      </div>
      <div class="chart-controls">
        <div class="ctrl-group">
          <div class="seg">
            <button data-val-index="spy" class="active">SPY</button>
            <button data-val-index="qqq">QQQ</button>
          </div>
          <div class="seg">
            <button data-val-range="all">All</button>
            <button data-val-range="10y">10Y</button>
            <button data-val-range="5y" class="active">5Y</button>
            <button data-val-range="3y">3Y</button>
            <button data-val-range="1y">1Y</button>
            <button data-val-range="ytd">YTD</button>
          </div>
        </div>
      </div>
      <div class="chart-wrap"><div id="val-chart"></div></div>
    </section>

    <!-- ═══ 09. Breadth vs price ═══ -->
    <section class="card">
      <div class="card-head">
        <div class="card-title">
          <span class="card-num">09</span>
          <div>
            <h2>Is the rally broad?</h2>
            <p class="lede">Top: SPY and QQQ, each rebased to 100 at the start of the visible window. Bottom: the share of S&amp;P 500 or Nasdaq-100 stocks trading above their 50-day and 200-day moving averages. Watch for divergence. An index pushing to new highs while fewer of its stocks join in means a handful of large names carry the move.</p>
          </div>
        </div>
        <div class="card-aside">2 panels · shared X__ASOF_09__</div>
      </div>
      <div class="chart-controls">
        <div class="seg">
          <button data-breadth-index="sp500" class="active">S&amp;P 500</button>
          <button data-breadth-index="ndx">Nasdaq-100</button>
        </div>
        <div class="seg">
          <button data-breadth-range="all">All</button>
          <button data-breadth-range="10y">10Y</button>
          <button data-breadth-range="5y" class="active">5Y</button>
          <button data-breadth-range="3y">3Y</button>
          <button data-breadth-range="1y">1Y</button>
          <button data-breadth-range="ytd">YTD</button>
        </div>
      </div>
      <div class="chart-wrap"><div id="breadth-chart"></div></div>
    </section>

    <!-- ═══ 10. Price against participation ═══ -->
    <section class="card">
      <div class="card-head">
        <div class="card-title">
          <span class="card-num">10</span>
          <div>
            <h2>Price against participation</h2>
            <p class="lede">Each dot is one trading day since 2006. Across: how far SPY stood below its 52-week high. Up: the share of S&amp;P 500 stocks above their 200-day or 50-day average. Color: SPY's price return over the next three months, an open circle where that is not yet known. The dotted box in the corner is the divergence from section 09, an index near its high with fewer than half its stocks joining in. The table compares what followed those days with what followed any day. Windows overlap, so read it as a description, not a signal.</p>
          </div>
        </div>
        <div class="card-aside">Daily · next 3 months__ASOF_10__</div>
      </div>
      <div class="chart-controls">
        <div class="seg">
          <button data-div-measure="b200" class="active">% above 200-day</button>
          <button data-div-measure="b50">% above 50-day</button>
        </div>
      </div>
      <div class="chart-wrap"><div id="div-chart"></div></div>
      __DIV_STATS__
    </section>

    <!-- ═══ 11. Equal weight against cap weight ═══ -->
    <section class="card">
      <div class="card-head">
        <div class="card-title">
          <span class="card-num">11</span>
          <div>
            <h2>Equal weight against cap weight</h2>
            <p class="lede">These are price ratios. They ignore dividends and expense ratios, so slow drift is partly mechanical. A rising line means the average stock is beating the cap-weighted index and the rally is broadening. A falling line means the mega caps lead.</p>
          </div>
        </div>
        <div class="card-aside">Rebased ratios · start = 100__ASOF_11__</div>
      </div>
      <div class="chart-controls">
        <div class="seg">
          <button data-ratio-range="all">All</button>
          <button data-ratio-range="10y">10Y</button>
          <button data-ratio-range="5y" class="active">5Y</button>
          <button data-ratio-range="3y">3Y</button>
          <button data-ratio-range="1y">1Y</button>
          <button data-ratio-range="ytd">YTD</button>
        </div>
      </div>
      <div class="chart-wrap"><div id="ratio-chart"></div></div>
      __RATIO_STATS__
    </section>

    <!-- ═══ 12. Advancers and decliners ═══ -->
    <section class="card">
      <div class="card-head">
        <div class="card-title">
          <span class="card-num">12</span>
          <div>
            <h2>Advancers and decliners</h2>
            <p class="lede">History starts in 2025-10 and grows daily. S&amp;P 500 member counts come from MacroMicro. An oscillator below its own 10th percentile describes a broad washout in participation. It is context, not a signal.</p>
          </div>
        </div>
        <div class="card-aside">3 panels · shared X__ASOF_12__</div>
      </div>
      <div class="chart-controls">
        <div class="seg">
          <button data-ad-range="3m">3M</button>
          <button data-ad-range="6m">6M</button>
          <button data-ad-range="all" class="active">All</button>
        </div>
      </div>
      <div class="chart-wrap"><div id="ad-chart"></div></div>
      __AD_READOUT__
    </section>

    <!-- ═══ 13. VIX term structure ═══ -->
    <section class="card" id="vix-card">
      <div class="card-head">
        <div class="card-title">
          <span class="card-num">13</span>
          <div>
            <h2>VIX term structure</h2>
            <p class="lede">Top: SPY with its 200-day average. Middle: VIX, the 30-day implied volatility of the S&amp;P 500. Bottom: VIX divided by VIX3M (3-month). Above 1 the curve is inverted: near-term fear exceeds longer-term. Shaded bands mark inverted sessions on SPY and VIX. History, not a signal.</p>
          </div>
        </div>
        <div class="card-aside">VIX (Cboe) · SPY (Koyfin)__ASOF_13__</div>
      </div>
      <div class="chart-controls">
        <div class="seg">
          <button data-vix-range="1y">1Y</button>
          <button data-vix-range="3y" class="active">3Y</button>
          <button data-vix-range="5y">5Y</button>
          <button data-vix-range="all">All</button>
        </div>
      </div>
      <div class="chart-wrap"><div id="vix-chart"></div></div>
      __VIX_READOUT__
      <p class="div-note">Implied volatility by tenor · latest, 5 sessions earlier, 21 sessions earlier. Each line is labelled with its date; missing tenors are skipped.</p>
      <div class="chart-wrap"><div id="vix-curve-chart"></div></div>
      __VIX_STATS__
    </section>

    <section class="card" id="vix-signals-card">
      <div class="card-head">
        <div class="card-title">
          <span class="card-num">14</span>
          <div>
            <h2>VIX spread signals</h2>
            <p class="lede">Daily rule outputs, not advice. Difference is the first contract minus the second.</p>
          </div>
        </div>
        <div class="card-aside">VX · Cboe · UVXY · Koyfin__ASOF_14__</div>
      </div>
      __VIX_SIGNALS__
    </section>

    <!-- ═══ 15. Forward returns by breadth quintile ═══ -->
    <section class="card" id="breadth-quintile-card">
      <div class="card-head">
        <div class="card-title">
          <span class="card-num">15</span>
          <div>
            <h2>Forward returns by breadth quintile</h2>
            <p class="lede" id="bq-lede">We split trading days since <span id="bq-start"></span> into fifths by the share of index members above their moving average. Bars show the average price return of <span id="bq-ticker"></span> over the next 1, 3, 6 and 12 months. The windows overlap, so this describes history and gives no trading signal.
              <span id="bq-history"><a href="https://ceritypartners.com/insights/does-the-u-s-equity-market-suffer-from-bad-breadth/">LPL Research’s 1991–2023 chart</a> showed an average 12-month loss for the lowest fifth, but since 2006 only readings from 2007–08 averaged a loss, and most other low readings were followed by gains.</span>
            </p>
          </div>
        </div>
        <div class="card-aside">Daily · price returns__ASOF_15__</div>
      </div>
      <div class="chart-controls">
        <div class="seg">
          <button data-bq-index="sp500" class="active">S&amp;P 500</button>
          <button data-bq-index="ndx">Nasdaq-100</button>
        </div>
        <div class="seg">
          <button data-bq-measure="b200" class="active">% above 200-day</button>
          <button data-bq-measure="b50">% above 50-day</button>
        </div>
      </div>
      <div class="chart-wrap"><div id="bq-chart"></div></div>
      __BQ_STATS__
    </section>

    <!-- ═══ 16. Positioning ═══ -->
    <section class="card" id="positioning-card">
      <div class="card-head">
        <div class="card-title">
          <span class="card-num">16</span>
          <div>
            <h2>Positioning: institutions and individuals</h2>
            <p class="lede">BofA’s Fund Manager Survey isn’t public. The closest public measures are the CFTC’s weekly tally of asset managers’ net long positions in index futures and AAII’s surveys of individual investors. Futures positions include hedges, so the pace of change matters more than the level. These historical readings don’t give a trading signal.</p>
          </div>
        </div>
        <div class="card-aside">Weekly · monthly__ASOF_16__</div>
      </div>
      <div id="pos-view" hidden>
        <div class="chart-controls">
          <div class="seg" role="group" aria-label="CFTC futures contract">
            <button data-pos-index="es" class="active">S&amp;P 500</button>
            <button data-pos-index="nq">Nasdaq-100</button>
          </div>
          <div class="seg" role="group" aria-label="Positioning date range">
            <button data-pos-range="3y">3Y</button>
            <button data-pos-range="5y" class="active">5Y</button>
            <button data-pos-range="10y">10Y</button>
            <button data-pos-range="all">All</button>
          </div>
        </div>
        <div class="chart-wrap"><div id="pos-chart"></div></div>
      </div>
      __POS_STATS__
    </section>

    <!-- ═══ Footer ═══ -->
    <footer>
      <div class="left">
        <span><strong>AlphaLabX1</strong> — internal research</span>
        <span class="dot">·</span>
        <span>P/E &amp; prices · Koyfin</span>
        <span class="dot">·</span>
        <span>CNN Fear &amp; Greed, breadth, member counts · MacroMicro</span>
        <span class="dot">·</span>
        <span>VIX term structure · Cboe</span>
        <span class="dot">·</span>
        <span>Futures positions · CFTC</span>
        <span class="dot">·</span>
        <span>AAII surveys · MacroMicro</span>
      </div>
      <span>as of __LATEST_ISO__ · 5-year window</span>
    </footer>
  </div>
</div>

<script>
// Plotly loads with defer; deferred scripts run before DOMContentLoaded.
document.addEventListener("DOMContentLoaded", () => {
const DATA = __DATA__;
const LATEST = "__LATEST_ISO__";

(function staleBanner() {
  const t = new Date();
  const days = (Date.UTC(t.getFullYear(), t.getMonth(), t.getDate()) - Date.parse(LATEST)) / 864e5;
  if (days <= 4) return;
  const el = document.getElementById("stale-banner");
  el.textContent = `Data not refreshed since __LATEST_LABEL__.`;
  el.hidden = false;
})();

// ═══ Shared utilities ═══
// Start of a range-button window ("all" | "ytd" | "<n>y" | "<n>m"), never before the
// series' first date.
function rangeStart(key, firstDate) {
  const now = new Date(LATEST), first = new Date(firstDate);
  let start;
  if (key === "all") start = first;
  else if (key === "ytd") start = new Date(Date.UTC(now.getUTCFullYear(), 0, 1));
  else {
    start = new Date(now);
    if (key.endsWith("m")) start.setUTCMonth(start.getUTCMonth() - parseInt(key, 10));
    else start.setUTCFullYear(start.getUTCFullYear() - parseInt(key, 10));
  }
  return start < first ? first : start;
}

// A double-click reset refits x only; route it through the "All" button so
// the y axes refit to the full window too.
function selectRange(attr, key, apply) {
  document.querySelectorAll(`[${attr}]`).forEach(b => b.classList.toggle("active", b.getAttribute(attr) === key));
  apply(key);
}
function prepareFamily(f) {
  if (!f || !f.series) return null;
  f.series.forEach(s => { s._t = s.points.map(p => Date.parse(p[0])); });
  return f;
}
prepareFamily(DATA.forward);
prepareFamily(DATA.trailing);

// Rolling 5y percentile of each point within its own trailing window,
// mirroring compute_5y in build_html.py. Lazy — computed on first use of the
// percentile view, then cached on the series object.
function computePctSeries(s) {
  if (s._pct) return s._pct;
  const pts = s.points, ts = s._t;
  const WINDOW = 1825 * 86400e3, MIN_SPAN = 365 * 86400e3;
  const win = [];   // sorted window values
  const idx = [];   // window point indices, oldest first
  const out = [];
  for (let i = 0; i < pts.length; i++) {
    const v = pts[i][1];
    let lo = 0, hi = win.length;
    while (lo < hi) { const m = (lo + hi) >> 1; if (win[m] <= v) lo = m + 1; else hi = m; }
    win.splice(lo, 0, v);
    idx.push(i);
    const cutoff = ts[i] - WINDOW;
    while (ts[idx[0]] < cutoff) {
      const ov = pts[idx.shift()][1];
      let l = 0, h = win.length;
      while (l < h) { const m = (l + h) >> 1; if (win[m] < ov) l = m + 1; else h = m; }
      win.splice(l, 1);
    }
    if (ts[i] - ts[idx[0]] < MIN_SPAN) continue;
    let le = 0, he = win.length;
    while (le < he) { const m = (le + he) >> 1; if (win[m] <= v) le = m + 1; else he = m; }
    out.push([pts[i][0], Math.round(le / win.length * 1000) / 10]);
  }
  s._pct = out;
  return out;
}

function makeTraces(family) {
  const pctView = chartView === "pct";
  return family.series.map(s => {
    const pts = pctView ? computePctSeries(s) : s.points;
    return {
      x: pts.map(p => p[0]),
      y: pts.map(p => p[1]),
      type: "scattergl",
      mode: "lines",
      name: s.name,
      line: { color: s.color, width: s.isIndex ? 2.6 : 1.4 },
      opacity: s.isIndex ? 1 : 0.85,
      hovertemplate: "<b>" + s.name + "</b>  %{y:" + (pctView ? ".1f" : ".2f") + "}<extra></extra>",
      visible: true,
      meta: s.id,
    };
  });
}

const MONO = '"Spline Sans Mono", monospace';
const BODY = '"Plus Jakarta Sans", sans-serif';
const TICK_FONT = { family: MONO, size: 10, color: "#6B7078" };

const baseLayout = {
  margin: { l: 56, r: 20, t: 10, b: 44 },
  hovermode: "x unified",
  hoverlabel: {
    font: { family: MONO, size: 11, color: "#EDEEF0" },
    bgcolor: "#16181F", bordercolor: "rgba(255,255,255,0.15)",
  },
  xaxis: {
    showgrid: false, linecolor: "rgba(255,255,255,0.12)", tickcolor: "rgba(255,255,255,0.25)",
    tickfont: TICK_FONT,
    type: "date",
  },
  yaxis: {
    gridcolor: "rgba(255,255,255,0.06)", zeroline: false,
    tickfont: TICK_FONT,
    tickcolor: "rgba(255,255,255,0.25)",
    title: { text: "P/E", font: { family: BODY, size: 11, color: "#6B7078" }, standoff: 14 },
  },
  legend: { orientation: "h", y: -0.18, font: { family: MONO, size: 10, color: "#9BA0AB" } },
  paper_bgcolor: "rgba(0,0,0,0)", plot_bgcolor: "rgba(0,0,0,0)",
  font: { family: BODY, size: 11, color: "#9BA0AB" },
};

const chartConfig = { displaylogo: false, responsive: true, modeBarButtonsToRemove: ["lasso2d", "select2d", "autoScale2d"] };

// ═══ Section 04 chart with lens / view switching ═══
let currentLens = "forward";
let currentRange = "5y";
let chartView = "pe";   // "pe" | "pct"
let soloId = null;

function yRangeForWindow(startMs, endMs) {
  if (chartView === "pct") return null;  // pct view keeps a fixed 0-100 axis
  const family = DATA[currentLens];
  if (!family) return null;
  const gd = document.getElementById("chart");
  const visMap = {};
  (gd.data || []).forEach((t, i) => { visMap[i] = t.visible !== "legendonly" && t.visible !== false; });
  let lo = Infinity, hi = -Infinity;
  family.series.forEach((s, i) => {
    if (!visMap[i]) return;
    const ts = s._t, pts = s.points;
    for (let j = 0; j < pts.length; j++) {
      const t = ts[j];
      if (t < startMs || t > endMs) continue;
      const v = pts[j][1];
      if (v == null || v < 0 || v > 80) continue;
      if (v < lo) lo = v;
      if (v > hi) hi = v;
    }
  });
  if (!isFinite(lo) || !isFinite(hi)) return null;
  const pad = Math.max((hi - lo) * 0.06, 0.5);
  return [Math.max(0, lo - pad), hi + pad];
}

let _skipRelayout = false;
function applyRange(key) {
  currentRange = key;
  const now = new Date(LATEST);
  const family = DATA[currentLens];
  const first = family ? family.series.map(s => s.points[0][0]).sort()[0] : LATEST;
  const start = rangeStart(key, first);
  const yr = yRangeForWindow(start.getTime(), now.getTime());
  const upd = {
    "xaxis.range": [start.toISOString().slice(0,10), now.toISOString().slice(0,10)],
    "xaxis.autorange": false,
  };
  if (yr) { upd["yaxis.range"] = yr; upd["yaxis.autorange"] = false; }
  _skipRelayout = true;
  Plotly.relayout("chart", upd).then(() => { _skipRelayout = false; });
}

function renderChart() {
  const family = DATA[currentLens];
  if (!family) return Promise.resolve();
  const traces = makeTraces(family);
  const layout = JSON.parse(JSON.stringify(baseLayout));
  if (chartView === "pct") {
    layout.yaxis.title.text = "5y percentile";
    layout.yaxis.range = [0, 102];
    layout.yaxis.autorange = false;
    layout.yaxis.tickvals = [0, 25, 50, 75, 100];
    layout.shapes = [
      { type: "line", xref: "paper", x0: 0, x1: 1, yref: "y", y0: 50, y1: 50,
        line: { color: "rgba(255,255,255,0.18)", width: 1, dash: "dot" } },
    ];
  }
  return Plotly.react("chart", traces, layout, chartConfig).then(() => applyRange(currentRange));
}

function applySolo() {
  if (soloId == null) return;
  const family = DATA[currentLens];
  if (!family) return;
  const idx = family.series.findIndex(s => s.id === soloId);
  if (idx < 0) { soloId = null; return; }
  const vis = family.series.map((_, i) => i === idx ? true : "legendonly");
  Plotly.restyle("chart", { visible: vis }).then(rescaleY);
}

// ═══ URL hash state: #lens=trailing&view=pct&range=3y&solo=20523 ═══
const VALID_RANGES = ["all", "10y", "5y", "3y", "1y", "ytd"];
function updateHash() {
  const parts = [];
  if (currentLens !== "forward") parts.push("lens=" + currentLens);
  if (chartView !== "pe") parts.push("view=" + chartView);
  if (currentRange !== "5y") parts.push("range=" + currentRange);
  if (soloId != null) parts.push("solo=" + soloId);
  history.replaceState(null, "", parts.length ? "#" + parts.join("&") : location.pathname + location.search);
}
(function initFromHash() {
  const h = new URLSearchParams(location.hash.slice(1));
  if (h.get("lens") === "trailing" && DATA.trailing) {
    currentLens = "trailing";
    document.body.setAttribute("data-lens", "trailing");
    document.querySelectorAll(".lens button").forEach(b => b.classList.toggle("active", b.dataset.lens === "trailing"));
  }
  if (h.get("view") === "pct") {
    chartView = "pct";
    document.querySelectorAll("[data-view]").forEach(b => b.classList.toggle("active", b.dataset.view === "pct"));
  }
  const r = h.get("range");
  if (r && VALID_RANGES.includes(r)) {
    currentRange = r;
    document.querySelectorAll("[data-range]").forEach(b => b.classList.toggle("active", b.dataset.range === r));
  }
  const solo = parseInt(h.get("solo") || "", 10);
  if (!isNaN(solo)) soloId = solo;
})();

renderChart().then(applySolo);

document.querySelectorAll("[data-view]").forEach(btn => {
  btn.addEventListener("click", () => {
    if (btn.dataset.view === chartView) return;
    chartView = btn.dataset.view;
    document.querySelectorAll("[data-view]").forEach(b => b.classList.toggle("active", b === btn));
    renderChart().then(applySolo);
    updateHash();
  });
});

function rescaleY() {
  if (chartView === "pct") return;
  const gd = document.getElementById("chart");
  const xr = gd.layout.xaxis.range;
  if (!xr || xr.length !== 2) return;
  const startMs = typeof xr[0] === "string" ? Date.parse(xr[0]) : +xr[0];
  const endMs = typeof xr[1] === "string" ? Date.parse(xr[1]) : +xr[1];
  const yr = yRangeForWindow(startMs, endMs);
  if (!yr) return;
  _skipRelayout = true;
  Plotly.relayout("chart", { "yaxis.range": yr, "yaxis.autorange": false }).then(() => { _skipRelayout = false; });
}

document.getElementById("chart").on("plotly_relayout", () => { if (_skipRelayout) return; rescaleY(); });

document.querySelectorAll("[data-range]").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("[data-range]").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    applyRange(btn.dataset.range);
    updateHash();
  });
});

function setVisible(fn) {
  const family = DATA[currentLens];
  if (!family) return;
  const vis = family.series.map(s => fn(s) ? true : "legendonly");
  Plotly.restyle("chart", { visible: vis }).then(rescaleY);
}
document.getElementById("only-index").addEventListener("click", () => { soloId = null; updateHash(); setVisible(s => s.isIndex); });
document.getElementById("only-sectors").addEventListener("click", () => { soloId = null; updateHash(); setVisible(s => !s.isIndex); });
document.getElementById("show-all").addEventListener("click", () => { soloId = null; updateHash(); setVisible(() => true); });

// ═══ Lens toggle ═══
document.querySelectorAll(".lens button").forEach(btn => {
  btn.addEventListener("click", () => {
    const newLens = btn.dataset.lens;
    if (newLens === currentLens) return;
    if (newLens === "trailing" && !DATA.trailing) return;
    currentLens = newLens;
    document.body.setAttribute("data-lens", newLens);
    document.querySelectorAll(".lens button").forEach(b => b.classList.toggle("active", b === btn));
    renderChart().then(applySolo);
    wireSectorInteractions();
    updateHash();
  });
});

// ═══ Strip / row interactivity (re-wire after lens switch for visible family only) ═══
function wireSectorInteractions() {
  // Pin entrance + hover
  document.querySelectorAll(".pin").forEach((pin, i) => {
    pin.style.animationDelay = (0.3 + (i % 12) * 0.04) + "s";
    const id = parseInt(pin.dataset.id, 10);
    pin.onmouseenter = () => soloViaStrip(id);
    pin.onmouseleave = () => unsoloViaStrip();
    pin.onclick = () => stickSolo(id);
  });
  // Row click
  document.querySelectorAll(".row:not(.rank-head)").forEach((row, i) => {
    row.style.animationDelay = (0.1 + (i % 12) * 0.03) + "s";
    const id = parseInt(row.dataset.id, 10);
    row.onclick = () => stickSolo(id);
  });
  // Movers row click
  document.querySelectorAll(".mv-row").forEach((row, i) => {
    row.style.animationDelay = (0.1 + (i % 12) * 0.03) + "s";
    const id = parseInt(row.dataset.id, 10);
    row.onclick = () => stickSolo(id);
  });
}
wireSectorInteractions();

function soloViaStrip(id) {
  document.querySelectorAll(".strip-frame").forEach(el => el.classList.add("highlighting"));
  document.querySelectorAll(".pin").forEach(p => {
    p.classList.toggle("highlighted", parseInt(p.dataset.id, 10) === id);
  });
  const family = DATA[currentLens];
  if (family) {
    const op = family.series.map(s => s.id === id ? 1 : 0.12);
    Plotly.restyle("chart", { opacity: op });
  }
}
function unsoloViaStrip() {
  document.querySelectorAll(".strip-frame").forEach(el => el.classList.remove("highlighting"));
  document.querySelectorAll(".pin").forEach(p => p.classList.remove("highlighted"));
  const family = DATA[currentLens];
  if (family) Plotly.restyle("chart", { opacity: family.series.map(s => s.isIndex ? 1 : 0.85) });
}
function stickSolo(id) {
  const family = DATA[currentLens];
  if (!family) return;
  const idx = family.series.findIndex(s => s.id === id);
  if (idx < 0) return;
  soloId = id;
  const vis = family.series.map((_, i) => i === idx ? true : "legendonly");
  Plotly.restyle("chart", { visible: vis, opacity: family.series.map(() => 1) }).then(rescaleY);
  document.getElementById("chart").scrollIntoView({ behavior: "smooth", block: "center" });
  updateHash();
}

// ═══ Section 01: ask the table ═══
// Two stages by design. The default answer is written only from DATA.brief —
// the same text the build-time model read — which is fast, costs ~$0.0002 and
// cannot cite anything the page does not contain. A web lookup costs ~90x that
// and pulls in claims this page cannot check, so it stays behind a click.
(function askPanel() {
  const form = document.getElementById("ask-form");
  if (!form || !DATA.brief) return;
  const input = document.getElementById("ask-input");
  const send = document.getElementById("ask-send");
  const body = document.getElementById("ask-body");
  const intro = document.getElementById("ask-intro");
  const chips = document.getElementById("ask-chips");

  const ENDPOINT = "https://coreservices-proxy.ycczkl91.workers.dev/v1/chat/completions";
  const MODELS = ["~deepseek/deepseek-v4-flash-latest", "openai/gpt-5.6-luna-pro"];
  const MACHINE_ID = "forward-pe-viewer-web";

  const GROUND_RULES =
    "You answer questions about one specific table of S&P 500 sector valuations.\n\n" +
    "The table below is your only source. Quote its figures exactly; never " +
    "compute new ones. If the answer is not in the table, say so in one " +
    "sentence and stop — do not guess and do not fall back on general " +
    "knowledge about these companies.\n\n" +
    "Two to four sentences. Dry and concrete. No hedging, no disclaimers, no " +
    "advice, and never suggest buying or selling anything.\n\n" +
    "THE TABLE:\n" + DATA.brief;

  const WEB_RULES =
    "You explain what actually happened in the market to produce a reading the " +
    "reader is looking at.\n\n" +
    "You MUST search the web and report what you find there. Do not restate " +
    "the figures — the reader already has them on screen. Lead with the cause: " +
    "earnings, guidance, policy, rates, a specific event. Name companies and " +
    "dates where the reporting supports it.\n\n" +
    "Three sentences at most. If the reporting is thin or contradictory, say " +
    "that plainly instead of manufacturing a tidy story.\n\n" +
    "No advice, no price targets, never suggest buying or selling.\n\n" +
    "Reference only — the on-screen table:\n" + DATA.brief;

  let busy = false;

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function scroll() { body.scrollTop = body.scrollHeight; }

  // Models emit markdown even when told not to. Escape everything, then allow
  // exactly one construct back in: **bold**. Nothing else survives as markup.
  function inline(raw) {
    const esc = raw
      // Web answers trail each claim with ([domain](url)); the sources are
      // listed under the answer, so drop them from the prose.
      .replace(/\s*\(\[[^\]]*\]\([^)]*\)\)/g, "")
      .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    return esc
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s.,;:)]|$)/g, "$1$2");
  }

  function paragraphs(node, text) {
    const chunks = text.split(/\n{2,}/).map(c => c.trim()).filter(Boolean);
    (chunks.length ? chunks : [text]).forEach(chunk => {
      const p = document.createElement("p");
      p.innerHTML = inline(chunk);
      node.appendChild(p);
    });
  }

  async function callModel(system, question, plugins) {
    let lastErr;
    for (const model of MODELS) {
      const payload = {
        model,
        messages: [
          { role: "system", content: system },
          { role: "user", content: question },
        ],
        max_tokens: 700,
        temperature: 0.3,
      };
      // See commentary.py: this model's reasoning does not converge on these
      // prompts and returns nothing at any budget unless it is switched off.
      if (model.indexOf("~deepseek/") === 0) payload.reasoning = { enabled: false };
      if (plugins) payload.plugins = plugins;
      let resp;
      try {
        resp = await fetch(ENDPOINT, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-Machine-ID": MACHINE_ID },
          body: JSON.stringify(payload),
        });
      } catch (e) {
        throw new Error("Could not reach the model service.");
      }
      if (resp.status === 429) throw new Error("QUOTA");
      if (!resp.ok) {
        // A model the proxy has not allow-listed 400s; try the next one.
        lastErr = new Error("The model service returned " + resp.status + ".");
        continue;
      }
      const data = await resp.json();
      if (data.error) { lastErr = new Error(String(data.error)); continue; }
      const msg = (data.choices && data.choices[0] && data.choices[0].message) || {};
      return { text: (msg.content || "").trim(), annotations: msg.annotations || [] };
    }
    throw lastErr || new Error("No model available.");
  }

  function addWhy(answerNode, question, answerText) {
    const wrap = el("div", "ask-why");
    const btn = el("button", null, "Look up why →");
    btn.type = "button";
    const note = el("span", "searches the web · slower");
    note.textContent = "searches the web · slower";
    wrap.appendChild(btn);
    wrap.appendChild(note);
    answerNode.appendChild(wrap);

    btn.addEventListener("click", async () => {
      if (busy) return;
      busy = true;
      wrap.innerHTML = "";
      const dots = el("div", "ask-thinking");
      dots.innerHTML = "<i></i><i></i><i></i>";
      wrap.appendChild(dots);
      scroll();
      try {
        // Re-aim the question at the world. Forwarding the original wording
        // gets the table restated, because that is what it asked for.
        const webQuestion =
          "A reader is looking at a sector-valuation dashboard and asked: \"" +
          question + "\"\n\nThe on-screen answer was:\n" + answerText +
          "\n\nSearch recent news and explain what actually drove this in the " +
          "market over the past weeks or months.";
        const r = await callModel(WEB_RULES, webQuestion, [{ id: "web", max_results: 4 }]);
        wrap.innerHTML = "";
        paragraphs(wrap, r.text || "Nothing conclusive turned up.");
        const cites = (r.annotations || [])
          .map(a => a && a.url_citation).filter(Boolean);
        if (cites.length) {
          wrap.appendChild(el("p", "ask-src-label", "Sources"));
          const ul = el("ul", "ask-cites");
          cites.slice(0, 4).forEach(c => {
            const li = document.createElement("li");
            const a = document.createElement("a");
            a.href = c.url; a.target = "_blank"; a.rel = "noopener noreferrer";
            a.textContent = c.title || c.url;
            li.appendChild(a);
            ul.appendChild(li);
          });
          wrap.appendChild(ul);
        } else {
          // The web plugin does not always return annotations. Without them
          // there is nothing for the reader to check, and saying so is the
          // only honest option.
          wrap.appendChild(el("p", "ask-src-label", "No sources returned — unverified"));
        }
      } catch (e) {
        wrap.innerHTML = "";
        wrap.appendChild(el("p", null,
          e.message === "QUOTA"
            ? "Daily lookup limit reached — the answer above still stands."
            : "The lookup failed. The answer above still stands."));
      } finally {
        busy = false;
        scroll();
      }
    });
  }

  async function ask(question) {
    if (busy || !question.trim()) return;
    busy = true;
    send.disabled = true;
    if (intro && intro.parentNode) intro.remove();
    if (chips) chips.style.display = "none";

    body.appendChild(el("div", "ask-q", question));
    const answer = el("div", "ask-answer");
    const dots = el("div", "ask-thinking");
    dots.innerHTML = "<i></i><i></i><i></i>";
    answer.appendChild(dots);
    body.appendChild(answer);
    scroll();

    try {
      const r = await callModel(GROUND_RULES, question);
      answer.innerHTML = "";
      const text = r.text || "No answer came back.";
      paragraphs(answer, text);
      addWhy(answer, question, text);
    } catch (e) {
      answer.innerHTML = "";
      answer.classList.add("err");
      answer.appendChild(el("p", null,
        e.message === "QUOTA"
          ? "This dashboard's shared monthly question limit is used up. The findings on the left are generated at build time and are unaffected."
          : e.message));
    } finally {
      busy = false;
      send.disabled = false;
      scroll();
    }
  }

  form.addEventListener("submit", e => {
    e.preventDefault();
    const q = input.value.trim();
    if (!q) return;
    input.value = "";
    ask(q);
  });
  if (chips) {
    chips.querySelectorAll("button").forEach(b => {
      b.addEventListener("click", () => ask(b.dataset.q));
    });
  }
})();

// ═══ Section 06: F&G vs SPY dual-axis chart ═══
(function renderMoodChart() {
  const fg = DATA.fg.points;
  if (!fg.length) return;
  const spx = DATA.spx.points.filter(p => p[0] >= fg[0][0]);

  const moodTraces = [
    {
      x: spx.map(p => p[0]),
      y: spx.map(p => p[1]),
      type: "scattergl", mode: "lines",
      name: "SPY",
      line: { color: "#A78BFA", width: 2.4 },
      fill: "tozeroy", fillcolor: "rgba(139,124,246,0.10)",
      yaxis: "y2",
      hovertemplate: "<b>SPY</b>  %{y:.2f}<extra></extra>",
    },
    {
      x: fg.map(p => p[0]),
      y: fg.map(p => p[1]),
      type: "scattergl", mode: "lines",
      name: "Fear & Greed",
      line: { color: "#F87171", width: 1.3 },
      opacity: 0.8,
      yaxis: "y",
      hovertemplate: "<b>F&G</b>  %{y:.1f}<extra></extra>",
    },
  ];
  const moodLayout = Object.assign({}, baseLayout, {
    margin: Object.assign({}, baseLayout.margin, { r: 56 }),
    yaxis: {
      gridcolor: "rgba(255,255,255,0.06)", zeroline: false,
      tickfont: TICK_FONT,
      tickcolor: "rgba(255,255,255,0.25)",
      title: { text: "Fear & Greed", font: { family: BODY, size: 11, color: "#F87171" }, standoff: 14 },
      range: [0, 100],
      tickvals: [0, 25, 50, 75, 100],
    },
    yaxis2: {
      overlaying: "y", side: "right",
      gridcolor: "rgba(0,0,0,0)", zeroline: false,
      tickfont: TICK_FONT,
      tickcolor: "rgba(255,255,255,0.25)",
      title: { text: "SPY", font: { family: BODY, size: 11, color: "#A78BFA" }, standoff: 14 },
    },
    shapes: [
      { type: "line", xref: "paper", x0: 0, x1: 1, yref: "y", y0: 25, y1: 25, line: { color: "rgba(52,211,153,0.55)", width: 1, dash: "dot" } },
      { type: "line", xref: "paper", x0: 0, x1: 1, yref: "y", y0: 75, y1: 75, line: { color: "rgba(248,113,113,0.55)", width: 1, dash: "dot" } },
    ],
  });
  Plotly.newPlot("mood-chart", moodTraces, moodLayout, chartConfig).then(gd => {
    applyMoodRange("5y");
    gd.on("plotly_relayout", ev => { if (ev["xaxis.autorange"]) selectRange("data-mood-range", "all", applyMoodRange); });
  });

  function applyMoodRange(key) {
    const now = new Date(LATEST);
    const start = rangeStart(key, fg[0][0]);
    const startStr = start.toISOString().slice(0,10);
    const endStr = now.toISOString().slice(0,10);
    let lo = Infinity, hi = -Infinity;
    const startMs = start.getTime(), endMs = now.getTime();
    for (let j = 0; j < spx.length; j++) {
      const t = Date.parse(spx[j][0]);
      if (t < startMs || t > endMs) continue;
      const v = spx[j][1];
      if (v < lo) lo = v;
      if (v > hi) hi = v;
    }
    const upd = {
      "xaxis.range": [startStr, endStr],
      "xaxis.autorange": false,
    };
    if (isFinite(lo)) {
      const pad = (hi - lo) * 0.05;
      upd["yaxis2.range"] = [lo - pad, hi + pad];
      upd["yaxis2.autorange"] = false;
    }
    Plotly.relayout("mood-chart", upd);
  }

  document.querySelectorAll("[data-mood-range]").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-mood-range]").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      applyMoodRange(btn.dataset.moodRange);
    });
  });
})();

// ═══ Section 08: Are we expensive, 3-panel valuation chart (SPY / QQQ toggle) ═══
(function renderValuationChart() {
  if (!DATA.valuation || !DATA.valuation.spy) return;
  const spyPe = DATA.forward.series.find(s => s.id === 20052);

  const TITLE_FONT = { family: BODY, size: 11 };

  const xs = (pts) => pts.map(p => p[0]);
  const ys = (pts) => pts.map(p => p[1]);

  let currentIndex = "spy";
  let currentRange = "5y";

  // Every panel starts where the index's forward P/E does, so a reset
  // (double-click) lands on the same window as "All".
  const cache = {};
  function valOf(idx) {
    if (cache[idx]) return cache[idx];
    const pe = idx === "qqq" ? DATA.qqq.pe : spyPe.points;
    const from = pe[0][0];
    const price = idx === "qqq" ? DATA.qqq.price : DATA.spx.points;
    return (cache[idx] = Object.assign({}, DATA.valuation[idx], {
      pe,
      ey: pe.map(p => [p[0], Math.round(10000 / p[1]) / 100]),
      us10y: DATA.us10y.filter(p => p[0] >= from),
      price: price.filter(p => p[0] >= from),
    }));
  }
  function priceLabel(idx) { return idx === "qqq" ? "QQQ" : "SPY"; }

  function buildTraces(idx) {
    const v = valOf(idx);
    const price = v.price;
    return [
      // ───── Panel 1: Index price (log) ─────
      {
        x: xs(price), y: ys(price),
        type: "scattergl", mode: "lines",
        name: priceLabel(idx),
        line: { color: "#A78BFA", width: 1.8 },
        yaxis: "y", xaxis: "x",
        hovertemplate: "<b>" + priceLabel(idx) + "</b> %{y:.2f}<extra></extra>",
      },
      // ───── Panel 2: forward P/E + 5Y rolling P20/P80 band + 200d SMA ─────
      {
        x: xs(v.band_p80), y: ys(v.band_p80),
        type: "scatter", mode: "lines",
        name: "5Y P80", line: { color: "rgba(0,0,0,0)", width: 0 },
        yaxis: "y2", xaxis: "x", showlegend: false,
        hovertemplate: "P80 %{y:.2f}<extra></extra>",
      },
      {
        x: xs(v.band_p20), y: ys(v.band_p20),
        type: "scatter", mode: "lines",
        name: "5Y P20–P80 band",
        line: { color: "rgba(0,0,0,0)", width: 0 },
        fill: "tonexty", fillcolor: "rgba(139,124,246,0.18)",
        yaxis: "y2", xaxis: "x",
        hovertemplate: "P20 %{y:.2f}<extra></extra>",
      },
      {
        x: xs(v.sma200), y: ys(v.sma200),
        type: "scattergl", mode: "lines",
        name: "200d SMA",
        line: { color: "#D66AE0", width: 1.2, dash: "dash" },
        yaxis: "y2", xaxis: "x",
        hovertemplate: "SMA200 %{y:.2f}<extra></extra>",
      },
      {
        x: xs(v.pe), y: ys(v.pe),
        type: "scattergl", mode: "lines",
        name: "Forward P/E",
        line: { color: "#5EEAD4", width: 2 },
        yaxis: "y2", xaxis: "x",
        hovertemplate: "<b>Fwd P/E</b> %{y:.2f}<extra></extra>",
      },
      // ───── Panel 3: Forward EY, 10Y yield, spread ─────
      {
        x: xs(v.us10y), y: ys(v.us10y),
        type: "scattergl", mode: "lines",
        name: "10Y Treasury",
        line: { color: "#6AA0E0", width: 1.4, dash: "dash" },
        yaxis: "y3", xaxis: "x",
        hovertemplate: "<b>10Y</b> %{y:.2f}%<extra></extra>",
      },
      {
        x: xs(v.ey), y: ys(v.ey),
        type: "scattergl", mode: "lines",
        name: "Forward EY (1÷PE)",
        line: { color: "#F0A868", width: 1.8 },
        yaxis: "y3", xaxis: "x",
        hovertemplate: "<b>Fwd EY</b> %{y:.2f}%<extra></extra>",
      },
      {
        x: xs(v.spread), y: ys(v.spread),
        type: "bar",
        name: "EY − 10Y",
        marker: { color: ys(v.spread).map(s => s >= 0 ? "rgba(52,211,153,0.45)" : "rgba(248,113,113,0.45)") },
        yaxis: "y4", xaxis: "x",
        hovertemplate: "<b>Spread</b> %{y:+.2f} pp<extra></extra>",
      },
    ];
  }

  function buildLayout(idx) {
    return {
      margin: { l: 56, r: 60, t: 16, b: 36 },
      hovermode: "x unified",
      hoverlabel: {
        font: { family: MONO, size: 11, color: "#EDEEF0" },
        bgcolor: "#16181F", bordercolor: "rgba(255,255,255,0.15)",
      },
      paper_bgcolor: "rgba(0,0,0,0)", plot_bgcolor: "rgba(0,0,0,0)",
      font: { family: BODY, size: 11, color: "#9BA0AB" },
      legend: { orientation: "h", y: -0.08, x: 0, font: { family: MONO, size: 10, color: "#9BA0AB" } },
      xaxis: {
        anchor: "y3", domain: [0, 1],
        showgrid: false, linecolor: "rgba(255,255,255,0.12)", tickcolor: "rgba(255,255,255,0.25)",
        tickfont: TICK_FONT, type: "date",
      },
      yaxis: {
        domain: [0.70, 1.0], type: "log",
        gridcolor: "rgba(255,255,255,0.06)", zeroline: false,
        tickfont: TICK_FONT, tickcolor: "rgba(255,255,255,0.25)",
        title: { text: priceLabel(idx) + " (log)", font: Object.assign({}, TITLE_FONT, { color: "#A78BFA" }), standoff: 12 },
      },
      yaxis2: {
        domain: [0.37, 0.66],
        gridcolor: "rgba(255,255,255,0.06)", zeroline: false,
        tickfont: TICK_FONT, tickcolor: "rgba(255,255,255,0.25)",
        title: { text: "Forward P/E", font: Object.assign({}, TITLE_FONT, { color: "#5EEAD4" }), standoff: 12 },
      },
      yaxis3: {
        domain: [0.0, 0.33],
        gridcolor: "rgba(255,255,255,0.06)", zeroline: false,
        tickfont: TICK_FONT, tickcolor: "rgba(255,255,255,0.25)",
        title: { text: "Yield (%)", font: Object.assign({}, TITLE_FONT, { color: "#F0A868" }), standoff: 12 },
      },
      yaxis4: {
        domain: [0.0, 0.33], overlaying: "y3", side: "right",
        showgrid: false, zeroline: true, zerolinecolor: "rgba(255,255,255,0.2)", zerolinewidth: 1,
        tickfont: TICK_FONT, tickcolor: "rgba(255,255,255,0.25)",
        title: { text: "Spread (pp)", font: Object.assign({}, TITLE_FONT, { color: "#34D399" }), standoff: 12 },
      },
    };
  }

  function applyValRange(key) {
    currentRange = key;
    const v = valOf(currentIndex);
    const price = v.price;
    const now = new Date(LATEST);
    const start = rangeStart(key, v.pe[0][0]);
    const startStr = start.toISOString().slice(0,10);
    const endStr = now.toISOString().slice(0,10);
    const startMs = start.getTime(), endMs = now.getTime();

    function rangeOf(pts, log) {
      let lo = Infinity, hi = -Infinity;
      for (let i = 0; i < pts.length; i++) {
        const t = Date.parse(pts[i][0]);
        if (t < startMs || t > endMs) continue;
        let val = pts[i][1];
        if (val == null) continue;
        if (log) { if (val <= 0) continue; val = Math.log10(val); }
        if (val < lo) lo = val;
        if (val > hi) hi = val;
      }
      if (!isFinite(lo)) return null;
      const pad = Math.max((hi - lo) * 0.08, 0.02);
      return [lo - pad, hi + pad];
    }

    const upd = {
      "xaxis.range": [startStr, endStr],
      "xaxis.autorange": false,
    };
    const r1 = rangeOf(price, true);
    if (r1) { upd["yaxis.range"] = r1; upd["yaxis.autorange"] = false; }
    const peAll = v.pe.concat(v.band_p20, v.band_p80, v.sma200);
    const r2 = rangeOf(peAll, false);
    if (r2) { upd["yaxis2.range"] = r2; upd["yaxis2.autorange"] = false; }
    const yieldAll = v.ey.concat(v.us10y);
    const r3 = rangeOf(yieldAll, false);
    if (r3) { upd["yaxis3.range"] = r3; upd["yaxis3.autorange"] = false; }
    const r4 = rangeOf(v.spread, false);
    if (r4) {
      const mag = Math.max(Math.abs(r4[0]), Math.abs(r4[1])) * 1.1;
      upd["yaxis4.range"] = [-mag, mag];
      upd["yaxis4.autorange"] = false;
    }
    Plotly.relayout("val-chart", upd);
  }

  function rerender() {
    Plotly.react("val-chart", buildTraces(currentIndex), buildLayout(currentIndex), chartConfig)
      .then(() => applyValRange(currentRange));
  }

  Plotly.newPlot("val-chart", buildTraces(currentIndex), buildLayout(currentIndex), chartConfig)
    .then(gd => {
      applyValRange("5y");
      gd.on("plotly_relayout", ev => { if (ev["xaxis.autorange"]) selectRange("data-val-range", "all", applyValRange); });
    });

  document.querySelectorAll("[data-val-range]").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-val-range]").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      applyValRange(btn.dataset.valRange);
    });
  });

  document.querySelectorAll("[data-val-index]").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-val-index]").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      currentIndex = btn.dataset.valIndex;
      rerender();
    });
  });
})();

// ═══ Section 09: S&P 500 breadth vs SPY / QQQ ═══
(function renderBreadthChart() {
  const sets = DATA.breadth;
  if (!sets || !sets.sp500 || !sets.sp500.ma50.length || !sets.sp500.ma200.length) return;

  const TITLE_FONT = { family: BODY, size: 11 };
  const PRICES = [
    { name: "SPY", pts: DATA.spx.points, color: "#A78BFA" },
    { name: "QQQ", pts: (DATA.qqq && DATA.qqq.price) || [], color: "#6AA0E0" },
  ];
  const breadthFor = key => [
    { name: "% above 50d", pts: sets[key].ma50, color: "#F0A868" },
    { name: "% above 200d", pts: sets[key].ma200, color: "#34D399" },
  ];
  let currentIndex = "sp500";
  let currentRange = "5y";

  function windowOf(key) {
    const now = new Date(LATEST);
    const start = rangeStart(key, sets[currentIndex].ma50[0][0]);
    return { startStr: start.toISOString().slice(0, 10), endStr: now.toISOString().slice(0, 10) };
  }

  function rebased(pts, startStr, endStr) {
    const vis = pts.filter(p => p[0] >= startStr && p[0] <= endStr);
    if (!vis.length) return { x: [], y: [], raw: [] };
    const base = vis[0][1];
    return {
      x: vis.map(p => p[0]),
      y: vis.map(p => p[1] / base * 100),
      raw: vis.map(p => p[1]),
    };
  }

  function buildTraces(w) {
    const priceTraces = PRICES.map(s => {
      const r = rebased(s.pts, w.startStr, w.endStr);
      return {
        x: r.x, y: r.y, customdata: r.raw,
        type: "scattergl", mode: "lines",
        name: s.name,
        line: { color: s.color, width: 1.8 },
        yaxis: "y", xaxis: "x",
        hovertemplate: "<b>" + s.name + "</b> %{y:.1f} (%{customdata:.2f})<extra></extra>",
      };
    });
    const breadthTraces = breadthFor(currentIndex).map(s => ({
      x: s.pts.map(p => p[0]), y: s.pts.map(p => p[1]),
      type: "scattergl", mode: "lines",
      name: s.name,
      line: { color: s.color, width: 1.4 },
      yaxis: "y2", xaxis: "x",
      hovertemplate: "<b>" + s.name + "</b> %{y:.1f}%<extra></extra>",
    }));
    return priceTraces.concat(breadthTraces);
  }

  function refLine(y, color) {
    return { type: "line", xref: "paper", x0: 0, x1: 1, yref: "y2", y0: y, y1: y, line: { color: color, width: 1, dash: "dot" } };
  }

  function buildLayout(w) {
    return {
      margin: { l: 56, r: 20, t: 16, b: 36 },
      hovermode: "x unified",
      hoverlabel: baseLayout.hoverlabel,
      paper_bgcolor: "rgba(0,0,0,0)", plot_bgcolor: "rgba(0,0,0,0)",
      font: baseLayout.font,
      legend: { orientation: "h", y: -0.08, x: 0, font: { family: MONO, size: 10, color: "#9BA0AB" } },
      xaxis: {
        anchor: "y2", domain: [0, 1],
        range: [w.startStr, w.endStr], autorange: false,
        showgrid: false, linecolor: "rgba(255,255,255,0.12)", tickcolor: "rgba(255,255,255,0.25)",
        tickfont: TICK_FONT, type: "date",
      },
      yaxis: {
        domain: [0.52, 1.0], type: "log", autorange: true,
        gridcolor: "rgba(255,255,255,0.06)", zeroline: false,
        tickfont: TICK_FONT, tickcolor: "rgba(255,255,255,0.25)",
        title: { text: "Rebased, start = 100 (log)", font: Object.assign({}, TITLE_FONT, { color: "#A78BFA" }), standoff: 12 },
      },
      yaxis2: {
        domain: [0.0, 0.44], range: [0, 100], autorange: false,
        tickvals: [0, 20, 50, 80, 100],
        gridcolor: "rgba(255,255,255,0.06)", zeroline: false,
        tickfont: TICK_FONT, tickcolor: "rgba(255,255,255,0.25)",
        title: { text: currentIndex === "sp500" ? "% of S&P 500" : "% of Nasdaq-100", font: Object.assign({}, TITLE_FONT, { color: "#F0A868" }), standoff: 12 },
      },
      shapes: [
        refLine(20, "rgba(52,211,153,0.45)"),
        refLine(50, "rgba(255,255,255,0.22)"),
        refLine(80, "rgba(248,113,113,0.45)"),
      ],
    };
  }

  function render() {
    const w = windowOf(currentRange);
    return Plotly.react("breadth-chart", buildTraces(w), buildLayout(w), chartConfig);
  }

  render();

  document.querySelectorAll("[data-breadth-range]").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-breadth-range]").forEach(x => x.classList.remove("active"));
      btn.classList.add("active");
      currentRange = btn.dataset.breadthRange;
      render();
    });
  });

  document.querySelectorAll("[data-breadth-index]").forEach(btn => {
    btn.addEventListener("click", () => {
      if (!sets[btn.dataset.breadthIndex] || !sets[btn.dataset.breadthIndex].ma50.length) return;
      document.querySelectorAll("[data-breadth-index]").forEach(x => x.classList.remove("active"));
      btn.classList.add("active");
      currentIndex = btn.dataset.breadthIndex;
      render();
    });
  });
})();

// ═══ Section 10: SPY distance from high against breadth ═══
(function renderDivergenceChart() {
  const dv = DATA.divergence;
  if (!dv || !dv.points.length) return;

  const COL = { b50: 2, b200: 3 };
  const LABEL = { b50: "% above 50-day", b200: "% above 200-day" };
  const X_MIN = -35;
  const TRAIL = 60;
  const TITLE_FONT = { family: BODY, size: 11, color: "#6B7078" };
  const pts = dv.points;
  let measure = "b200";

  const fwdText = f => f === null ? "not yet known" : (f > 0 ? "+" : "") + f.toFixed(1) + "%";

  function dotTrace(rows, key, marker, name) {
    const r = rows.filter(p => p[COL[key]] !== null);
    return {
      x: r.map(p => p[1]), y: r.map(p => p[COL[key]]),
      customdata: r.map(p => [p[0], fwdText(p[4])]),
      type: "scattergl", mode: "markers", name: name,
      marker: marker,
      hovertemplate: "<b>%{customdata[0]}</b><br>%{x:.1f}% off 52-week high<br>" + LABEL[key] + " %{y:.1f}%<br>next 3 months %{customdata[1]}<extra></extra>",
    };
  }

  function buildTraces(key, narrow) {
    const known = pts.filter(p => p[4] !== null);
    const recent = pts.slice(-TRAIL);
    const today = pts.slice(-1);
    return [
      Object.assign(dotTrace(known, key, {
        size: 5, opacity: 0.5,
        color: known.filter(p => p[COL[key]] !== null).map(p => p[4]),
        cmin: -15, cmax: 15,
        colorscale: [[0, "#F87171"], [0.5, "#7C8290"], [1, "#34D399"]],
        colorbar: {
          orientation: "h", x: 1, xanchor: "right", y: -0.16, yanchor: "top",
          len: 0.45, thickness: 8, outlinewidth: 0,
          tickfont: TICK_FONT, ticksuffix: "%", tickvals: [-15, 0, 15],
          title: { text: "Next 3 months", side: "top", font: TITLE_FONT },
        },
      }, "History"), { showlegend: false }),
      dotTrace(pts.filter(p => p[4] === null), key, { size: 6, opacity: 0.8, symbol: "circle-open", color: "#C4C8D0" }, narrow ? "Not yet known" : "Next 3 months not yet known"),
      Object.assign(dotTrace(recent, key, { size: 4, color: "#A78BFA" }, "Last " + TRAIL + (narrow ? "" : " sessions")), {
        mode: "lines+markers", line: { color: "#A78BFA", width: 1.4 },
      }),
      dotTrace(today, key, { size: 13, color: "#D66AE0", line: { color: "#EDEEF0", width: 2 } }, "Latest"),
    ];
  }

  function buildLayout(key, narrow) {
    const t = dv.today;
    return {
      margin: narrow ? { l: 40, r: 8, t: 28, b: 92 } : { l: 52, r: 16, t: 28, b: 96 },
      hovermode: "closest",
      hoverlabel: baseLayout.hoverlabel,
      paper_bgcolor: "rgba(0,0,0,0)", plot_bgcolor: "rgba(0,0,0,0)",
      font: baseLayout.font,
      legend: { orientation: "h", x: 0, y: 1.02, yanchor: "bottom", font: { family: MONO, size: 10, color: "#9BA0AB" } },
      xaxis: {
        range: [X_MIN, 1], autorange: false, zeroline: false,
        showgrid: false, linecolor: "rgba(255,255,255,0.12)", tickcolor: "rgba(255,255,255,0.25)",
        tickfont: TICK_FONT, ticksuffix: "%",
        title: { text: narrow ? "SPY below 52-week high" : "SPY below its 52-week high (axis stops at " + X_MIN + "%)", font: TITLE_FONT, standoff: 8 },
      },
      yaxis: {
        range: [0, 100], autorange: false, tickvals: [0, 20, 50, 80, 100],
        gridcolor: "rgba(255,255,255,0.06)", zeroline: false,
        tickfont: TICK_FONT, tickcolor: "rgba(255,255,255,0.25)",
        title: { text: LABEL[key], font: TITLE_FONT, standoff: 10 },
      },
      shapes: [{
        type: "rect", xref: "x", yref: "y", x0: dv.zone_box.off_high_pct, x1: 0, y0: 0, y1: dv.zone_box.breadth,
        line: { color: "rgba(155,140,250,0.85)", width: 1.2, dash: "dot" },
      }],
      annotations: [
        {
          x: 0, y: dv.zone_box.breadth, xref: "x", yref: "y", xanchor: "right", yanchor: "bottom", showarrow: false,
          text: "zone", font: { family: MONO, size: 10, color: "#9B8CFA" },
        },
      ].concat(t[key] === null ? [] : [{
        x: t.off_high_pct, y: t[key], xref: "x", yref: "y", ax: narrow ? -60 : -80, ay: 36,
        arrowcolor: "rgba(237,238,240,0.5)", arrowwidth: 1, arrowhead: 0,
        bgcolor: "rgba(22,24,31,0.85)", borderpad: 4,
        text: t.date + "<br>" + t.off_high_pct.toFixed(1) + "% off high, " + t[key].toFixed(1) + "%",
        font: { family: MONO, size: 10, color: "#EDEEF0" }, align: "left",
      }]),
    };
  }

  function render() {
    const narrow = document.getElementById("div-chart").clientWidth < 520;
    return Plotly.react("div-chart", buildTraces(measure, narrow), buildLayout(measure, narrow), chartConfig);
  }

  render();

  document.querySelectorAll("[data-div-measure]").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-div-measure]").forEach(x => x.classList.remove("active"));
      btn.classList.add("active");
      measure = btn.dataset.divMeasure;
      document.querySelectorAll("[data-div-stats]").forEach(el => { el.hidden = el.dataset.divStats !== measure; });
      render();
    });
  });
})();

// ═══ Section 11: equal weight against cap weight ═══
(function renderRatioChart() {
  const ratios = DATA.equal_weight;
  if (!ratios || !ratios.rsp_spy.length || !ratios.qqew_qqq.length) return;
  const SERIES = [
    { name: "RSP / SPY", pts: ratios.rsp_spy, color: "#A78BFA" },
    { name: "QQEW / QQQ", pts: ratios.qqew_qqq, color: "#34D399" },
  ];
  const firstDate = SERIES.map(s => s.pts[0][0]).sort()[0];
  let currentRange = "5y";

  function buildTraces(startStr, endStr) {
    return SERIES.map(s => {
      const visible = s.pts.filter(p => p[0] >= startStr && p[0] <= endStr);
      const base = visible.length ? visible[0][1] : 1;
      return {
        x: visible.map(p => p[0]),
        y: visible.map(p => p[1] / base * 100),
        customdata: visible.map(p => p[1]),
        type: "scattergl", mode: "lines", name: s.name,
        line: { color: s.color, width: 2 },
        hovertemplate: "<b>" + s.name + "</b> %{y:.1f}<br>ratio %{customdata:.4f}<extra></extra>",
      };
    });
  }

  function render() {
    const start = rangeStart(currentRange, firstDate).toISOString().slice(0, 10);
    const end = LATEST;
    const narrow = document.getElementById("ratio-chart").clientWidth < 520;
    const layout = Object.assign({}, baseLayout, {
      margin: narrow ? { l: 42, r: 8, t: 18, b: 54 } : { l: 56, r: 20, t: 18, b: 54 },
      xaxis: Object.assign({}, baseLayout.xaxis, { range: [start, end], autorange: false }),
      yaxis: Object.assign({}, baseLayout.yaxis, {
        title: { text: narrow ? "Start = 100" : "Visible window start = 100", font: { family: BODY, size: 11, color: "#6B7078" }, standoff: 10 },
        ticksuffix: "", autorange: true,
      }),
      legend: { orientation: "h", y: -0.16, font: { family: MONO, size: 10, color: "#9BA0AB" } },
    });
    return Plotly.react("ratio-chart", buildTraces(start, end), layout, chartConfig);
  }

  render();
  document.querySelectorAll("[data-ratio-range]").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-ratio-range]").forEach(x => x.classList.remove("active"));
      btn.classList.add("active");
      currentRange = btn.dataset.ratioRange;
      render();
    });
  });
})();

// ═══ Section 12: advancers and decliners ═══
(function renderAdvanceDeclineChart() {
  const ad = DATA.advance_decline;
  if (!ad || !ad.points.length || !ad.spy.length) return;
  const firstDate = ad.points[0][0];
  const lastDate = ad.points[ad.points.length - 1][0];
  let currentRange = "all";

  function visible(rows, start) {
    return rows.filter(p => p[0] >= start && p[0] <= lastDate);
  }

  function buildTraces(start) {
    const pts = visible(ad.points, start);
    const spy = visible(ad.spy, start);
    return [
      {
        x: spy.map(p => p[0]), y: spy.map(p => p[1]),
        type: "scattergl", mode: "lines", name: "SPY",
        line: { color: "#A78BFA", width: 1.8 }, yaxis: "y",
        hovertemplate: "<b>SPY</b> %{y:.2f}<extra></extra>",
      },
      {
        x: pts.map(p => p[0]), y: pts.map(p => p[3]),
        type: "scattergl", mode: "lines", name: "Cumulative A/D",
        line: { color: "#F0A868", width: 1.5 }, yaxis: "y2",
        hovertemplate: "<b>A/D line</b> %{y:+,.0f}<extra></extra>",
      },
      {
        x: pts.map(p => p[0]), y: pts.map(p => p[1]),
        type: "bar", name: "Net advancers", yaxis: "y3",
        marker: { color: pts.map(p => p[1] >= 0 ? "#34D399" : "#F87171") },
        hovertemplate: "<b>Net advancers</b> %{y:+,.0f}<extra></extra>",
      },
      {
        x: pts.map(p => p[0]), y: pts.map(p => p[2]),
        type: "scattergl", mode: "lines", name: "McClellan oscillator",
        connectgaps: false, line: { color: "#6AA0E0", width: 1.8 }, yaxis: "y4",
        hovertemplate: "<b>McClellan</b> %{y:+.1f}<extra></extra>",
      },
    ];
  }

  function guide(y, color, dash) {
    return { type: "line", xref: "paper", x0: 0, x1: 1, yref: "y4", y0: y, y1: y, line: { color: color, width: 1, dash: dash } };
  }

  function render() {
    const start = rangeStart(currentRange, firstDate).toISOString().slice(0, 10);
    const narrow = document.getElementById("ad-chart").clientWidth < 520;
    const titleFont = { family: BODY, size: 11, color: "#6B7078" };
    const axis = {
      gridcolor: "rgba(255,255,255,0.06)", zeroline: false,
      tickfont: TICK_FONT, tickcolor: "rgba(255,255,255,0.25)",
    };
    const layout = {
      margin: narrow ? { l: 42, r: 42, t: 28, b: 40 } : { l: 58, r: 66, t: 28, b: 42 },
      hovermode: "x unified", hoverlabel: baseLayout.hoverlabel,
      paper_bgcolor: "rgba(0,0,0,0)", plot_bgcolor: "rgba(0,0,0,0)", font: baseLayout.font,
      legend: { orientation: "h", x: 0, y: 1.02, yanchor: "bottom", font: { family: MONO, size: narrow ? 9 : 10, color: "#9BA0AB" } },
      xaxis: {
        range: [start, lastDate], autorange: false, anchor: "y4", type: "date",
        showgrid: false, linecolor: "rgba(255,255,255,0.12)", tickcolor: "rgba(255,255,255,0.25)", tickfont: TICK_FONT,
      },
      yaxis: Object.assign({}, axis, {
        domain: [0.70, 1], type: "log", autorange: true,
        title: { text: "SPY (log)", font: Object.assign({}, titleFont, { color: "#A78BFA" }), standoff: 8 },
      }),
      yaxis2: Object.assign({}, axis, {
        overlaying: "y", side: "right", autorange: true, showgrid: false,
        title: { text: narrow ? "A/D" : "Cumulative A/D", font: Object.assign({}, titleFont, { color: "#F0A868" }), standoff: 8 },
      }),
      yaxis3: Object.assign({}, axis, {
        domain: [0.37, 0.61], autorange: true,
        title: { text: narrow ? "Net" : "Net advancers", font: titleFont, standoff: 8 },
      }),
      yaxis4: Object.assign({}, axis, {
        domain: [0, 0.28], autorange: true, zeroline: true,
        zerolinecolor: "rgba(255,255,255,0.30)", zerolinewidth: 1,
        title: { text: narrow ? "McClellan" : "McClellan oscillator", font: Object.assign({}, titleFont, { color: "#6AA0E0" }), standoff: 8 },
      }),
      shapes: [
        guide(0, "rgba(255,255,255,0.30)", "solid"),
        guide(ad.guides.p10, "rgba(248,113,113,0.65)", "dot"),
        guide(ad.guides.p90, "rgba(52,211,153,0.65)", "dot"),
      ],
      annotations: [
        { x: 1, y: ad.guides.p10, xref: "paper", yref: "y4", text: "P10", showarrow: false, xanchor: "left", font: { family: MONO, size: 9, color: "#F87171" } },
        { x: 1, y: ad.guides.p90, xref: "paper", yref: "y4", text: "P90", showarrow: false, xanchor: "left", font: { family: MONO, size: 9, color: "#34D399" } },
      ],
      bargap: 0.12,
    };
    return Plotly.react("ad-chart", buildTraces(start), layout, chartConfig);
  }

  render();
  document.querySelectorAll("[data-ad-range]").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-ad-range]").forEach(x => x.classList.remove("active"));
      btn.classList.add("active");
      currentRange = btn.dataset.adRange;
      render();
    });
  });
})();

// ═══ Section 13: VIX term structure ═══
(function renderVixCharts() {
  const vix = DATA.vix_term;
  if (!vix || !vix.points.length) return;
  const firstDate = vix.points[0][0];
  const lastDate = vix.points[vix.points.length - 1][0];
  let currentRange = "3y";
  let spySum = 0;
  const spySma200 = DATA.spx.points.map((p, i, points) => {
    spySum += p[1];
    if (i >= 200) spySum -= points[i - 200][1];
    return [p[0], i >= 199 ? spySum / 200 : null];
  });

  function render() {
    const start = rangeStart(currentRange, firstDate).toISOString().slice(0, 10);
    const pts = vix.points.filter(p => p[0] >= start && p[0] <= lastDate);
    const level = vix.vix.filter(p => p[0] >= start && p[0] <= lastDate);
    const spy = DATA.spx.points.filter(p => p[0] >= start && p[0] <= lastDate);
    const spyAverage = spySma200.filter(p => p[0] >= start && p[0] <= lastDate);
    const x = pts.map(p => p[0]);
    const traces = [
      {
        x: spy.map(p => p[0]), y: spy.map(p => p[1]),
        type: "scattergl", mode: "lines", name: "SPY", yaxis: "y",
        line: { color: "#A78BFA", width: 1.8 },
        hovertemplate: "<b>SPY</b> %{y:.2f}<extra></extra>",
      },
      {
        x: spyAverage.map(p => p[0]), y: spyAverage.map(p => p[1]),
        type: "scattergl", mode: "lines", name: "SPY 200-day average", yaxis: "y",
        line: { color: "#D66AE0", width: 1.2, dash: "dash" },
        hovertemplate: "<b>200-day avg</b> %{y:.2f}<extra></extra>",
      },
      {
        x: level.map(p => p[0]), y: level.map(p => p[1]),
        type: "scattergl", mode: "lines", name: "VIX", yaxis: "y3",
        line: { color: "#F0A868", width: 1.6 },
        hovertemplate: "<b>VIX</b> %{y:.2f}<extra></extra>",
      },
      {
        x: x, y: pts.map(() => 1), type: "scatter", mode: "lines", yaxis: "y2",
        line: { width: 0 }, showlegend: false, hoverinfo: "skip",
      },
      {
        x: x, y: pts.map(p => Math.max(1, p[1])), type: "scatter", mode: "lines", yaxis: "y2",
        line: { width: 0 }, fill: "tonexty", fillcolor: "rgba(248,113,113,0.25)",
        showlegend: false, hoverinfo: "skip",
      },
      {
        x: x, y: pts.map(p => p[1]), type: "scatter", mode: "lines", name: "VIX / VIX3M", yaxis: "y2",
        line: { color: "#6AA0E0", width: 1.8 },
        hovertemplate: "<b>VIX / VIX3M</b> %{y:.2f}<extra></extra>",
      },
    ];
    const bands = vix.episodes.filter(e => e.end >= start && e.start <= lastDate).map(e => ({
      type: "rect", xref: "x", yref: "paper",
      x0: new Date(new Date(e.start).getTime() - 43200000).toISOString(),
      x1: new Date(new Date(e.end).getTime() + 43200000).toISOString(),
      y0: 0.27, y1: 1, fillcolor: "rgba(248,113,113,0.16)", line: { width: 0 }, layer: "below",
    }));
    const narrow = document.getElementById("vix-chart").clientWidth < 520;
    const titleFont = { family: BODY, size: 11, color: "#6B7078" };
    const layout = Object.assign({}, baseLayout, {
      margin: narrow ? { l: 48, r: 8, t: 32, b: 42 } : { l: 64, r: 20, t: 32, b: 44 },
      xaxis: Object.assign({}, baseLayout.xaxis, { range: [start, lastDate], autorange: false, anchor: "y2" }),
      yaxis: Object.assign({}, baseLayout.yaxis, {
        domain: [0.56, 1], autorange: true,
        title: { text: "SPY", font: titleFont, standoff: 8 },
      }),
      yaxis3: Object.assign({}, baseLayout.yaxis, {
        domain: [0.27, 0.5], autorange: true,
        title: { text: "VIX", font: titleFont, standoff: 8 },
      }),
      yaxis2: Object.assign({}, baseLayout.yaxis, {
        domain: [0, 0.21], autorange: true,
        title: { text: "VIX / VIX3M", font: titleFont, standoff: 8 },
      }),
      legend: { orientation: "h", x: 0, y: 1.02, yanchor: "bottom", font: { family: MONO, size: 10, color: "#9BA0AB" } },
      shapes: bands.concat([{
        type: "line", xref: "paper", x0: 0, x1: 1, yref: "y2", y0: 1, y1: 1,
        line: { color: "rgba(248,113,113,0.8)", width: 1, dash: "dash" },
      }]),
    });
    return Plotly.react("vix-chart", traces, layout, chartConfig);
  }

  render();
  document.querySelectorAll("[data-vix-range]").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-vix-range]").forEach(x => x.classList.remove("active"));
      btn.classList.add("active");
      currentRange = btn.dataset.vixRange;
      render();
    });
  });

  const colors = ["#A78BFA", "#F0A868", "#34D399"];
  const traces = vix.snapshots.map((s, i) => ({
    x: s.points.map(p => p[0]), y: s.points.map(p => p[1]),
    type: "scatter", mode: "lines+markers", name: s.date,
    line: { color: colors[i], width: 2 }, marker: { size: 6 },
    hovertemplate: "<b>" + s.date + "</b><br>%{x}: %{y:.2f}<extra></extra>",
  }));
  const layout = Object.assign({}, baseLayout, {
    margin: { l: 56, r: 20, t: 32, b: 54 }, hovermode: "x unified",
    xaxis: Object.assign({}, baseLayout.xaxis, {
      type: "category", categoryorder: "array", categoryarray: ["9D", "30D", "3M", "6M"],
    }),
    yaxis: Object.assign({}, baseLayout.yaxis, {
      title: { text: "Implied volatility", font: { family: BODY, size: 11, color: "#6B7078" }, standoff: 8 },
    }),
    legend: { orientation: "h", x: 0, y: 1.02, yanchor: "bottom", font: { family: MONO, size: 10, color: "#9BA0AB" } },
  });
  Plotly.react("vix-curve-chart", traces, layout, chartConfig);
})();

// ═══ Section 15: forward returns by breadth quintile ═══
(function renderBreadthQuintiles() {
  const card = document.getElementById("breadth-quintile-card");
  const chart = document.getElementById("bq-chart");
  const colors = ["#60A5FA", "#A78BFA", "#F0A868", "#34D399"];
  let width;

  function render() {
    const index = card.querySelector("[data-bq-index].active").dataset.bqIndex;
    const measure = card.querySelector("[data-bq-measure].active").dataset.bqMeasure;
    const stats = DATA.breadth_quintiles[index][measure];
    card.querySelectorAll("[data-bq-stats]").forEach(el => {
      el.hidden = el.dataset.bqStats !== index + "-" + measure;
    });
    chart.parentElement.hidden = !stats;
    document.getElementById("bq-lede").hidden = !stats;
    if (!stats) return;

    document.getElementById("bq-start").textContent = stats.start;
    document.getElementById("bq-ticker").textContent = index === "sp500" ? "SPY" : "QQQ";
    document.getElementById("bq-history").hidden = index !== "sp500" || measure !== "b200";
    width = chart.clientWidth;
    const narrow = width < 520;
    const { buckets, today } = stats;
    const labels = buckets.map(b => {
      if (b.key === "all") return "All";
      const range = Math.round(b.lo) + (width < 290 ? "–<br>" : "–") + Math.round(b.hi) + "%";
      return b.key + "<br>" + (narrow ? range : "(" + range + ")");
    });
    const signed = v => v === null ? "–" : (v > 0 ? "+" : "") + v.toFixed(1) + "%";
    const traces = buckets[0].cells.map(({ h }, i) => {
      const cells = buckets.map(b => b.cells[i]);
      return {
        type: "bar", name: h, marker: { color: colors[i] },
        x: labels, y: cells.map(c => c.mean),
        text: cells.map(c => signed(c.mean)), textposition: narrow ? "none" : "outside",
        constraintext: "none",
        textangle: width < 900 ? -90 : 0, textfont: { family: BODY, size: 10, color: "#DDE0E5" },
        customdata: cells.map(c => [signed(c.median), c.win, c.n]),
        hovertemplate: "<b>" + h + " · %{x}</b><br>Mean %{text}<br>Median %{customdata[0]}" +
          "<br>%{customdata[1]:.0f}% up · n=%{customdata[2]}<extra></extra>",
      };
    });
    const means = traces.flatMap(t => t.y).filter(v => v !== null);
    const low = Math.min(0, ...means), high = Math.max(0, ...means);
    const pad = (high - low || 1) * (narrow ? 0.06 : width < 900 ? 0.22 : 0.12);
    const center = (today.q - 0.5) / buckets.length;
    const inset = Math.min(0.5, 90 / (width - 40));
    const layout = {
      ...baseLayout, barmode: "group", bargap: 0.15, bargroupgap: 0.08, hovermode: "closest",
      margin: { l: narrow ? 32 : 48, r: 8, t: 38, b: 80 },
      legend: { ...baseLayout.legend, x: 0.5, xanchor: "center", y: -0.16 },
      xaxis: {
        ...baseLayout.xaxis, type: "category", fixedrange: true, tickangle: 0,
        range: [-0.5, buckets.length - 0.5], autorange: false,
        tickfont: { family: BODY, size: narrow ? 9 : 11, color: "#9BA0AB" },
      },
      yaxis: {
        ...baseLayout.yaxis, title: "", ticksuffix: "%", fixedrange: true,
        range: [low < 0 ? low - pad : 0, high + pad],
        zeroline: true, zerolinecolor: "#9BA0AB",
      },
      shapes: [{
        type: "rect", xref: "paper", yref: "paper", layer: "below",
        x0: (today.q - 1) / buckets.length, x1: today.q / buckets.length, y0: 0, y1: 1,
        fillcolor: "rgba(139,124,246,0.12)", line: { width: 0 },
      }],
      annotations: [{
        xref: "paper", yref: "paper", x: Math.max(inset, Math.min(1 - inset, center)), y: 1.02,
        xanchor: "center", yanchor: "bottom", showarrow: false,
        text: "Today " + today.value.toFixed(1) + "% · " + today.date,
        font: { family: MONO, size: 11, color: "#C4B5FD" },
      }],
    };
    Plotly.react(chart, traces, layout, { ...chartConfig, displayModeBar: false });
  }

  card.querySelectorAll("[data-bq-index], [data-bq-measure]").forEach(btn => {
    btn.addEventListener("click", () => {
      btn.parentElement.querySelector(".active").classList.remove("active");
      btn.classList.add("active");
      render();
    });
  });
  render();
  new ResizeObserver(() => {
    if (chart.clientWidth && chart.clientWidth !== width) render();
  }).observe(chart);
})();

// ═══ Section 16: Positioning ═══
(function renderPositioningChart() {
  const pos = DATA.positioning;
  if (!pos) return;
  const view = document.getElementById("pos-view");
  const chart = document.getElementById("pos-chart");
  view.hidden = false;
  const spy = DATA.spx.points;
  const stocks = pos.aaii_alloc?.points || [];
  const sentiment = pos.aaii_sent?.points || [];
  const series = [spy, stocks, sentiment, pos.cftc.es?.points, pos.cftc.nq?.points].filter(s => s?.length);
  const first = series.map(s => s[0][0]).sort()[0];
  const last = [LATEST, ...series.map(s => s[s.length - 1][0])].sort().pop();
  let index = pos.cftc.es ? "es" : "nq";
  let range = "5y", width;

  function render() {
    width = chart.clientWidth;
    const narrow = width < 520;
    const start = rangeStart(range, first).toISOString().slice(0, 10);
    const futures = pos.cftc[index];
    const traces = [], annotations = [];
    const layout = {
      ...baseLayout, showlegend: false, hovermode: "closest", annotations, shapes: [],
      margin: { l: narrow ? 38 : 52, r: narrow ? 12 : 24, t: 30, b: 40 },
      xaxis: { ...baseLayout.xaxis, anchor: "y4", range: [start, last], autorange: false,
               nticks: narrow ? 4 : 9 },
    };

    function panel(id, domain, rows, title, color, axis) {
      const visible = rows.filter(p => p[0] >= start);
      layout["yaxis" + id] = {
        ...baseLayout.yaxis, domain, title: "", nticks: 4, visible: !!visible.length, ...axis,
      };
      annotations.push({
        xref: "paper", yref: "paper", x: 0, y: domain[1], xanchor: "left", yanchor: "bottom",
        showarrow: false, text: title, font: { family: BODY, size: narrow ? 11 : 12, color },
      });
      if (!visible.length) annotations.push({
        xref: "paper", yref: "paper", x: 0.5, y: (domain[0] + domain[1]) / 2,
        showarrow: false, text: rows.length ? "No readings in this range" : "Data unavailable",
      });
      return function line(name, column, format, style) {
        traces.push({
          type: "scatter", mode: visible.length === 1 ? "markers" : "lines", name, yaxis: "y" + id,
          x: visible.map(p => p[0]), y: visible.map(p => p[column]),
          line: { color, width: 1.8, ...style },
          hovertemplate: "%{x|%Y-%m-%d}<br><b>" + name + "</b> " + format + "<extra></extra>",
        });
      };
    }

    // Plotly's own log ticks turn into a 2, 3, 4… digit run once the range spans a decade.
    const shown = spy.filter(p => p[0] >= start).map(p => p[1]);
    const lo = Math.min(...shown), hi = Math.max(...shown);
    let ticks = [25, 50, 100, 200, 300, 400, 500, 600, 800, 1000].filter(v => v >= lo * 0.95 && v <= hi * 1.05);
    while (ticks.length > 5) ticks = ticks.filter((_, i) => i % 2 === 0);
    const price = panel("", [0.80, 1], spy, "SPY · log scale", "#A78BFA",
                        { type: "log", tickvals: ticks, ticktext: ticks.map(String) });
    price("SPY", 1, "$%{y:.2f}");
    const code = futures ? index.toUpperCase() + " " : "";
    const net = panel("2", [0.53, 0.73], futures?.points || [],
      narrow ? code + "net · % of open interest" : "Asset managers · " + code + "net % of open interest",
      "#F0A868", { ticksuffix: "%" });
    net(code + "net", 1, "%{y:.1f}%");
    if (futures) {
      layout.shapes.push({
        type: "line", xref: "paper", x0: 0, x1: 1, yref: "y2", y0: futures.median, y1: futures.median,
        line: { color: "#F0A868", width: 1.3, dash: "dot" },
      });
    }
    const alloc = panel("3", [0.27, 0.46], stocks, "AAII stock allocation · monthly",
                        "#34D399", { ticksuffix: "%" });
    alloc("Stocks", 1, "%{y:.1f}%", { shape: "hv" });
    const spread = panel("4", [0, 0.20], sentiment,
      narrow ? "AAII bull − bear · weekly & 4W" : "AAII bull − bear · weekly and 4-week average",
      "#93C5FD", { zeroline: true, zerolinecolor: "#6B7078", dtick: 20 });
    spread("Weekly", 1, "%{y:+.1f} pp", { color: "rgba(147,197,253,0.5)", width: 1 });
    spread("4-week avg", 2, "%{y:+.1f} pp", { width: 2.5 });
    Plotly.react(chart, traces, layout, chartConfig);
  }

  view.querySelectorAll("[data-pos-index], [data-pos-range]").forEach(btn => {
    const key = btn.dataset.posIndex;
    if (key) {
      btn.disabled = !pos.cftc[key];
      btn.classList.toggle("active", !btn.disabled && key === index);
    }
    btn.addEventListener("click", () => {
      btn.parentElement.querySelector(".active").classList.remove("active");
      btn.classList.add("active");
      if (key) index = key;
      else range = btn.dataset.posRange;
      render();
    });
  });
  render();
  new ResizeObserver(() => {
    if (chart.clientWidth && chart.clientWidth !== width) render();
  }).observe(chart);
})();
});
</script>
</body>
</html>
"""


if __name__ == "__main__":
    path = build()
    print(f"wrote {path} ({path.stat().st_size / 1024:.0f} KB)")
