"""Noise filter for high-volume non-events that fool the keyword classifier.

The biggest offender: institutional 13F holdings churn (MarketBeat et al.) —
"$NVDA Shares Acquired by X LLC", "Acquires 1,725 Shares of Apple" — which the
classifier's `acquisition` pattern scores as s9 M&A. These are not catalysts.

Applied in the newsfeed layer only; the live daemon classifier is untouched.
A matched item is forced non-material so it never reaches the feed.
"""
from __future__ import annotations

import re

_NOISE_RE: list[re.Pattern] = [
    # 13F / institutional holdings churn
    re.compile(r"\bshares?\s+(?:of|in)\b.*\bacquired\b", re.I),
    re.compile(r"\bacquires?\s+[\d,]+\s+shares?\b", re.I),
    re.compile(r"\bacquires?\s+shares?\s+(?:of|in)\b", re.I),
    re.compile(r"\bshares?\s+acquired\s+by\b", re.I),
    re.compile(r"\b(?:sells?|sold|reduces?|trims?|boosts?|lowers?|raises?|grows?)\b"
               r".*\b(?:stake|holdings?|position)\s+in\b", re.I),
    re.compile(r"\bhas\s+\$[\d.]+\s+(?:million|billion)\s+(?:stake|holdings?|position)\b", re.I),
    re.compile(r"\b(?:buys?|purchases?|sells?)\s+[\d,]+\s+shares?\b", re.I),
    # Price-move headlines the keyword classifier mis-tags as analyst upgrades:
    # "AMD Gets 70% Upgrade", "Stock jumps 12%", "soars 8%". The % move IS the
    # subject — no broker action. Patterns are narrow (the digits must abut a
    # move word) so real analyst items ("raises PT to $200", "Upgraded by
    # JPMorgan") with no adjacent %-move never match.
    re.compile(r"\bgets?\b.*?\d+(?:\.\d+)?%\s*(?:upgrade|gain)", re.I),
    re.compile(r"\d+(?:\.\d+)?%\s*(?:gain|jump|surge|rally|pop|plunge|drop|"
               r"slide|sell-?off|selloff|tumble|spike)\b", re.I),
    re.compile(r"\b(?:jumps?|gains?|surges?|soars?|rallies|plunges?|drops?|"
               r"sinks?|tanks?|pops?|climbs?|slides?|tumbles?|spikes?|rises?|"
               r"falls?|jumped|soared|surged|plunged|tumbled)\s+\d+(?:\.\d+)?%",
               re.I),
]

# Domains that are predominantly 13F/holdings-churn mills.
_NOISE_DOMAINS = ("marketbeat.com", "etfdailynews.com", "tickerreport.com",
                  "americanbankingnews.com", "thecerbatgem.com", "modernreaders.com")


def is_noise(headline: str, url: str = "") -> bool:
    blob = f"{headline} {url}".lower()
    # Domain match works for direct URLs AND for Google items where the
    # publisher name ("- MarketBeat") rides along in the headline/summary blob.
    if any(d.split(".")[0] in blob for d in _NOISE_DOMAINS):
        return True
    return any(p.search(headline) for p in _NOISE_RE)
