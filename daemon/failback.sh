#!/usr/bin/env bash
# Failback (Spark side) — hand primary back to Windows.
# Stops the Spark daemon stack and flips the lease to "windows" so the
# failover_watcher stays dormant. Invoked by failback.ps1 on Windows.
set -u
ROOT="$HOME/willard-trading"

bash "$ROOT/daemon/stop_all.sh"

"$ROOT/.venv/bin/python" - <<'PYEOF'
import json, time
from pathlib import Path
p = Path.home() / "willard-trading" / "logs" / ".primary_lease.json"
p.parent.mkdir(parents=True, exist_ok=True)
p.write_text(json.dumps({"primary": "windows", "ts": time.time(),
                          "set_by": "failback"}))
print("lease -> windows")
PYEOF

echo "Spark stood down — Windows may reclaim primary."
