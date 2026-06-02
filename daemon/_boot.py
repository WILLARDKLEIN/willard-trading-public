"""Shared daemon bootstrap — call configure_io() first thing in main()."""
import io
import sys


def configure_io() -> None:
    """Force UTF-8 + unbuffered stdout/stderr. Windows-safe."""
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace",
                                     line_buffering=True)
        except Exception:
            pass
    if sys.stderr and hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace",
                                     line_buffering=True)
        except Exception:
            pass
