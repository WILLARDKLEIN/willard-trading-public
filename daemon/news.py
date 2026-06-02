"""Finnhub news client + material-catalyst detection.

Docs: https://finnhub.io/docs/api
Free tier: 60 calls/min — plenty for periodic polls.

Public API:
    NewsClient(api_key).company_news(ticker, lookback_days=1)
    classify_material(item) -> (is_material, category, score)

Material categories:
    earnings_beat | earnings_miss | guidance_raise | guidance_cut
    downgrade | upgrade | acquisition | lawsuit | recall
    sector_macro | analyst_pt_change | insider | regulatory
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable

import requests

FINNHUB_BASE = "https://finnhub.io/api/v1"


@dataclass
class NewsItem:
    ticker: str
    headline: str
    summary: str
    source: str
    url: str
    datetime: int  # unix seconds
    id: int

    @classmethod
    def from_finnhub(cls, raw: dict, ticker: str) -> "NewsItem":
        return cls(
            ticker=ticker,
            headline=raw.get("headline", ""),
            summary=raw.get("summary", ""),
            source=raw.get("source", ""),
            url=raw.get("url", ""),
            datetime=int(raw.get("datetime", 0)),
            id=int(raw.get("id", 0)),
        )


class NewsClient:
    def __init__(self, api_key: str | None = None):
        self.api_key = api_key or os.environ.get("FINNHUB_KEY", "")
        if not self.api_key:
            raise RuntimeError("FINNHUB_KEY missing in secrets/.env")
        self.session = requests.Session()

    def _get(self, path: str, params: dict | None = None) -> object:
        params = dict(params or {})
        params["token"] = self.api_key
        r = self.session.get(f"{FINNHUB_BASE}{path}", params=params, timeout=15)
        r.raise_for_status()
        return r.json()

    def company_news(self, ticker: str, lookback_days: int = 1) -> list[NewsItem]:
        to_d = datetime.utcnow().date()
        from_d = to_d - timedelta(days=lookback_days)
        data = self._get("/company-news", {
            "symbol": ticker,
            "from": from_d.isoformat(),
            "to": to_d.isoformat(),
        })
        if not isinstance(data, list):
            return []
        return [NewsItem.from_finnhub(d, ticker) for d in data]

    def general_news(self, category: str = "general") -> list[dict]:
        """Macro / general market news."""
        data = self._get("/news", {"category": category})
        return data if isinstance(data, list) else []

    def quote(self, ticker: str) -> dict:
        return self._get("/quote", {"symbol": ticker})

    def recommendations(self, ticker: str) -> list[dict]:
        """Aggregated analyst recommendations by month.

        Returns list of {period, buy, hold, sell, strongBuy, strongSell, symbol}.
        Most recent month first.
        """
        data = self._get("/stock/recommendation", {"symbol": ticker})
        return data if isinstance(data, list) else []

    def price_target(self, ticker: str) -> dict:
        """Aggregated analyst price target.

        Returns {targetHigh, targetLow, targetMean, targetMedian, lastUpdated, ...}.
        Premium endpoint — returns 403 on free tier.
        """
        data = self._get("/stock/price-target", {"symbol": ticker})
        return data if isinstance(data, dict) else {}

    def earnings_calendar(self, from_date: str, to_date: str,
                           symbol: str | None = None) -> list[dict]:
        """Finnhub earnings calendar. Free tier supports basic queries.

        Each entry: {date, epsActual, epsEstimate, hour, quarter, revenueActual,
                     revenueEstimate, symbol, year}.
        """
        params = {"from": from_date, "to": to_date}
        if symbol:
            params["symbol"] = symbol
        data = self._get("/calendar/earnings", params)
        if not isinstance(data, dict):
            return []
        return data.get("earningsCalendar", []) or []


# === Material catalyst classifier ===

_PATTERNS: dict[str, list[re.Pattern]] = {
    "earnings_beat": [
        re.compile(r"\bbeats?\b.*\b(estimate|expectation|forecast)", re.I),
        re.compile(r"\btops?\b.*\bestimate", re.I),
        re.compile(r"\bcrushed?\b.*\bearnings", re.I),
    ],
    "earnings_miss": [
        re.compile(r"\bmiss(?:es|ed)?\b.*\b(estimate|expectation|forecast)", re.I),
        re.compile(r"\bfalls?\s+short\b", re.I),
        re.compile(r"\bdisappointing\s+earnings", re.I),
    ],
    "guidance_raise": [
        re.compile(r"\braises?\b.*\bguidance", re.I),
        re.compile(r"\b(boost|hikes|lifts)\b.*\boutlook", re.I),
        re.compile(r"\bguidance\b.*\bahead\b", re.I),
    ],
    "guidance_cut": [
        re.compile(r"\bcuts?\b.*\bguidance", re.I),
        re.compile(r"\blowers?\b.*\boutlook", re.I),
        re.compile(r"\bwithdraws?\b.*\bguidance", re.I),
    ],
    "downgrade": [
        re.compile(r"\bdowngrade", re.I),
        re.compile(r"\bcuts?\s+(?:to|rating)\b", re.I),
        re.compile(r"\bsell\s+rating\b", re.I),
    ],
    "upgrade": [
        re.compile(r"\bupgrade", re.I),
        re.compile(r"\b(raises|lifts)\s+(?:to|rating|target)\b", re.I),
        re.compile(r"\bbuy\s+rating\b", re.I),
    ],
    "acquisition": [
        re.compile(r"\bacqui(?:re|sition|res|red|ring)\b", re.I),
        re.compile(r"\bbuys?\s+\w+\s+for\s+\$", re.I),
        re.compile(r"\bmerger\b", re.I),
        re.compile(r"\btakeover\b", re.I),
    ],
    "lawsuit": [
        re.compile(r"\blawsuit", re.I),
        re.compile(r"\b(sues?|sued)\b", re.I),
        re.compile(r"\binvestig", re.I),
        re.compile(r"\bsubpoena", re.I),
    ],
    "recall": [
        re.compile(r"\brecall\b", re.I),
        re.compile(r"\bdefect", re.I),
        re.compile(r"\bsafety\s+(?:issue|concern)", re.I),
    ],
    "analyst_pt_change": [
        re.compile(r"\bprice\s+target\b", re.I),
        re.compile(r"\bpt\s+(?:to|raised|cut)", re.I),
    ],
    "regulatory": [
        re.compile(r"\b(SEC|FDA|FTC|DOJ)\b", re.I),
        re.compile(r"\bapproval", re.I),
        re.compile(r"\brejected?\b.*\b(filing|approval)", re.I),
        re.compile(r"\btariff", re.I),
    ],
    "insider": [
        re.compile(r"\binsider\s+(?:buy|sell)", re.I),
        re.compile(r"\bCEO\s+(?:buys?|sells?)", re.I),
        re.compile(r"\bForm\s+4\b", re.I),
    ],
}

# Weights — higher = more market-moving
_WEIGHTS = {
    "earnings_beat": 8,
    "earnings_miss": 9,
    "guidance_raise": 8,
    "guidance_cut": 9,
    "downgrade": 6,
    "upgrade": 5,
    "acquisition": 9,
    "lawsuit": 4,
    "recall": 7,
    "analyst_pt_change": 3,
    "regulatory": 6,
    "insider": 3,
}


def classify_material(item: NewsItem) -> tuple[bool, str | None, int]:
    """Return (is_material, category, score). Score 0-10."""
    text = f"{item.headline}\n{item.summary}"
    best_cat = None
    best_score = 0
    for cat, patterns in _PATTERNS.items():
        for p in patterns:
            if p.search(text):
                w = _WEIGHTS.get(cat, 1)
                if w > best_score:
                    best_score = w
                    best_cat = cat
                break
    return (best_score >= 4, best_cat, best_score)


# Ticker → company name tokens for headline-ticker consistency check.
# Lowercase. Any match in headline = valid attribution.
# Tickers not listed fall back to bare ticker symbol.
TICKER_ALIASES: dict[str, set[str]] = {
    "AAPL": {"apple"},
    "MSFT": {"microsoft"},
    "NVDA": {"nvidia"},
    "GOOGL": {"alphabet", "google"},
    "GOOG": {"alphabet", "google", "youtube", "waymo", "deepmind"},
    "AMZN": {"amazon"},
    "META": {"meta", "facebook"},
    "TSLA": {"tesla"},
    "AVGO": {"broadcom"},
    "JPM": {"jpmorgan", "jp morgan", "j.p. morgan"},
    "LLY": {"eli lilly", "lilly"},
    "V": {"visa"},
    "MA": {"mastercard"},
    "UNH": {"unitedhealth", "united health"},
    "XOM": {"exxon"},
    "JNJ": {"johnson & johnson", "j&j"},
    "PG": {"procter", "p&g"},
    "HD": {"home depot"},
    "COST": {"costco"},
    "MRK": {"merck"},
    "ABBV": {"abbvie"},
    "KO": {"coca-cola", "coca cola"},
    "PEP": {"pepsico", "pepsi"},
    "AMD": {"advanced micro", "amd"},
    "INTC": {"intel"},
    "QCOM": {"qualcomm"},
    "CSCO": {"cisco"},
    "CRM": {"salesforce"},
    "ORCL": {"oracle"},
    "MRVL": {"marvell"},
    "LRCX": {"lam research"},
    "COHR": {"coherent"},
    "LITE": {"lumentum"},
    "MSTR": {"microstrategy", "strategy"},
    "BA": {"boeing"},
    "NEE": {"nextera"},
    "VST": {"vistra"},
    "NUE": {"nucor"},
    "PLD": {"prologis"},
    "EQIX": {"equinix"},
    "RTX": {"raytheon", "rtx"},
    "COIN": {"coinbase"},
    "PYPL": {"paypal"},
    "KKR": {"kkr"},
    "ZETA": {"zeta"},
    "SNAP": {"snapchat", "snap"},
    "UBER": {"uber"},
    "LYFT": {"lyft"},
    "SPOT": {"spotify"},
    "PINS": {"pinterest"},
    "RBLX": {"roblox"},
    "PLTR": {"palantir"},
    "CRWD": {"crowdstrike"},
    "ZS": {"zscaler"},
    "OKTA": {"okta"},
    "NOW": {"servicenow"},
    "DDOG": {"datadog"},
    "MDB": {"mongodb"},
    "SNOW": {"snowflake"},
}


# Dominant-entity overrides. If the headline contains any phrase from a group,
# the article's canonical subject is the mapped ticker — regardless of Finnhub's
# feed label. Used to block cross-company contamination (e.g., Alphabet article
# mis-tagged as META). Phrases must be specific enough to avoid false positives.
_DOMINANT_OVERRIDES: list[tuple[list[str], str]] = [
    (["alphabet", "google i/o", "waymo", "google cloud", "deepmind",
      "gemini ai", "googl"], "GOOG"),
    (["facebook", "threads app", "meta ai", "meta platforms",
      "instagram stories", "whatsapp"], "META"),
    (["salesforce"], "CRM"),
    (["zeta global", "zeta marketing", "zeta"], "ZETA"),
    (["anthropic ceo", "anthropic raises", "anthropic's", "anthropic model",
      "anthropic funding", "anthropic claude", "anthropic acqui"], "ANTHROPIC"),
    # BAE Systems PLC (UK defense, LSE:BA.) is NOT Boeing (NYSE:BA)
    (["bae systems", "bae plc", "bae defence", "bae defense"], "BAE_SYSTEMS"),
    # NextEra/Dominion merger → NEE, not INTC or anything else
    (["nextera energy", "nextera-dominion", "nextera's acquisition",
      "nextera acquisition", "dominion energy", "dominion merger",
      "dominion power", "$67 billion electric", "67b nextera"], "NEE"),
    # Bloom Energy (BE / NYSE:BE) is NOT Oracle (ORCL)
    (["bloom energy", "bloom fuel cell", "bloom's valuation"], "BLOOM_ENERGY"),
    # Gilead Sciences (GILD) is NOT J&J (JNJ)
    (["gilead sciences", "gilead's", "biktarvy", "veklury"], "GILD"),
]


def headline_matches_ticker(headline: str, ticker: str) -> bool:
    """Return True if headline plausibly references this ticker's company.

    Guards against upstream Finnhub ticker misattribution (e.g. CRM tagged on
    ZETA article, or Alphabet/GOOG article tagged as META). Checks:
    1. Any alias or bare ticker symbol appears in the headline (primary match).
    2. Dominant-entity override: if the headline unambiguously identifies a
       DIFFERENT company, reject even if primary match would have been empty.
    """
    h = headline.lower()
    aliases = TICKER_ALIASES.get(ticker, set())
    # Long-form aliases: substring match is fine (usually multi-word, specific)
    if any(a in h for a in aliases):
        return True
    # Bare ticker: match the UPPERCASE symbol in the ORIGINAL-case headline
    # (financial headlines capitalize tickers, e.g. "COST jumps 5%"). Matching
    # the lowercased form let common-word tickers (COST->"cost", ON->"on",
    # KEY->"key") match any headline containing that word -> false positives.
    if re.search(r'\b' + re.escape(ticker.upper()) + r'\b', headline):
        return True
    # Cross-company contamination guard: headline names a different canonical
    # entity and the claimed ticker is not that entity.
    for phrases, canonical in _DOMINANT_OVERRIDES:
        if any(p in h for p in phrases) and canonical != ticker:
            return False
    return False


def scan_tickers(client: NewsClient, tickers: Iterable[str],
                  lookback_days: int = 1,
                  seen_ids: set[int] | None = None,
                  min_score: int = 4) -> list[tuple[NewsItem, str, int]]:
    """Yield (item, category, score) for each new material headline."""
    seen_ids = seen_ids if seen_ids is not None else set()
    out: list[tuple[NewsItem, str, int]] = []
    for ticker in tickers:
        try:
            items = client.company_news(ticker, lookback_days=lookback_days)
        except Exception as e:
            print(f"[NEWS ERR] {ticker}: {e}")
            continue
        for it in items:
            if it.id in seen_ids:
                continue
            material, cat, score = classify_material(it)
            seen_ids.add(it.id)
            if material and score >= min_score:
                out.append((it, cat or "unknown", score))
        time.sleep(0.05)
    return out
