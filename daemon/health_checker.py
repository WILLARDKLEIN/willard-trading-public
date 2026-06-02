"""Health checker — system watchdog with self-correction.

Every 10 minutes:
  1. Verify all expected daemons running (process list filter)
  2. Verify state.json + supervisor.jsonl fresh during market hours
  3. Probe Tradier + Telegram + Finnhub APIs
  4. Scan recent daemon logs for error spikes (>= 5 stack traces in 30min)

Self-correction tiers:
  - WARN (one Telegram alert + log): missing fresh data but daemon alive
  - FIX (auto-relaunch dead daemon): single missing daemon. Track relaunch
    count; if 3 relaunches/hour for same daemon, escalate.
  - ESCALATE: write logs/.strategist_escalate.json with reason; Sonnet
    strategist picks up next 60s poll.

Run: .venv\\Scripts\\python.exe daemon\\health_checker.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import datetime, time as dtime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from _boot import configure_io
configure_io()

import truststore
truststore.inject_into_ssl()

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))
load_dotenv(ROOT / "secrets" / ".env")

from telegram_bot import TelegramBot  # noqa: E402
from tradier import Tradier, TradierConfig  # noqa: E402

LOGS = ROOT / "logs"
DAEMON_LOGS = LOGS / "daemon_logs"
HEALTH_LOG = LOGS / "health.jsonl"
RELAUNCH_HISTORY = LOGS / ".health_relaunches.json"
ESCALATE_FLAG = LOGS / ".strategist_escalate.json"
ALERT_THROTTLE = LOGS / ".health_alert_throttle.json"

ET = ZoneInfo("America/New_York")
CYCLE_MINUTES = 10
IS_WINDOWS = sys.platform == "win32"
EXPECTED_DAEMONS = [
    "monitor.py", "bot_runner.py", "news_scanner.py", "supervisor.py",
    "scanner_womack.py", "scanner_news_event.py", "scanner_pead.py",
    "position_manager.py", "eod_report.py", "strategist.py",
    "hedge_manager.py", "outcome_labeler.py", "alpaca_hunter.py",
]

STATE_STALE_SECONDS = 600       # state.json must be <10min during mkt hrs
SUP_STALE_SECONDS = 1800        # supervisor.jsonl must append <30min during mkt hrs
ERROR_SPIKE_THRESHOLD = 5
ERROR_SPIKE_WINDOW_SECONDS = 1800
MAX_RELAUNCHES_PER_HOUR = 3
ALERT_THROTTLE_SECONDS = 1800  # don't repeat the same alert within 30min


def in_market_hours() -> bool:
    now_et = datetime.now(ET)
    if now_et.weekday() >= 5:
        return False
    return dtime(9, 30) <= now_et.time() <= dtime(16, 0)


def running_daemons() -> dict[str, list[int]]:
    """Return {script_name: [pids]} for python processes running our daemons."""
    return _running_windows() if IS_WINDOWS else _running_posix()


def _running_windows() -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
             "Where-Object { $_.CommandLine -like '*willard-trading*' } | "
             "Select-Object ProcessId, CommandLine | ConvertTo-Json -Compress"],
            capture_output=True, text=True, timeout=15, encoding="utf-8",
        )
        if result.returncode != 0:
            return out
        raw = result.stdout.strip()
        if not raw:
            return out
        data = json.loads(raw)
        if isinstance(data, dict):
            data = [data]
        for p in data:
            cmd = p.get("CommandLine", "") or ""
            for script in EXPECTED_DAEMONS:
                if script in cmd:
                    out.setdefault(script, []).append(p.get("ProcessId"))
    except Exception as e:
        print(f"[HEALTH ERR] daemon list: {e}", file=sys.stderr)
    return out


def _running_posix() -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    try:
        result = subprocess.run(
            ["pgrep", "-af", "willard-trading/daemon/"],
            capture_output=True, text=True, timeout=15,
        )
        for line in result.stdout.splitlines():
            parts = line.split(None, 1)
            if len(parts) < 2:
                continue
            pid_s, cmd = parts
            for script in EXPECTED_DAEMONS:
                if f"daemon/{script}" in cmd:
                    try:
                        out.setdefault(script, []).append(int(pid_s))
                    except ValueError:
                        pass
    except Exception as e:
        print(f"[HEALTH ERR] daemon list: {e}", file=sys.stderr)
    return out


def file_age_seconds(path: Path) -> float | None:
    if not path.exists():
        return None
    return time.time() - path.stat().st_mtime


def jsonl_append_age(path: Path) -> float | None:
    """Time since most recent ts in JSONL (not file mtime)."""
    if not path.exists():
        return None
    try:
        last = path.read_text(encoding="utf-8").strip().split("\n")[-1]
        rec = json.loads(last)
        ts = rec.get("ts")
        return time.time() - ts if ts else None
    except Exception:
        return None


def count_recent_errors(daemon: str, window_seconds: int) -> int:
    log_path = DAEMON_LOGS / f"{daemon.replace('.py', '')}.log"
    if not log_path.exists():
        return 0
    cutoff = time.time() - window_seconds
    if log_path.stat().st_mtime < cutoff:
        return 0
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return 0
    # Crude — count Traceback occurrences in tail
    tail = text[-50000:]
    return tail.count("Traceback (most recent call last):")


def probe_tradier(client: Tradier) -> tuple[bool, str]:
    try:
        client.quote("NVDA")
        return True, "ok"
    except Exception as e:
        return False, str(e)[:200]


def probe_finnhub() -> tuple[bool, str]:
    import os
    key = os.environ.get("FINNHUB_KEY", "")
    if not key:
        return False, "no key"
    try:
        r = requests.get(f"https://finnhub.io/api/v1/quote?symbol=NVDA&token={key}",
                          timeout=10)
        r.raise_for_status()
        return True, "ok"
    except Exception as e:
        return False, str(e)[:200]


def probe_telegram(bot: TelegramBot | None) -> tuple[bool, str]:
    if bot is None:
        return False, "not wired"
    try:
        r = requests.get(
            f"https://api.telegram.org/bot{bot.cfg.token}/getMe",
            timeout=10)
        r.raise_for_status()
        return True, "ok"
    except Exception as e:
        return False, str(e)[:200]


def load_relaunches() -> dict[str, list[float]]:
    if not RELAUNCH_HISTORY.exists():
        return {}
    try:
        return json.loads(RELAUNCH_HISTORY.read_text())
    except Exception:
        return {}


def save_relaunches(history: dict[str, list[float]]) -> None:
    cutoff = time.time() - 3600
    pruned = {k: [t for t in v if t >= cutoff] for k, v in history.items()}
    RELAUNCH_HISTORY.parent.mkdir(parents=True, exist_ok=True)
    RELAUNCH_HISTORY.write_text(json.dumps(pruned))


def relaunch_daemon(script: str) -> bool:
    """Detached-launch a dead daemon — PowerShell on Windows, Popen on POSIX."""
    return _relaunch_windows(script) if IS_WINDOWS else _relaunch_posix(script)


def _relaunch_windows(script: str) -> bool:
    py = str(ROOT / ".venv" / "Scripts" / "python.exe")
    script_path = str(ROOT / "daemon" / script)
    log = str(DAEMON_LOGS / f"{script.replace('.py', '')}.log")
    err = str(DAEMON_LOGS / f"{script.replace('.py', '')}.err")
    cmd = [
        "powershell", "-NoProfile", "-Command",
        f"Start-Process -FilePath '{py}' -ArgumentList '-u {script_path}' "
        f"-WorkingDirectory '{ROOT}' -RedirectStandardOutput '{log}' "
        f"-RedirectStandardError '{err}' -WindowStyle Hidden",
    ]
    try:
        subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        return True
    except Exception as e:
        print(f"[HEALTH RELAUNCH ERR] {script}: {e}", file=sys.stderr)
        return False


def _relaunch_posix(script: str) -> bool:
    py = str(ROOT / ".venv" / "bin" / "python")
    script_path = str(ROOT / "daemon" / script)
    base = script.replace(".py", "")
    DAEMON_LOGS.mkdir(parents=True, exist_ok=True)
    try:
        with open(DAEMON_LOGS / f"{base}.log", "a") as log, \
             open(DAEMON_LOGS / f"{base}.err", "a") as err:
            subprocess.Popen([py, "-u", script_path], cwd=str(ROOT),
                             stdout=log, stderr=err, start_new_session=True)
        return True
    except Exception as e:
        print(f"[HEALTH RELAUNCH ERR] {script}: {e}", file=sys.stderr)
        return False


def escalate(reason: str) -> None:
    ESCALATE_FLAG.parent.mkdir(parents=True, exist_ok=True)
    ESCALATE_FLAG.write_text(json.dumps({
        "ts": time.time(),
        "reason": reason,
        "source": "health_checker",
    }))


def should_alert(key: str) -> bool:
    """Throttle repeat alerts on the same key."""
    if not ALERT_THROTTLE.exists():
        return True
    try:
        data = json.loads(ALERT_THROTTLE.read_text())
    except Exception:
        return True
    last = data.get(key, 0)
    return (time.time() - last) > ALERT_THROTTLE_SECONDS


def mark_alert(key: str) -> None:
    data: dict = {}
    if ALERT_THROTTLE.exists():
        try:
            data = json.loads(ALERT_THROTTLE.read_text())
        except Exception:
            data = {}
    data[key] = time.time()
    ALERT_THROTTLE.parent.mkdir(parents=True, exist_ok=True)
    ALERT_THROTTLE.write_text(json.dumps(data))


def cycle(tg: TelegramBot | None, tradier: Tradier) -> dict:
    report: dict = {
        "ts": time.time(),
        "in_mkt_hrs": in_market_hours(),
        "daemons": {},
        "freshness": {},
        "probes": {},
        "errors": {},
        "actions": [],
    }

    running = running_daemons()
    relaunches = load_relaunches()

    for script in EXPECTED_DAEMONS:
        pids = running.get(script, [])
        alive = bool(pids)
        report["daemons"][script] = {"alive": alive, "pids": pids}

        if not alive:
            history = relaunches.get(script, [])
            recent = [t for t in history if t > time.time() - 3600]
            if len(recent) >= MAX_RELAUNCHES_PER_HOUR:
                msg = (f"{script} dead and exceeded relaunch budget "
                        f"({len(recent)}/h). Need human eyes.")
                report["actions"].append({"type": "escalate", "reason": msg})
                escalate(msg)
                if tg and should_alert(f"max_relaunch_{script}"):
                    tg.send_text(f"🚑 Health: {msg}", markdown=False)
                    mark_alert(f"max_relaunch_{script}")
            else:
                ok = relaunch_daemon(script)
                history.append(time.time())
                relaunches[script] = history
                report["actions"].append({"type": "relaunch", "script": script,
                                            "ok": ok, "count": len(history)})
                if tg and should_alert(f"relaunch_{script}"):
                    tg.send_text(f"🔧 Health: relaunched {script} "
                                  f"(count {len(history)}/h)", markdown=False)
                    mark_alert(f"relaunch_{script}")

    save_relaunches(relaunches)

    # Freshness only enforced during market hours
    if report["in_mkt_hrs"]:
        state_age = file_age_seconds(LOGS / "state.json")
        if state_age is not None:
            report["freshness"]["state.json"] = round(state_age, 1)
            if state_age > STATE_STALE_SECONDS:
                msg = (f"state.json stale {state_age:.0f}s (limit "
                        f"{STATE_STALE_SECONDS}s). Monitor stuck?")
                report["actions"].append({"type": "escalate", "reason": msg})
                escalate(msg)
                if tg and should_alert("stale_state"):
                    tg.send_text(f"🚑 Health: {msg}", markdown=False)
                    mark_alert("stale_state")

        sup_age = jsonl_append_age(LOGS / "supervisor.jsonl")
        if sup_age is not None:
            report["freshness"]["supervisor.jsonl"] = round(sup_age, 1)
            if sup_age > SUP_STALE_SECONDS:
                msg = (f"supervisor.jsonl last cycle {sup_age:.0f}s ago "
                        f"(limit {SUP_STALE_SECONDS}s). Supervisor stuck?")
                report["actions"].append({"type": "warn", "reason": msg})
                if tg and should_alert("stale_supervisor"):
                    tg.send_text(f"⚠️ Health: {msg}", markdown=False)
                    mark_alert("stale_supervisor")

    # API probes
    ok_tradier, msg_tradier = probe_tradier(tradier)
    report["probes"]["tradier"] = {"ok": ok_tradier, "msg": msg_tradier}
    ok_finnhub, msg_finnhub = probe_finnhub()
    report["probes"]["finnhub"] = {"ok": ok_finnhub, "msg": msg_finnhub}
    ok_tg, msg_tg = probe_telegram(tg)
    report["probes"]["telegram"] = {"ok": ok_tg, "msg": msg_tg}

    for name, ok, msg in [
        ("tradier", ok_tradier, msg_tradier),
        ("finnhub", ok_finnhub, msg_finnhub),
        ("telegram", ok_tg, msg_tg),
    ]:
        if not ok:
            key = f"api_down_{name}"
            if tg and should_alert(key):
                tg.send_text(f"🚑 Health: {name} API down — {msg}", markdown=False)
                mark_alert(key)

    # Error scan
    for script in EXPECTED_DAEMONS:
        count = count_recent_errors(script, ERROR_SPIKE_WINDOW_SECONDS)
        if count > 0:
            report["errors"][script] = count
        if count >= ERROR_SPIKE_THRESHOLD:
            reason = (f"{script} threw {count} tracebacks in last "
                       f"{ERROR_SPIKE_WINDOW_SECONDS//60}min")
            report["actions"].append({"type": "escalate", "reason": reason})
            escalate(reason)
            if tg and should_alert(f"errors_{script}"):
                tg.send_text(f"🚑 Health: {reason}", markdown=False)
                mark_alert(f"errors_{script}")

    HEALTH_LOG.parent.mkdir(parents=True, exist_ok=True)
    with HEALTH_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(report) + "\n")

    return report


def main() -> int:
    try:
        cfg = TradierConfig.from_env()
        tradier = Tradier(cfg)
    except RuntimeError as e:
        print(f"[BOOT FATAL] Tradier: {e}")
        return 1

    try:
        tg = TelegramBot()
        tg.send_text("🩺 Health checker online — auto-correct enabled.",
                      markdown=False)
    except RuntimeError:
        tg = None

    print(f"[BOOT] health checker. Cycle {CYCLE_MINUTES}min. "
           f"Expected daemons: {len(EXPECTED_DAEMONS)}")

    while True:
        try:
            r = cycle(tg, tradier)
            alive_count = sum(1 for d in r["daemons"].values() if d["alive"])
            actions = len(r["actions"])
            print(f"[HEALTH] daemons {alive_count}/{len(EXPECTED_DAEMONS)} "
                   f"actions={actions} probes=t/f/tg={r['probes']['tradier']['ok']}/"
                   f"{r['probes']['finnhub']['ok']}/{r['probes']['telegram']['ok']}")
        except Exception as e:
            print(f"[HEALTH CYCLE ERR] {e}", file=sys.stderr)
        time.sleep(CYCLE_MINUTES * 60)


if __name__ == "__main__":
    sys.exit(main())
