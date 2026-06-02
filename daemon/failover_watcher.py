"""Failover watcher — Spark standby promotion (active-passive).

Windows is primary and runs the 12-daemon stack; its watchdog pushes a
heartbeat to this node every ~10min. This watcher, on the Spark:

  - heartbeat fresh   -> stay dormant
  - heartbeat stale   -> Windows is down: claim the primary lease, run
                         launch_all.sh, become the live trading stack
  - lease == spark    -> act as the Spark's own watchdog (keep the 12
                         daemons alive)

Failback to Windows is MANUAL (failback.ps1) — automatic failback would
flap.

SPLIT-BRAIN NOTE: if the Spark<->Windows link partitions, this watcher
cannot tell "Windows down" from "link down" and may promote while Windows
still trades. Mitigated by the 30-min stale threshold. For real-money
trading this needs a third-party arbiter; acceptable for sandbox paper.

Runs under systemd (Restart=always). NOT part of launch_all — it must
survive a stack relaunch.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs"
HEARTBEAT = LOGS / ".windows_heartbeat.json"
LEASE = LOGS / ".primary_lease.json"
LAUNCH = ROOT / "daemon" / "launch_all.sh"
WATCHER_LOG = LOGS / "failover_watcher.log"

POLL_SECONDS = 300        # check every 5 min
STALE_SECONDS = 1800      # heartbeat older than 30 min => Windows down
PROMOTE_AFTER = 2         # require N consecutive stale checks before promote
THIS_HOST = "spark"
WINDOWS_HOST = "100.109.62.29"  # Windows primary on tailnet (willard-home)

EXPECTED = [
    "monitor", "bot_runner", "news_scanner", "supervisor", "scanner_womack",
    "scanner_news_event", "scanner_pead", "position_manager", "eod_report",
    "strategist", "hedge_manager", "outcome_labeler", "health_checker",
    "alpaca_hunter",
]


def log(msg: str) -> None:
    line = f"{datetime.now().isoformat(timespec='seconds')} {msg}"
    print(line, flush=True)
    try:
        LOGS.mkdir(parents=True, exist_ok=True)
        with WATCHER_LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except Exception:
        return {}


def read_lease() -> str:
    return _read_json(LEASE).get("primary", "windows")


def write_lease(primary: str) -> None:
    LEASE.parent.mkdir(parents=True, exist_ok=True)
    LEASE.write_text(json.dumps({
        "primary": primary, "ts": time.time(), "set_by": THIS_HOST,
    }))


def heartbeat_age() -> float:
    ts = _read_json(HEARTBEAT).get("ts", 0)
    return (time.time() - ts) if ts else float("inf")


def alive_daemons() -> set[str]:
    try:
        out = subprocess.run(["pgrep", "-af", "willard-trading/daemon/"],
                             capture_output=True, text=True, timeout=10)
    except Exception:
        return set()
    found: set[str] = set()
    for line in out.stdout.splitlines():
        for name in EXPECTED:
            if f"daemon/{name}.py" in line:
                found.add(name)
    return found


def launch_stack() -> None:
    log("running launch_all.sh")
    try:
        subprocess.run(["bash", str(LAUNCH)], timeout=120,
                       capture_output=True, text=True)
    except Exception as e:
        log(f"launch_all.sh error: {e}")


def telegram_notify(text: str) -> None:
    """Best-effort one-off operational alert — self-contained."""
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / "secrets" / ".env")
        import requests
        tok = os.environ.get("TELEGRAM_TOKEN", "")
        chat = os.environ.get("TELEGRAM_CHAT_ID", "")
        if tok and chat:
            requests.post(
                f"https://api.telegram.org/bot{tok}/sendMessage",
                json={"chat_id": chat, "text": text}, timeout=10)
    except Exception as e:
        log(f"telegram notify failed: {e}")


def windows_reachable() -> bool:
    """Active arbiter check: is the Windows primary reachable on the tailnet?

    A stale heartbeat while Windows is still UP means the heartbeat simply
    was not delivered (e.g. THIS node was offline and missed the pushes) —
    NOT that Windows died. Promoting then double-trades (bitten twice).
    tailscale ping is app-level (Windows blocks ICMP), so it cleanly answers
    "is Windows there?". Reachable => do NOT take over.
    """
    try:
        r = subprocess.run(
            ["tailscale", "ping", "--timeout=3s", "--c=1", WINDOWS_HOST],
            capture_output=True, text=True, timeout=12)
        return r.returncode == 0 and "pong" in (r.stdout or "").lower()
    except Exception as e:
        log(f"windows_reachable check error: {e}")
        return False


def promote() -> None:
    log("PROMOTE — Windows heartbeat stale, Spark taking over")
    write_lease("spark")
    launch_stack()
    telegram_notify(
        "FAILOVER: Windows heartbeat stale >30min. Spark standby "
        "promoted to primary — trading stack now running there. "
        "Run failback.ps1 on Windows once it is back.")


def main() -> int:
    log(f"failover_watcher boot — poll {POLL_SECONDS}s, stale {STALE_SECONDS}s, "
        f"promote after {PROMOTE_AFTER} consecutive stale checks")
    stale_streak = 0
    while True:
        try:
            lease = read_lease()
            age = heartbeat_age()
            if lease == "spark":
                stale_streak = 0
                # Arbiter: if we hold primary but Windows is actually reachable,
                # this is a stale-heartbeat false promote (we were offline), not
                # a real outage. Cede back instead of double-trading.
                if windows_reachable():
                    log("primary=spark BUT Windows reachable on tailnet — "
                        "ceding to windows (false promote, not an outage); "
                        "not launching.")
                    write_lease("windows")
                    time.sleep(POLL_SECONDS)
                    continue
                alive = alive_daemons()
                missing = [d for d in EXPECTED if d not in alive]
                if missing:
                    log(f"primary=spark — {len(missing)} daemon(s) down "
                        f"{missing}, relaunching")
                    launch_stack()
                else:
                    log(f"primary=spark — all {len(EXPECTED)} daemons alive")
            elif age > STALE_SECONDS:
                stale_streak += 1
                log(f"primary=windows, heartbeat stale (age {age:.0f}s, "
                    f"streak {stale_streak}/{PROMOTE_AFTER})")
                if stale_streak >= PROMOTE_AFTER:
                    if windows_reachable():
                        log("heartbeat stale but Windows reachable — NOT "
                            "promoting (delivery gap, not outage); streak reset.")
                        stale_streak = 0
                    else:
                        promote()
                        stale_streak = 0
            else:
                if stale_streak:
                    log(f"heartbeat recovered (age {age:.0f}s) — streak reset")
                stale_streak = 0
                log(f"dormant — windows primary, heartbeat age {age:.0f}s")
        except Exception as e:
            log(f"loop error: {e}")
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    sys.exit(main())
