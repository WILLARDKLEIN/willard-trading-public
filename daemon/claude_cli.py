"""Resolve the Claude CLI binary to an absolute path.

Daemons launched detached can inherit a PATH that does not include the
directory where `claude` lives (on Windows: ~/.local/bin). A bare
"claude" in subprocess then fails with FileNotFoundError — which is what
wedged the supervisor (cycles produced no parsable response).

Resolve the absolute path once per process instead of trusting PATH.
"""
from __future__ import annotations

import os
import shutil
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def claude_bin() -> str:
    # 1. explicit override
    env = os.environ.get("CLAUDE_BIN")
    if env and Path(env).exists():
        return env
    # 2. on PATH — normal case (Linux/Spark, Windows with full PATH)
    found = shutil.which("claude")
    if found:
        return found
    # 3. known install locations
    for cand in (
        Path.home() / ".local" / "bin" / "claude.exe",
        Path.home() / ".local" / "bin" / "claude",
        Path(os.environ.get("APPDATA", "")) / "npm" / "claude.cmd",
        Path(os.environ.get("APPDATA", "")) / "npm" / "claude",
    ):
        if cand.exists():
            return str(cand)
    # 4. last resort — bare name, let subprocess try PATH
    return "claude"
