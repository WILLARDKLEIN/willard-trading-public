"""Ad-hoc CLI for the newsfeed data layer.

    python -m newsfeed.cli status
    python -m newsfeed.cli fetch NVDA AAPL
    python -m newsfeed.cli run --universe config/universe_sp500.txt --limit 20

`run` writes material items to logs/newsfeed_test.jsonl (the SAFE test feed),
never the live news_feed.jsonl.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime
from pathlib import Path

# Avast MITM: verify against the OS trust store, not certifi's static bundle.
import truststore
truststore.inject_into_ssl()

from dotenv import load_dotenv

_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(_ROOT / "secrets" / ".env")

from . import config                      # noqa: E402
from .aggregator import (gather_ticker, gather_universe, build_client,  # noqa: E402
                         source_configured, SOURCES)
from .cache import TTLCache               # noqa: E402
from . import feed_adapter                # noqa: E402


def _read_universe(path: Path, limit: int | None) -> list[str]:
    tickers = [ln.strip().upper() for ln in path.read_text(encoding="utf-8").splitlines()
               if ln.strip() and not ln.startswith("#")]
    return tickers[:limit] if limit else tickers


def cmd_status(_args) -> int:
    print(f"{'source':<12} {'tier':<13} {'configured':<11} ttl(s)")
    print("-" * 50)
    for name in config.ENABLED:
        tier = config.TIER.get(name, "?")
        ok = "yes" if source_configured(name) else "NO (key)"
        ttl = config.TTL.get(name, "-")
        print(f"{name:<12} {tier:<13} {ok:<11} {ttl}")
    print("-" * 50)
    keyless = sum(1 for n in config.ENABLED if config.TIER.get(n) == "keyless-free")
    print(f"{len(config.ENABLED)} sources | keyless-free: {keyless} | "
          f"attribution-guarded: {sorted(config.ATTRIBUTION_GUARD_SOURCES)}")
    return 0


async def _fetch(tickers: list[str]) -> None:
    cache = TTLCache()
    async with build_client() as client:
        for t in tickers:
            res = await gather_ticker(t, client, cache)
            mat = [e for e in res if e.material]
            print(f"\n=== {t}  ({len(res)} items, {len(mat)} material) ===")
            for e in res[:12]:
                flag = f"{e.category}/s{e.score}" if e.material else "-"
                when = datetime.fromtimestamp(e.item.datetime).strftime("%m-%d %H:%M") \
                    if e.item.datetime else "??"
                print(f"  [{e.item.source:<10}] {flag:<18} {when}  "
                      f"{e.item.headline[:80]}")
    print(f"\ncache: {cache.stats()}")


def cmd_fetch(args) -> int:
    if not args.tickers:
        print("usage: fetch TICKER [TICKER ...]", file=sys.stderr)
        return 2
    asyncio.run(_fetch([t.upper() for t in args.tickers]))
    return 0


def cmd_run(args) -> int:
    if args.universe:
        path = Path(args.universe)
        if not path.is_absolute():
            path = _ROOT / path
        tickers = _read_universe(path, args.limit)
    elif args.tickers:
        tickers = [t.upper() for t in args.tickers]
    else:
        print("run needs --universe FILE or positional tickers", file=sys.stderr)
        return 2

    cache = TTLCache()
    print(f"[run] {len(tickers)} tickers, concurrency={config.UNIVERSE_CONCURRENCY}")
    t0 = datetime.now()
    results = asyncio.run(gather_universe(tickers, cache=cache))
    dt = (datetime.now() - t0).total_seconds()

    out_path = Path(args.out) if args.out else feed_adapter.TEST_FEED
    if not out_path.is_absolute():
        out_path = _ROOT / out_path
    written = feed_adapter.write_records(results, out_path=out_path,
                                         min_score=args.min_score)
    total = sum(len(v) for v in results.values())
    material = sum(1 for v in results.values() for e in v if e.material)
    print(f"[run] {total} items, {material} material, {written} new -> {out_path}")
    print(f"[run] {dt:.1f}s | cache: {cache.stats()}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="newsfeed", description="free stock-news data layer")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("status", help="show sources + config")
    sp.set_defaults(func=cmd_status)

    fp = sub.add_parser("fetch", help="fetch + classify headlines for tickers")
    fp.add_argument("tickers", nargs="*")
    fp.set_defaults(func=cmd_fetch)

    rp = sub.add_parser("run", help="scan a universe -> test feed jsonl")
    rp.add_argument("tickers", nargs="*")
    rp.add_argument("--universe", help="path to ticker list (one per line)")
    rp.add_argument("--limit", type=int, default=None)
    rp.add_argument("--out", help="output jsonl (default logs/newsfeed_test.jsonl)")
    rp.add_argument("--min-score", type=int, default=4, dest="min_score")
    rp.set_defaults(func=cmd_run)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
