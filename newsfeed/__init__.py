"""newsfeed — tckr-style async, cached, free stock-news aggregator.

A pooled data layer over multiple FREE news sources (Yahoo Finance RSS,
Google News RSS, StockTwits, SEC EDGAR, Finnhub). All fetches are async,
TTL-cached per (source, ticker), and degrade gracefully when a source
fails. Reuses the existing daemon/news.py classifier + misattribution
guard so the security posture is identical to the live scanners.

This package is ADDITIVE — it does not import or modify any live daemon.
Pattern borrowed from `tckr`: one data layer, N output adapters.
"""
from __future__ import annotations

__all__ = ["aggregator", "models", "cache", "config", "feed_adapter"]
