# newsfeed — free stock-news data layer (tckr-style)

Async, cached, gracefully-degrading aggregator over **free** stock-news
sources. Pattern borrowed from `tckr`: **one data layer, N output adapters**,
**TTL-cached per source**, **async fan-out**. Goal: stop each scanner
re-hitting Finnhub's 60/min ceiling by pooling + caching shared news pulls.

> **Status:** built on branch `newsfeed-datalayer`. ADDITIVE — does not modify
> any live daemon. Not yet wired into the running system. Standalone-test
> pending (see Resume below).

## Sources (5)

| source | tier | scoped by | notes |
|--------|------|-----------|-------|
| yahoo | keyless-free | symbol | per-ticker RSS, reliable |
| google | keyless-free | **name** | broad, noisy → attribution-guarded |
| stocktwits | keyless-free | symbol | social, flaky (429s expected) |
| sec | keyless-free | symbol | recent 8-K filings, authoritative |
| finnhub | keyed-free | symbol | needs `FINNHUB_KEY`; pooled + cached |

## Architecture

```
cli.py ──┐
         ├─> aggregator.gather_ticker(t)
feed_     │      ├─ asyncio.gather over enabled sources
adapter ──┘      ├─ per-(source,ticker) TTLCache  (cache.py)
                 ├─ dedup by url-hash int id       (models.url_id)
                 ├─ attribution guard on NAME-search sources only
                 │     (reuses daemon/news.headline_matches_ticker)
                 └─ classify each item
                       (reuses daemon/news.classify_material)
sources/{yahoo,googlenews,stocktwits,sec_edgar,finnhub_async}.py
```

- **Single coupling to live code:** `aggregator.py` + `names.py` import
  `daemon/news.py` (`classify_material`, `headline_matches_ticker`,
  `TICKER_ALIASES`) via `sys.path`. Same classifier + misattribution guard as
  production — no fork drift.
- **url-hash int id** keeps cross-source dedup working AND stays compatible
  with the live scanners' existing int-keyed `.seen` dedup.

## Security / threat model

Threat model is **unchanged** from the live system — same untrusted-text path,
no new tool exposure:

- News text never executes; only regex-classified + written to JSONL + (later)
  fed to LLM daemons that already run `claude --allowedTools ""`.
- HTML stripped/defanged on ingest (`models.strip_html`).
- **Misattribution guard** (`headline_matches_ticker`) applied to name-search
  sources (Google) — the only contamination vector. Per-symbol sources are
  scoped by construction.
- SEC EDGAR descriptive User-Agent set (required by SEC).
- `feed_adapter.write_records` **refuses to write the live `news_feed.jsonl`**
  (which drives trade firing) unless `force=True`. Default target is the
  separate `logs/newsfeed_test.jsonl`.

## Usage

```bash
# from willard-trading/, using the newsfeed venv:
python -m newsfeed.cli status
python -m newsfeed.cli fetch NVDA AAPL
python -m newsfeed.cli run --universe config/universe_sp500.txt --limit 20
```

## Resume checklist (next session)

1. Create isolated venv (keeps live trading venv untouched):
   `py -3.11 -m venv newsfeed/.venv`
   then install via the WORKING base pip (venv pip 22.x fails Avast TLS):
   `<base py> -m pip --python newsfeed/.venv/Scripts/python.exe install httpx truststore python-dotenv requests`
   (`requests` is only needed because `daemon/news.py` imports it.)
2. `newsfeed/.venv/Scripts/python -m newsfeed.cli status`
3. `... fetch NVDA AAPL TSLA` — verify each source returns live items, check
   cache hit on a second pass, confirm graceful degrade if a source 429s.
4. `... run --universe config/universe_sp500.txt --limit 15` — confirm it
   writes `logs/newsfeed_test.jsonl` (NOT the live feed) + report cache stats /
   Finnhub-call savings.
5. Only after validation: decide integration (wire into `news_scanner.py` as a
   shared cached layer) — a separate, reviewed change.
```
