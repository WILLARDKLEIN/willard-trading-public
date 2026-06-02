"""Shared source helpers — RSS parsing via stdlib (no feedparser dep)."""
from __future__ import annotations

from xml.etree import ElementTree as ET

# Atom namespace (Google News mixes a little Atom into RSS).
_ATOM = "{http://www.w3.org/2005/Atom}"


def parse_rss_items(xml_text: str) -> list[dict]:
    """Parse RSS 2.0 <item> elements into dicts.

    Returns [{title, link, description, pubDate, source}]. Tolerant: bad XML
    yields []. stdlib ElementTree is sufficient for Yahoo/Google RSS, which
    are well-formed; we never execute anything, just read text nodes.
    """
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    out: list[dict] = []
    for item in root.iter("item"):
        title = _text(item.find("title"))
        link = _text(item.find("link")) or _text(item.find(f"{_ATOM}link"))
        desc = _text(item.find("description"))
        pub = _text(item.find("pubDate"))
        # Google News nests publisher in <source>; Yahoo leaves it empty.
        src = _text(item.find("source"))
        out.append({"title": title, "link": link, "description": desc,
                    "pubDate": pub, "source": src})
    return out


def _text(el) -> str:
    if el is None:
        return ""
    # element text, or href attr for atom <link>
    if el.text:
        return el.text.strip()
    return (el.get("href") or "").strip()
