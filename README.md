# willard-trading

Agentic equities trading system. 14 background daemons (live since May 2025)
covering scanners, position management, hedging, news + earnings reaction,
broker failover, and a watchdog/heartbeat layer.

- **Brokers**: Tradier (autonomous OTOCO) + Webull (suggestion-only via
  Telegram) + Alpaca (paper)
- **Reasoning tiers**: Claude Haiku for tactical scans, Sonnet for open/close
  briefs, multi-pass `/analyze` debate for high-conviction setups
- **Data**: `newsfeed/` — async fan-out aggregator over Yahoo, Google News,
  SEC EDGAR, Finnhub (per-source TTL cache, attribution guard,
  noise/13F/price-move filter, analyst-firm token gate)
- **Strategies**: Womack post-earnings + analyst upgrade + PEAD scan +
  short-term Hunter (Alpaca paper) + decorative hedge layer
- **Reliability**: cross-platform failover (Windows primary ↔ Linux
  standby on Tailscale), supervisor watchdog, per-daemon health checker,
  decision log + outcome labeling for offline review

## Repo layout

```
daemon/           # 14 daemons + supervisor + health + failover
newsfeed/         # async aggregator data layer (this fork's focus)
config/           # YAML strategies, thresholds, watchlists
docs/             # runbook, failover, telegram setup, backlog
secrets/          # .env.example only; real .env is gitignored
```

## Status

Live since May 2025. This is the **sanitized public mirror** — operational
deployment runs against a private repo with broker tokens, tailnet hostnames,
and real watchlists. The public mirror is for reading the architecture and
the daemon contracts, not for cloning to run trades.

## Setup (for the curious)

1. `cp secrets/.env.example secrets/.env` — fill in Tradier sandbox token,
   Finnhub key, Telegram bot, Pushover (optional)
2. `python -m venv .venv && .venv\Scripts\pip install -r requirements.txt`
3. `daemon/launch_all.ps1` — boots all daemons, rotates logs
4. For failover: `setx SPARK_HOST 'user@host.tailnet.ts.net'`

## License

Personal project. No license granted for use, redistribution, or trading
against this code. Read it; don't run it.
