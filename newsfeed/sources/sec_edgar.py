"""SEC EDGAR recent 8-K filings as material-event news. Keyless.

Authoritative (filed by the company), zero false attribution. Maps ticker->CIK
via the public company_tickers.json (fetched once, long-TTL cached in-process),
then reads the submissions feed and surfaces recent 8-K current reports.

SEC requires a descriptive User-Agent with contact info (set on the shared
client in aggregator). Rate policy: <=10 req/s — fine at our cadence.
"""
from __future__ import annotations

import time

import httpx

from ..config import SEC_TICKER_MAP_TTL
from ..models import NewsItem, parse_iso

NAME = "sec"
_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
_SUBMISSIONS = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
_FORMS = {"8-K", "8-K/A"}
_MAX_FILINGS = 8
_MAX_AGE_DAYS = 14

# Module-global ticker->CIK map cache (rarely changes).
_map: dict[str, int] = {}
_map_expiry: float = 0.0


async def _ticker_map(client: httpx.AsyncClient) -> dict[str, int]:
    global _map, _map_expiry
    if _map and time.time() < _map_expiry:
        return _map
    try:
        r = await client.get(_TICKERS_URL)
        r.raise_for_status()
        data = r.json()
    except Exception:
        return _map  # keep stale map if refresh fails
    m: dict[str, int] = {}
    for row in (data.values() if isinstance(data, dict) else []):
        t = str(row.get("ticker", "")).upper()
        cik = row.get("cik_str")
        if t and isinstance(cik, int):
            m[t] = cik
    if m:
        _map = m
        _map_expiry = time.time() + SEC_TICKER_MAP_TTL
    return _map


async def fetch(ticker: str, client: httpx.AsyncClient) -> list[NewsItem]:
    cmap = await _ticker_map(client)
    cik = cmap.get(ticker.upper())
    if cik is None:
        return []
    try:
        r = await client.get(_SUBMISSIONS.format(cik=cik))
        r.raise_for_status()
        data = r.json()
    except Exception:
        return []
    recent = (data.get("filings", {}) or {}).get("recent", {}) or {}
    forms = recent.get("form", []) or []
    dates = recent.get("filingDate", []) or []
    docs = recent.get("primaryDocument", []) or []
    accs = recent.get("accessionNumber", []) or []
    descs = recent.get("primaryDocDescription", []) or []
    cutoff = time.time() - _MAX_AGE_DAYS * 86400

    items: list[NewsItem] = []
    for i, form in enumerate(forms):
        if len(items) >= _MAX_FILINGS:
            break
        if form not in _FORMS:
            continue
        ts = parse_iso(dates[i]) if i < len(dates) else 0
        if ts and ts < cutoff:
            continue
        acc = accs[i] if i < len(accs) else ""
        doc = docs[i] if i < len(docs) else ""
        desc = (descs[i] if i < len(descs) else "") or "Current report"
        acc_nodash = acc.replace("-", "")
        url = (f"https://www.sec.gov/Archives/edgar/data/{cik}/"
               f"{acc_nodash}/{doc}") if acc_nodash and doc else \
              f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}"
        items.append(NewsItem(
            ticker=ticker.upper(),
            headline=f"SEC {form}: {desc}",
            summary=f"Filed {dates[i] if i < len(dates) else '?'}",
            source="sec",
            url=url,
            datetime=ts,
        ))
    return items
