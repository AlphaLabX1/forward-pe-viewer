"""Fetch S&P 500 valuation data for the Forward P/E viewer.

Data sources (post 2026-05 migration):
  - Koyfin internal API (no auth) for all P/E and price data via the
    /api/v3p/data/graph (fundamental) and /api/v3/data/graph (price/yield)
    endpoints. KIDs captured 2026-05-12; verifiable via the public search
    endpoint `POST /api/v1/bfc/tickers/search`.
  - Cboe daily-history CSVs for VIX, VIX3M, VIX9D and VIX6M.
  - CFTC Traders in Financial Futures, by contract code.
  - MacroMicro, one shared session per run. Chart 50108 is the CNN Fear &
    Greed index (Koyfin doesn't carry sentiment data). Chart 81081 is S&P 500
    breadth, chart 96064 is Nasdaq-100 breadth, and chart 136200 is S&P 500
    advancers and decliners. Charts 20828 and 23218 cover AAII surveys.

Outputs:
  data/<sid>_<slug>.csv           — forward P/E (12 series)
  data/trailing/<sid>_<slug>.csv  — trailing P/E (12 series)
  data/spx_price.csv              — S&P 500 daily price (SPY ETF proxy)
  data/rsp_price.csv              — equal-weight S&P 500 (RSP)
  data/qqq_forward_pe.csv, data/qqq_price.csv — QQQ valuation + price
  data/qqew_price.csv             — equal-weight Nasdaq-100 (QQEW)
  data/uvxy_price.csv             UVXY split-adjusted close, for the U1 signal
  data/us10y.csv                  — US 10-year Treasury yield (%)
  data/fear_greed.csv             — CNN Fear & Greed Index
  data/sp500_breadth.csv          — % of S&P 500 above 50d / 200d MA
  data/ndx_breadth.csv            — % of Nasdaq-100 above 50d / 200d MA
  data/sp500_ad.csv               — S&P 500 advancers, unchanged, decliners
  data/cftc_es.csv, data/cftc_nq.csv — weekly open interest and positions
  data/aaii_sentiment.csv, data/aaii_allocation.csv — weekly and monthly surveys
  data/vix.csv, data/vix3m.csv, data/vix9d.csv, data/vix6m.csv — Cboe closes

build_html.py reads only these committed CSVs, through the paths defined here.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Callable

from vix_signals import standard_expiry

# ──────────────────────────────────────────────────────────────────────────────
# Series catalog
# ──────────────────────────────────────────────────────────────────────────────

# Internal series IDs (originally MacroMicro stat IDs; kept for compatibility
# with existing CSV filenames and build_html.py SECTOR_* dicts).
SERIES = {
    20052: "S&P 500",
    20517: "Information Technology",
    20518: "Communication Services",
    20519: "Consumer Discretionary",
    20520: "Financials",
    20521: "Industrials",
    20522: "Utilities",
    20523: "Energy",
    20524: "Real Estate",
    20525: "Materials",
    20526: "Consumer Staples",
    20527: "Health Care",
}

# Koyfin KIDs (Koyfin's internal primary keys). Captured 2026-05-12 via the
# public POST /api/v1/bfc/tickers/search endpoint.
KOYFIN_PE_KIDS: dict[int, tuple[str, str]] = {
    20052: ("et-n5kqqt", "SPY"),    # S&P 500
    20517: ("et-xvw944", "XLK"),    # Information Technology
    20518: ("et-p8fjob", "XLC"),    # Communication Services (data from 2018-06)
    20519: ("et-dxhekb", "XLY"),    # Consumer Discretionary
    20520: ("et-z6uurv", "XLF"),    # Financials
    20521: ("et-aboaoc", "XLI"),    # Industrials
    20522: ("et-5lxlgf", "XLU"),    # Utilities
    20523: ("et-y6w6i1", "XLE"),    # Energy
    20524: ("et-j6123q", "XLRE"),   # Real Estate (data from 2016-01)
    20525: ("et-skcbat", "XLB"),    # Materials
    20526: ("et-ngtedv", "XLP"),    # Consumer Staples
    20527: ("et-3q29co", "XLV"),    # Health Care
}

KOYFIN_SPX_KID = "et-n5kqqt"    # SPY ETF — proxy for S&P 500 index price
KOYFIN_RSP_KID = "et-wezwxf"    # RSP ETF — equal-weight S&P 500
KOYFIN_QQQ_KID = "et-gpvivq"    # QQQ ETF — proxy for NDX (Nasdaq-100)
KOYFIN_QQEW_KID = "et-hvil9v"   # QQEW ETF — equal-weight Nasdaq-100
KOYFIN_US10Y_KID = "bn-dm6gok"  # US 10Y Treasury (close = yield in %)
KOYFIN_UVXY_KID = "et-sw4wug"   # UVXY ETF, split-adjusted closes (found 2026-11-08 via tickers/search)
UVXY_FROM = "2013-01-01"        # VX settles start 2013-05; U1 only replays from there

DATA_DIR = Path(__file__).parent / "data"
LENS_DIRS = {"forward": DATA_DIR, "trailing": DATA_DIR / "trailing"}
SPX_PRICE_CSV = DATA_DIR / "spx_price.csv"
RSP_PRICE_CSV = DATA_DIR / "rsp_price.csv"
QQQ_PE_CSV = DATA_DIR / "qqq_forward_pe.csv"
QQQ_PRICE_CSV = DATA_DIR / "qqq_price.csv"
QQEW_PRICE_CSV = DATA_DIR / "qqew_price.csv"
US10Y_CSV = DATA_DIR / "us10y.csv"
FEAR_GREED_CSV = DATA_DIR / "fear_greed.csv"
BREADTH_CSV = DATA_DIR / "sp500_breadth.csv"
NDX_BREADTH_CSV = DATA_DIR / "ndx_breadth.csv"
SP500_AD_CSV = DATA_DIR / "sp500_ad.csv"
CFTC_ES_CSV = DATA_DIR / "cftc_es.csv"
CFTC_NQ_CSV = DATA_DIR / "cftc_nq.csv"
AAII_SENTIMENT_CSV = DATA_DIR / "aaii_sentiment.csv"
AAII_ALLOCATION_CSV = DATA_DIR / "aaii_allocation.csv"
VIX_CSV = DATA_DIR / "vix.csv"
VIX3M_CSV = DATA_DIR / "vix3m.csv"
VIX9D_CSV = DATA_DIR / "vix9d.csv"
VIX6M_CSV = DATA_DIR / "vix6m.csv"
VX_SETTLE_CSV = DATA_DIR / "vx_settle.csv"
UVXY_PRICE_CSV = DATA_DIR / "uvxy_price.csv"
STATUS_JSON = DATA_DIR / "status.json"


def pe_csv(lens: str, sid: int) -> Path:
    slug = SERIES[sid].lower().replace("&", "and").replace(" ", "_")
    return LENS_DIRS[lens] / f"{sid}_{slug}.csv"


@dataclass(frozen=True)
class Series:
    """Where one stored series lives and what a sane reply looks like."""
    path: Path
    columns: tuple[str, ...]
    lo: float
    hi: float
    merge: bool = False     # keep stored dates the reply lacks
    valid_from: str = ""    # rows dated earlier are broken upstream and never stored
    despike: bool = False   # drop isolated one-day spikes that revert
    min_reply_rows: int | None = None  # fixed floor for rolling-window replies
    key_columns: int = 1


# Trailing P/E legitimately runs into the hundreds when earnings collapse
# (Energy 2017, Materials 2009); forward never has outside Energy 2020 (213).
PE_HI = {"forward": 250.0, "trailing": 1000.0}

# Each cut is a regime the source got wrong, not a range we dislike:
#   XLF forward reads 165-500 every day until 2015-12-31, 13.8 on 2016-01-01.
#   XLC's launch-day print is 10.1 forward / 6.6 trailing against 21.7 / 18.9
#   the next day.
PE_VALID_FROM = {
    ("forward", 20520): "2016-01-01",
    ("forward", 20518): "2018-06-20",
    ("trailing", 20518): "2018-06-20",
}

CFTC_COLUMNS = ("open_interest", "asset_mgr_long", "asset_mgr_short", "lev_long", "lev_short")

CATALOG: dict[str, Series] = {
    **{
        f"{lens}/{sid}": Series(
            pe_csv(lens, sid), (f"{lens}_pe",), 0.01, PE_HI[lens],
            valid_from=PE_VALID_FROM.get((lens, sid), ""),
        )
        for sid in SERIES for lens in LENS_DIRS
    },
    # Before 1993-01-29 (SPY's launch) the file held S&P index levels, 10x SPY.
    "spx_price": Series(SPX_PRICE_CSV, ("price",), 0.01, 1e5, merge=True,
                        valid_from="1993-01-29", despike=True),
    "rsp_price": Series(RSP_PRICE_CSV, ("price",), 0.01, 1e5, merge=True, despike=True),
    # QQQ forward P/E swings between 0.2 and 25 from 2004-09 until 2011-10-24.
    "qqq_pe": Series(QQQ_PE_CSV, ("forward_pe",), 0.01, PE_HI["forward"], valid_from="2011-10-25"),
    "qqq_price": Series(QQQ_PRICE_CSV, ("price",), 0.01, 1e5, merge=True, despike=True),
    "qqew_price": Series(QQEW_PRICE_CSV, ("price",), 0.01, 1e5, merge=True, despike=True),
    "us10y": Series(US10Y_CSV, ("yield",), 0.0, 25.0, merge=True),
    "fear_greed": Series(FEAR_GREED_CSV, ("value",), 0.0, 100.0, merge=True),
    "breadth": Series(BREADTH_CSV, ("above_50d", "above_200d"), 0.0, 100.0, merge=True),
    "ndx_breadth": Series(NDX_BREADTH_CSV, ("above_50d", "above_200d"), 0.0, 100.0, merge=True),
    "sp500_ad": Series(SP500_AD_CSV, ("advancers", "unchanged", "decliners"),
                       0.0, 510.0, merge=True, min_reply_rows=200),
    "cftc_es": Series(CFTC_ES_CSV, CFTC_COLUMNS, 0, 1e8, merge=True),
    "cftc_nq": Series(CFTC_NQ_CSV, CFTC_COLUMNS, 0, 1e8, merge=True),
    "aaii_sentiment": Series(AAII_SENTIMENT_CSV, ("bullish", "neutral", "bearish"), 0, 100, merge=True),
    "aaii_allocation": Series(AAII_ALLOCATION_CSV, ("stocks", "bonds", "cash"), 0, 100, merge=True),
    "vix": Series(VIX_CSV, ("close",), 5.0, 200.0),
    "vix3m": Series(VIX3M_CSV, ("close",), 5.0, 200.0),
    "vix9d": Series(VIX9D_CSV, ("close",), 5.0, 200.0),
    "vix6m": Series(VIX6M_CSV, ("close",), 5.0, 200.0),
    # Reverse splits rescale every past close, so the file is replaced, never merged, and
    # one-day jumps above 50% are real (2018-02-05, 2024-08-05), so no despiking.
    "uvxy_price": Series(UVXY_PRICE_CSV, ("price",), 0.01, 1e12),
    "vx_settle": Series(VX_SETTLE_CSV, ("expiry", "settle"), 0.000001, 200.0,
                        merge=True, min_reply_rows=200, key_columns=2),
}

# ──────────────────────────────────────────────────────────────────────────────
# Koyfin client
# ──────────────────────────────────────────────────────────────────────────────

KOYFIN_BASE = "https://app.koyfin.com"
KOYFIN_HEADERS = {
    "Content-Type": "application/json",
    "Referer": "https://app.koyfin.com/",
    "Origin": "https://app.koyfin.com",
    "User-Agent": "Mozilla/5.0",
}

MAX_ATTEMPTS = 3
RETRY_BACKOFF_SEC = 4


def _today() -> str:
    return datetime.date.today().isoformat()


def _koyfin_post(path: str, body: dict, timeout: int = 60):
    last_err = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            req = urllib.request.Request(
                f"{KOYFIN_BASE}{path}",
                data=json.dumps(body).encode(),
                headers=KOYFIN_HEADERS,
            )
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            last_err = f"HTTP {e.code}: {e.read()[:200].decode('utf-8', 'ignore')}"
        except Exception as e:
            last_err = str(e)
        if attempt < MAX_ATTEMPTS:
            print(f"[retry] Koyfin {path} attempt {attempt}: {last_err}", file=sys.stderr)
            time.sleep(RETRY_BACKOFF_SEC)
    raise RuntimeError(f"Koyfin {path} failed after {MAX_ATTEMPTS} attempts: {last_err}")


def koy_fundamental(kid: str, key: str, date_from: str = "2003-01-01") -> list[list]:
    """Pull a fundamental time series via /api/v3p/data/graph. Used for P/E."""
    body = {
        "id": kid, "key": key, "currency": "USD",
        "financialPeriodType": "LTM", "priceFormat": "standard",
        "dateFrom": date_from, "dateTo": _today(),
    }
    r = _koyfin_post("/api/v3p/data/graph?schema=packed", body)
    g = r["graph"]
    return [[d, v] for d, v in zip(g["date"], g["value"]) if v is not None]


def koy_price(kid: str, date_from: str = "1990-01-01") -> list[list]:
    """Pull daily close via /api/v3/data/graph p_candle_range. For ETF prices
    this is the trading price; for bond securities this is the yield in %."""
    body = {
        "id": kid, "key": "p_candle_range",
        "dateFrom": date_from, "dateTo": _today(),
        "priceFormat": "both",
    }
    r = _koyfin_post("/api/v3/data/graph?schema=packed", body)
    g = r["graph"]
    return [[d, c] for d, c in zip(g["date"], g["close"]) if c is not None]


# ──────────────────────────────────────────────────────────────────────────────
# Cboe volatility indices
# ──────────────────────────────────────────────────────────────────────────────

def parse_cboe_csv(text: str) -> list[list]:
    return [[datetime.datetime.strptime(row["DATE"], "%m/%d/%Y").date().isoformat(),
             float(row["CLOSE"])] for row in csv.DictReader(io.StringIO(text))]


def fetch_cboe(symbol: str) -> list[list]:
    url = f"https://cdn.cboe.com/api/global/us_indices/daily_prices/{symbol}_History.csv"
    last_err = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return parse_cboe_csv(r.read().decode("utf-8-sig"))
        except urllib.error.HTTPError as e:
            last_err = f"HTTP {e.code}: {e.read()[:200].decode('utf-8', 'ignore')}"
        except Exception as e:
            last_err = str(e)
        if attempt < MAX_ATTEMPTS:
            print(f"[retry] Cboe {symbol} attempt {attempt}: {last_err}", file=sys.stderr)
            time.sleep(RETRY_BACKOFF_SEC)
    raise RuntimeError(f"Cboe {symbol} failed after {MAX_ATTEMPTS} attempts: {last_err}")


def vx_monthlies(today: datetime.date, start: datetime.date | None = None) -> list[datetime.date]:
    start = start or today - datetime.timedelta(days=400)
    candidates = [standard_expiry(y, m) for y in range(start.year, today.year + 2)
                  for m in range(1, 13)]
    end = [e for e in candidates if e > today][4]
    return [e for e in candidates if start <= e <= end]


def parse_vx_csv(text: str, expiry: datetime.date) -> list[list]:
    return [[(datetime.date.fromisoformat(r["Trade Date"]) if "-" in r["Trade Date"] else
              datetime.datetime.strptime(r["Trade Date"], "%m/%d/%Y").date()).isoformat(),
             expiry.isoformat(), float(r["Settle"])]
            for r in csv.DictReader(io.StringIO(text)) if float(r["Settle"]) > 0]


def fetch_cboe_vx(backfill: bool = False) -> list[list]:
    base = "https://cdn.cboe.com/data/us/futures/market_statistics/historical_data/VX/VX_{}.csv"
    rows = []
    expiries = (vx_monthlies(datetime.date.today(), datetime.date(2013, 6, 1)) if backfill
                else vx_monthlies(datetime.date.today()))
    for expiry in expiries:
        last_err = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                for actual in (expiry, expiry - datetime.timedelta(days=1)):
                    req = urllib.request.Request(base.format(actual), headers={"User-Agent": "Mozilla/5.0"})
                    try:
                        with urllib.request.urlopen(req, timeout=30) as r:
                            body = r.read().decode("utf-8-sig")
                    except urllib.error.HTTPError as exc:
                        if exc.code in (403, 404):
                            continue
                        raise
                    if body.startswith("Trade Date"):
                        points = parse_vx_csv(body, actual)
                        if not points:
                            raise ValueError(f"Empty VX contract {actual}")
                        rows.extend(points)
                        break
                else:
                    raise ValueError(f"No monthly VX file for {expiry} or the day before")
                break
            except Exception as exc:
                last_err = str(exc)
                if attempt == MAX_ATTEMPTS:
                    raise RuntimeError(f"Cboe VX {expiry}: {last_err}") from exc
                time.sleep(RETRY_BACKOFF_SEC)
    return sorted(rows)


def fetch_cftc(contract_code: str) -> list[list]:
    """TFF futures counts. Contract codes span the February 2022 market renames."""
    date_field = "report_date_as_yyyy_mm_dd"
    counts = ("open_interest_all", "asset_mgr_positions_long", "asset_mgr_positions_short",
              "lev_money_positions_long", "lev_money_positions_short")
    query = urllib.parse.urlencode({
        "$select": ",".join((date_field, *counts)),
        "$where": f"cftc_contract_market_code='{contract_code}'",
        "$order": date_field,
        "$limit": 5000,
    })
    url = "https://publicreporting.cftc.gov/resource/gpe5-46if.json?" + query
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                return [[row[date_field][:10], *(int(row[k]) for k in counts)]
                        for row in json.load(response)]
        except Exception as exc:
            if attempt == MAX_ATTEMPTS:
                raise RuntimeError(f"CFTC {contract_code} failed after {attempt} attempts: {exc}") from exc
            print(f"[retry] CFTC {contract_code} attempt {attempt}: {exc}", file=sys.stderr)
            time.sleep(RETRY_BACKOFF_SEC)


# ──────────────────────────────────────────────────────────────────────────────
# MacroMicro charts
# ──────────────────────────────────────────────────────────────────────────────

_SCRAPINGANT_KEY = os.environ.get("SCRAPINGANT_API_KEY")
_TOKEN_RE = re.compile(r'stk["\s]*[:=]["\s]*["\']([^"\']+)["\']')
MM_FG_CHART_ID = 50108
MM_FG_SLUG = "cnn-fear-and-greed"
MM_FG_STAT = 22748   # the chart's other series is SPX (stat 2)
MM_BREADTH_CHART_ID = 81081
MM_BREADTH_SLUG = "S-P-500-Breadth"
MM_BREADTH_STATS = (18331, 22718)   # % above 50d MA, % above 200d MA
MM_NDX_BREADTH_CHART_ID = 96064
MM_NDX_BREADTH_SLUG = "nasdaq100-ma50-ma200-breadth"
MM_NDX_BREADTH_STATS = (18332, 25229)   # % above 50d MA, % above 200d MA
MM_AD_CHART_ID = 136200
MM_AD_SLUG = "us-s-p-500-advancers-and-decliners"
MM_AD_STATS = (76090, 76092, 76091)   # advancers, unchanged, decliners
MM_SENTIMENT_CHART_ID = 20828
MM_SENTIMENT_SLUG = "us-aaii-sentimentsurvey"
MM_SENTIMENT_STATS = (6783, 6784, 6785)  # bullish, neutral, bearish
MM_ALLOCATION_CHART_ID = 23218
MM_ALLOCATION_SLUG = "aaii-asset-allocation-survey"
MM_ALLOCATION_STATS = (7363, 7366, 7367)  # stocks, bonds, cash
MM_BASE = "https://en.macromicro.me"


class _ScrapingAntResponse:
    def __init__(self, status: int, body: bytes):
        self.status_code = status
        self.content = body
        self.text = body.decode("utf-8", "ignore")

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}: {self.text[:200]}")

    def json(self):
        return json.loads(self.content)


class _MacroMicroSession:
    """Client for MacroMicro chart pages. Routes through ScrapingAnt
    when SCRAPINGANT_API_KEY is set (CI / datacenter), falls back to direct
    curl_cffi otherwise (local / residential). Persists PHPSESSID across calls
    — required for MacroMicro's stk token to validate."""

    def __init__(self):
        self._cookies: dict[str, str] = {}
        self._curl_session = None
        if not _SCRAPINGANT_KEY:
            try:
                from curl_cffi import requests as _r
                self._curl_session = _r.Session(impersonate="chrome124")
            except ImportError as e:
                raise RuntimeError(
                    "Need SCRAPINGANT_API_KEY or curl_cffi installed"
                ) from e

    def get(self, url: str, headers: dict | None = None, timeout: int = 60):
        if _SCRAPINGANT_KEY:
            return self._scrapingant_get(url, headers=headers, timeout=timeout)
        return self._curl_session.get(url, headers=headers or {}, timeout=timeout)

    def _scrapingant_get(self, url: str, headers: dict | None = None, timeout: int = 60):
        from http.cookies import SimpleCookie
        q = {
            "url": url, "x-api-key": _SCRAPINGANT_KEY,
            "proxy_type": "residential", "browser": "false",
        }
        # Forward persisted cookies via the documented `cookies=` URL param.
        if self._cookies:
            q["cookies"] = ";".join(f"{k}={v}" for k, v in self._cookies.items())
        req = urllib.request.Request(
            f"https://api.scrapingant.com/v2/general?{urllib.parse.urlencode(q)}"
        )
        for k, v in (headers or {}).items():
            req.add_header(f"Ant-{k}", v)

        last_status, last_body, last_hdrs = 0, b"", None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    last_status, last_body, last_hdrs = r.status, r.read(), r.headers
            except urllib.error.HTTPError as e:
                last_status, last_body, last_hdrs = e.code, e.read(), e.headers
            if last_status < 400:
                break
            if attempt < MAX_ATTEMPTS:
                backoff = 15 if last_status == 409 else RETRY_BACKOFF_SEC
                print(
                    f"[retry] ScrapingAnt {last_status} attempt {attempt}, backing off {backoff}s",
                    file=sys.stderr,
                )
                time.sleep(backoff)

        # Capture any Set-Cookie from the target site (forwarded by ScrapingAnt).
        if last_hdrs is not None:
            sc = last_hdrs.get("Ant-Original-Header-Set-Cookie", "")
            if sc:
                try:
                    jar = SimpleCookie()
                    jar.load(sc)
                    for name, morsel in jar.items():
                        self._cookies[name] = morsel.value
                except Exception:
                    pass
        return _ScrapingAntResponse(last_status, last_body)


class _MmRun:
    """One lazily seeded MacroMicro session for a fetch run."""

    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self._session = None
        self._token: str | None = None
        self._seed_url: str | None = None
        self._seed_error: Exception | None = None

    def _ensure(self):
        if self._seed_error is not None:
            raise self._seed_error
        if self._token is not None:
            return self._session, self._token, self._seed_url
        session = _MacroMicroSession()
        seed_url = f"{MM_BASE}/charts/{MM_FG_CHART_ID}/{MM_FG_SLUG}"
        try:
            page = session.get(seed_url, timeout=60)
            page.raise_for_status()
            found = _TOKEN_RE.search(page.text)
            if not found:
                raise RuntimeError(f"stk token not found on {seed_url}")
            token = found.group(1)
        except Exception as e:
            self._seed_error = e
            raise
        self._session = session
        self._token = token
        self._seed_url = seed_url
        return session, token, seed_url

    def chart(self, chart_id: int, slug: str) -> dict:
        session, token, seed_url = self._ensure()
        headers = {
            "Authorization": f"Bearer {token}",
            "Referer": seed_url,
            "Accept": "application/json, text/plain, */*",
            "X-Requested-With": "XMLHttpRequest",
        }
        resp = session.get(f"{MM_BASE}/charts/data/{chart_id}", headers=headers)
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("success") != 1:
            raise RuntimeError(
                f"MacroMicro chart {chart_id}/{slug} returned non-success: {payload!r}"
            )
        return payload["data"][f"c:{chart_id}"]


_mm_run = _MmRun()


def fetch_mm_chart(chart_id: int, slug: str) -> dict:
    """Pull one MacroMicro chart (`info` + `series`) on the shared session."""
    return _mm_run.chart(chart_id, slug)


def _series_by_stat(chart: dict, stat_ids) -> list[list[list]]:
    """MacroMicro charts reorder their series; stat_id is the stable key."""
    configs = chart["info"]["chart_config"]["seriesConfigs"]
    by_stat = {cfg["stats"][0]["stat_id"]: i for i, cfg in enumerate(configs)}
    missing = [sid for sid in stat_ids if sid not in by_stat]
    if missing:
        raise RuntimeError(f"MacroMicro chart missing stat_id(s) {missing}; found {sorted(by_stat)}")
    return [chart["series"][by_stat[sid]] for sid in stat_ids]


def fetch_fear_greed() -> list[list]:
    """CNN F&G daily series from MacroMicro chart 50108."""
    return _series_by_stat(fetch_mm_chart(MM_FG_CHART_ID, MM_FG_SLUG), [MM_FG_STAT])[0]


def _join_by_stat(chart: dict, stat_ids) -> list[list]:
    """Rows [date, *values] for stat_ids, outer-joined. A missing cell is ""."""
    rows: dict[str, list] = {}
    blank = [""] * len(stat_ids)
    for col, pts in enumerate(_series_by_stat(chart, stat_ids)):
        for d, v in pts:
            if v not in (None, ""):
                rows.setdefault(str(d), blank.copy())[col] = v
    return [[d, *rows[d]] for d in sorted(rows)]


def fetch_sp500_breadth() -> list[list]:
    """Rows [date, % above 50d MA, % above 200d MA]."""
    return _join_by_stat(fetch_mm_chart(MM_BREADTH_CHART_ID, MM_BREADTH_SLUG), MM_BREADTH_STATS)


def fetch_ndx_breadth() -> list[list]:
    """Rows [date, % of Nasdaq-100 above 50d MA, % above 200d MA]."""
    chart = fetch_mm_chart(MM_NDX_BREADTH_CHART_ID, MM_NDX_BREADTH_SLUG)
    return _join_by_stat(chart, MM_NDX_BREADTH_STATS)


def fetch_sp500_ad() -> list[list]:
    """Rows [date, advancers, unchanged, decliners] for the S&P 500."""
    return _join_by_stat(fetch_mm_chart(MM_AD_CHART_ID, MM_AD_SLUG), MM_AD_STATS)


def fetch_aaii_sentiment() -> list[list]:
    return _join_by_stat(fetch_mm_chart(MM_SENTIMENT_CHART_ID, MM_SENTIMENT_SLUG), MM_SENTIMENT_STATS)


def fetch_aaii_allocation() -> list[list]:
    return _join_by_stat(fetch_mm_chart(MM_ALLOCATION_CHART_ID, MM_ALLOCATION_SLUG), MM_ALLOCATION_STATS)


# ──────────────────────────────────────────────────────────────────────────────
# Validation + storage
# ──────────────────────────────────────────────────────────────────────────────

class SeriesError(ValueError):
    pass


def check_series(name: str, pts: list[list], lo: float, hi: float,
                 prior_last_date: str | None, min_points: int) -> None:
    """Reject a reply that is out of range, older than what is stored, or
    implausibly short. Raises SeriesError; the caller keeps the prior CSV."""
    if not pts or len(pts) < min_points:
        raise SeriesError(f"{name}: {len(pts)} rows, expected at least {max(min_points, 1)}")
    bad = [row for row in pts for v in row[1:] if v not in (None, "") and not lo <= float(v) <= hi]
    if bad:
        raise SeriesError(f"{name}: {len(bad)} value(s) outside [{lo:g}, {hi:g}], first {bad[0]}")
    last = max(row[0] for row in pts)
    if prior_last_date and last < prior_last_date:
        raise SeriesError(f"{name}: reply ends {last}, stored data ends {prior_last_date}")


def drop_spikes(rows: list[list], ratio: float = 1.5) -> list[list]:
    """Drop single rows that sit `ratio`x above or below both neighbours."""
    keep = []
    for i, row in enumerate(rows):
        if 0 < i < len(rows) - 1:
            a, b, c = (float(r[1]) for r in (rows[i - 1], row, rows[i + 1]))
            if min(a, c) > b * ratio or max(a, c) * ratio < b:
                continue
        keep.append(row)
    return keep


def read_rows(path: Path) -> list[list[str]]:
    if not path.exists():
        return []
    with path.open() as f:
        reader = csv.reader(f)
        next(reader, None)
        return [row for row in reader if len(row) >= 2]


def clean_rows(spec: Series, rows: list[list]) -> list[list]:
    rows = [r for r in rows if r[0] >= spec.valid_from]
    return drop_spikes(rows) if spec.despike else rows


def store(name: str, reply: list[list]) -> list[list]:
    """Validate one fetched series and write its CSV; returns the stored rows.
    Raises SeriesError and leaves the file untouched when validation fails."""
    spec = CATALOG[name]
    prior = clean_rows(spec, read_rows(spec.path))
    reply = clean_rows(spec, [[str(r[0]), *r[1:]] for r in reply])
    floor = (int(len(prior) * 0.9) if spec.min_reply_rows is None
             else spec.min_reply_rows)
    check_series(name, [[r[0], *r[spec.key_columns:]] for r in reply],
                 spec.lo, spec.hi, prior[-1][0] if prior else None, floor)
    by_date = {tuple(r[:spec.key_columns]): r[spec.key_columns:] for r in prior} if spec.merge else {}
    for row in reply:
        key, cells = tuple(row[:spec.key_columns]), row[spec.key_columns:]
        if spec.key_columns == 2:
            datetime.date.fromisoformat(key[1])
        old = by_date.get(key, [""] * len(cells))
        by_date[key] = [new if new not in (None, "") else o for new, o in zip(cells, old)]
    rows = clean_rows(spec, [[*key, *by_date[key]] for key in sorted(by_date)])
    with spec.path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", *spec.columns])
        w.writerows(rows)
    return rows


# ──────────────────────────────────────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────────────────────────────────────

# Source -> the series it feeds, each with the call that fetches it.
SOURCES: dict[str, dict[str, Callable[[], list[list]]]] = {
    "koyfin_pe": {
        f"{lens}/{sid}": partial(koy_fundamental, KOYFIN_PE_KIDS[sid][0], key)
        for sid in SERIES for lens, key in (("forward", "f_pe"), ("trailing", "f_peltm"))
    },
    "koyfin_prices": {
        "spx_price": partial(koy_price, KOYFIN_SPX_KID),
        "rsp_price": partial(koy_price, KOYFIN_RSP_KID),
        "qqq_pe": partial(koy_fundamental, KOYFIN_QQQ_KID, "f_pe"),
        "qqq_price": partial(koy_price, KOYFIN_QQQ_KID),
        "qqew_price": partial(koy_price, KOYFIN_QQEW_KID),
        "uvxy_price": partial(koy_price, KOYFIN_UVXY_KID, UVXY_FROM),
    },
    "us10y": {"us10y": partial(koy_price, KOYFIN_US10Y_KID)},
    "fear_greed": {"fear_greed": fetch_fear_greed},
    "breadth": {
        "breadth": fetch_sp500_breadth,
        "ndx_breadth": fetch_ndx_breadth,
    },
    "advance_decline": {"sp500_ad": fetch_sp500_ad},
    "cftc": {
        "cftc_es": partial(fetch_cftc, "13874A"),
        "cftc_nq": partial(fetch_cftc, "209742"),
    },
    "aaii_sentiment": {"aaii_sentiment": fetch_aaii_sentiment},
    "aaii_allocation": {"aaii_allocation": fetch_aaii_allocation},
    "cboe_vix": {name: partial(fetch_cboe, name.upper())
                 for name in ("vix", "vix3m", "vix9d", "vix6m")},
    "cboe_vx": {"vx_settle": fetch_cboe_vx},
}


def stored_as_of(source: str) -> str | None:
    """Latest date every one of the source's stored series reaches."""
    dates = [rows[-1][0] for name in SOURCES[source] if (rows := read_rows(CATALOG[name].path))]
    return min(dates, default=None)


def run_status(failures: dict[str, dict[str, str]], prior_as_of: dict[str, str | None]) -> dict:
    """The committed record of this run, data/status.json:

    {"generated_at": ISO-8601 UTC,
     "sources": {source: {"ok": bool, "as_of": "YYYY-MM-DD" | None,
                          "prior_as_of": as_of before this run,
                          "error": str | None,
                          "missing": [series names], only when something failed}}}
    """
    sources = {}
    for source in SOURCES:
        failed = failures.get(source, {})
        entry = {
            "ok": not failed,
            "as_of": stored_as_of(source),
            "prior_as_of": prior_as_of[source],
            "error": "; ".join(failed.values()) or None,
        }
        if failed:
            entry["missing"] = sorted(failed)
        sources[source] = entry
    return {
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "sources": sources,
    }


def load_status() -> dict:
    """status.json, or an all-ok status read off the CSVs when it is absent."""
    if STATUS_JSON.exists():
        return json.loads(STATUS_JSON.read_text())
    as_of = {source: stored_as_of(source) for source in SOURCES}
    return run_status({}, as_of)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backfill-vx", action="store_true",
                        help="Merge monthly VX contracts from June 2013 through the daily window")
    args = parser.parse_args()
    if args.backfill_vx:
        rows = store("vx_settle", fetch_cboe_vx(backfill=True))
        print(f"vx_settle {len(rows)} rows, {rows[0][0]} through {rows[-1][0]}")
        return
    _mm_run.reset()
    for d in LENS_DIRS.values():
        d.mkdir(parents=True, exist_ok=True)
    prior_as_of = {source: stored_as_of(source) for source in SOURCES}
    failures: dict[str, dict[str, str]] = {}
    for source, fetchers in SOURCES.items():
        print(f"[{source}]")
        for name, fetch_fn in fetchers.items():
            try:
                rows = store(name, fetch_fn())
            except Exception as e:
                failures.setdefault(source, {})[name] = str(e)[:300]
                print(f"  {name:<16} FAILED, keeping prior CSV: {e}", file=sys.stderr)
                continue
            print(f"  {name:<16} {len(rows):>6} rows, last {rows[-1][0]}")
    status = run_status(failures, prior_as_of)
    STATUS_JSON.write_text(json.dumps(status, indent=2) + "\n")
    for source, entry in status["sources"].items():
        print(f"{source:<14} ok={entry['ok']!s:<5} as_of={entry['as_of']} error={entry['error']}")


if __name__ == "__main__":
    main()
