"""Direct test of headline_matches_ticker against real headlines strategist
cited as NEE->INTC misattribution misfires."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))
from news import headline_matches_ticker  # noqa: E402


HEADLINES = [
    # Strategist-cited NEE/Dominion headlines
    "NextEra + Dominion: Great Future, But Way Too Early To Buy",
    "NextEra and Dominion Are About to Become the World's Largest Electric Utility. Here's What Investors Should Do Next.",
    # Strategist's vague-headline concern (no entity in headline text):
    "Shares Soaring",
    "Intel Shares Soaring on Strategic Deal",
    "Intel Shares Soaring on NextEra-Dominion Acquisition Announcement",
    # Other strategist-cited misattribution pairs
    "Zeta Global Plunges After Short-Seller Report",
    "Anthropic Raises $2B at $200B Valuation",
    "Alphabet's Waymo Expansion: What It Means for the Stock",
    "BAE Systems Wins UK Defence Contract",
    "Gilead Sciences vs Johnson & Johnson: Which Stock Is Better?",
    "Manus AI Founders Promise New Agent Architecture",
]
TICKERS = ["INTC", "NEE", "BA", "META", "GOOG", "CRM", "JNJ", "GILD", "ANTHROPIC"]

print(f"{'HEADLINE':<82s}" + " | " + " | ".join(f"{t:>9s}" for t in TICKERS))
print("-" * (84 + 12 * len(TICKERS)))
for h in HEADLINES:
    row = [f"{h[:80]:<82s}"]
    for t in TICKERS:
        ok = headline_matches_ticker(h, t)
        row.append(f"{'MATCH' if ok else '  -  ':>9s}")
    print(" | ".join(row))
