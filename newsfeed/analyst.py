"""Analyst-firm token gate.

Broader news sources (Google News) surface opinion pieces and author articles
that use words like "Upgrade" / "Buy" in the title without naming an analyst
firm. The existing broker-signal gate accepts the word alone, which produces
false-positive trade triggers (e.g. Seeking Alpha "Technical Analysis,
Upgrade" pieces). This module requires an actual named brokerage when the
event score is low (s<=5), so author opinions and Zacks-rank reshuffles
don't fire trades.

Sell-side firms that materially move price on a rating change. Tokens are
lowercase substring matches against headline+summary. New firms can be added
freely — false negatives (missed real upgrades that don't name the firm in
the headline) are cheaper than false positives in a live-fire path.
"""
from __future__ import annotations

import re

_FIRMS: set[str] = {
    # bulge bracket
    "goldman sachs", "goldman", "morgan stanley", "jpmorgan", "jp morgan",
    "j.p. morgan", "jpm", "bank of america", "bofa", "merrill lynch",
    # money-center & i-banks
    "wells fargo", "citigroup", "citi research", "barclays", "deutsche bank",
    "ubs", "credit suisse", "hsbc",
    # canadian
    "rbc capital", "royal bank of canada", "bmo capital", "scotiabank",
    "td cowen", "td securities", "canaccord", "national bank",
    # specialty / boutique
    "wedbush", "bernstein", "jefferies", "cowen", "piper sandler",
    "raymond james", "stifel", "truist", "mizuho", "oppenheimer",
    "susquehanna", "keybanc", "evercore", "guggenheim", "needham",
    "loop capital", "wolfe research", "telsey", "argus", "rosenblatt",
    "cantor fitzgerald", "leerink", "william blair", "benchmark",
    # international
    "macquarie", "nomura", "redburn", "berenberg", "kepler", "bryan garnier",
    "exane bnp", "bnp paribas",
    # rating agencies / research
    "morningstar", "moody's", "moodys", "s&p global", "fitch ratings",
}

# Categories where every event needs a named firm before it can fire. The
# daemon classifier assigns these constant weights (upgrade=5, downgrade=6,
# analyst_pt_change=3), so a score cutoff is redundant — gate them all.
GATED_CATEGORIES: set[str] = {"upgrade", "downgrade", "analyst_pt_change"}


def has_firm_token(text: str) -> bool:
    t = (text or "").lower()
    # whole-word match to avoid e.g. "ubs" inside "tubs"
    for f in _FIRMS:
        if " " in f or any(c in f for c in ".&'"):
            if f in t:
                return True
        else:
            if re.search(r"\b" + re.escape(f) + r"\b", t):
                return True
    return False


def requires_firm(category: str | None, score: int) -> bool:
    # score arg kept for API stability but unused — gate is purely categorical.
    return category in GATED_CATEGORIES
