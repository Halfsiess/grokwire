"""Add a compact `$TSLA 412.35 (+1.2%)` tag to stock-related post drafts only.

A draft is stock-related when the watch scorer filed it under "tsla", when it
is the TSLA price-move alert, or when its headline or summary is clearly about
Tesla's shares, stock, market cap, or earnings. Other Tesla posts (FSD,
robotaxi, and so on) and other companies' share news do not get the tag.

The price comes from the Nasdaq StockSnapshot of the same run or brief. If the
snapshot is missing or not ok, no tag is added.
"""

from __future__ import annotations

import re

from grokwire.models import StockSnapshot, Story
from grokwire.textutil import check_post, weighted_length
from grokwire.urls import normalize_url

LIMIT = 280

_TESLA = r"(?:tesla(?:['\u2019]s)?|tsla|\$tsla)"
_MOVE = (
    r"(?:rises?|rose|rising|falls?|fell|falling|jumps?|jumped|drops?|dropped|surges?|surged|"
    r"slides?|slid|sinks?|sank|soars?|soared|climbs?|climbed|gains?|gained|loses|lost|plunges?|plunged|"
    r"rall(?:y|ies|ied)|tumbles?|tumbled|slumps?|slumped|dips?|dipped|rebounds?|rebounded|"
    r"higher|lower|up|down|record high|all-time high|volatile)"
)
# Strong stock words: enough on their own next to Tesla/TSLA.
_STRONG = (
    r"(?:stock(?:s|\s+price|\s+market)?|share\s+price|market\s+cap(?:itali[sz]ation)?|"
    r"earnings|price\s+target|nasdaq|wall\s+street|analysts?|short\s+sellers?)"
)
_PATTERNS = (
    re.compile(r"\$tsla\b", re.IGNORECASE),
    re.compile(rf"\b{_TESLA}\s+{_STRONG}\b", re.IGNORECASE),
    re.compile(rf"\b{_STRONG}\s+(?:\w+\s+){{0,3}}?{_TESLA}\b", re.IGNORECASE),
    re.compile(rf"\bshares\s+of\s+{_TESLA}\b", re.IGNORECASE),
    re.compile(rf"\b{_TESLA}\s+(?:\w+\s+){0,2}?(?:q[1-4]\s+)?(?:earnings|(?:quarterly|annual)\s+(?:results|earnings|report))\b", re.IGNORECASE),
    re.compile(rf"\b{_TESLA}\s+shares?\s+(?:\w+\s+){{0,2}}?{_MOVE}\b", re.IGNORECASE),
    re.compile(rf"\b{_TESLA}\b[^.\n]{{0,40}}\bshares?\b[^.\n]{{0,20}}\b\d+(?:\.\d+)?\s?%", re.IGNORECASE),
    re.compile(rf"\b(?:q[1-4]|quarterly|annual)\s+(?:results|earnings|report)\b[^.\n]{{0,40}}\b{_TESLA}\b", re.IGNORECASE),
)
# Clearly another company's equity. "Tesla now markets SpaceX's Starlink" is not stock news,
# but "SpaceX shares" is about SpaceX equity, not TSLA.
_OTHER_EQUITY = re.compile(
    r"\b(?:spacex|xai|x\.ai)(?:['\u2019]s)?\s+(?:shares?|stock|ipo|valuation)\b", re.IGNORECASE
)


def is_stock_story(story: Story) -> bool:
    """True for category "tsla", the TSLA price-move alert, or stock wording about Tesla/TSLA."""
    if (story.category or "").strip().lower() == "tsla":
        return True
    if (story.identity or "").startswith("market:TSLA"):
        return True
    text = f"{story.headline or ''}\n{story.summary or ''}"
    # "SpaceX shares could reach..." is about SpaceX equity, even if the summary says Tesla.
    if _OTHER_EQUITY.search(story.headline or ""):
        return False
    return any(pattern.search(text) for pattern in _PATTERNS)


def stock_tag(snapshot: StockSnapshot | None) -> str | None:
    if snapshot is None or not snapshot.ok or snapshot.price is None:
        return None
    tag = f"$TSLA {snapshot.price:,.2f}"
    if snapshot.change_percent is not None:
        tag += f" ({snapshot.change_percent:+.1f}%)"
    return tag


_CREDIT_RE = re.compile(r"(^|\s)via\s", re.IGNORECASE)


def _split_body(text: str, source_url: str) -> tuple[str, str] | None:
    """Split a draft into the lead text and the protected tail (credit + source link)."""
    wanted = normalize_url(source_url)
    spans = []
    for match in re.finditer(r"https?://[^\s)>\]]+", text):
        if normalize_url(match.group(0)) == wanted:
            spans.append(match.start())
    credit = None
    for match in _CREDIT_RE.finditer(text):
        credit = match.start(0) + len(match.group(1))
    cut_candidates = [value for value in spans + ([credit] if credit is not None else [])]
    if not cut_candidates:
        return None
    cut = min(cut_candidates)
    return text[:cut].rstrip(), text[cut:]


def _trim_to(body: str, budget: int) -> str | None:
    """Shorten body so its weighted length is at most budget. None if impossible."""
    if weighted_length(body) <= budget:
        return body
    words = body.split()
    while words:
        words.pop()
        candidate = " ".join(words).rstrip(" .,;:\u2026-\u2013\u2014") + "\u2026"
        if words and weighted_length(candidate) <= budget:
            return candidate
    return None


def add_stock_tag(text: str, tag: str, source_url: str) -> str:
    """Append the tag if it fits; otherwise shorten the lead. Omit the tag if impossible."""
    if not tag or tag in text:
        return text
    base = (text or "").rstrip()
    appended = f"{base} {tag}"
    if weighted_length(appended) <= LIMIT and check_post(appended, source_url) is None:
        return appended
    parts = _split_body(base, source_url)
    if parts is None:
        return text
    body, tail = parts
    separator = "" if tail[:1].isspace() else " "
    fixed = f"{separator}{tail} {tag}"
    budget = LIMIT - weighted_length(fixed)
    trimmed = _trim_to(body, budget)
    if trimmed is None:
        return text
    candidate = f"{trimmed}{separator}{tail} {tag}"
    if weighted_length(candidate) <= LIMIT and check_post(candidate, source_url) is None:
        return candidate
    return text
