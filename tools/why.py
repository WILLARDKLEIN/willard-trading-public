"""CLI decision trace — why autonomous trades did or didn't fire.

Usage:  python tools/why.py [hours]   (default 24)
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "daemon"))
import decision_log

hours = 24.0
if len(sys.argv) > 1:
    try:
        hours = float(sys.argv[1].rstrip("hH"))
    except ValueError:
        pass

print(decision_log.summarize(hours))
