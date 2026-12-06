"""Pluggable inputs: RSS, Reddit's public JSON, and the YouTube Data API.

Instagram and Facebook are not sources. Their terms do not allow this kind
of collection, and GrokWire does not scrape them.
"""

from __future__ import annotations

from grokwire.config import AppConfig
from grokwire.http import USER_AGENT, Transport, urllib_transport
from grokwire.models import SourceItem
from grokwire.sources.reddit import fetch_subreddit
from grokwire.sources.rss import fetch_feed
from grokwire.sources.youtube import fetch_channels

AVAILABLE = ("rss", "reddit", "youtube")


def collect_sources(
    config: AppConfig,
    transport: Transport | None = None,
    *,
    youtube_key: str = "",
) -> tuple[list[SourceItem], list[str]]:
    transport = transport or urllib_transport
    domains = frozenset(config.extra_confirmed_domains)
    items: list[SourceItem] = []
    notes: list[str] = []
    for feed in config.feeds:
        try:
            items.extend(fetch_feed(feed, transport, extra_domains=domains))
        except Exception as exc:
            notes.append(f"{feed.name}: {exc}")
    for subreddit in config.subreddits:
        try:
            items.extend(fetch_subreddit(subreddit, transport))
        except Exception as exc:
            notes.append(f"r/{subreddit}: {exc}")
    if config.channels and not youtube_key:
        notes.append("YouTube skipped: YOUTUBE_API_KEY is not set")
    elif config.channels:
        try:
            found, channel_notes = fetch_channels(config.channels, youtube_key, transport)
            items.extend(found)
            notes.extend(channel_notes)
        except Exception as exc:
            notes.append(f"YouTube: {exc}")
    return items, notes


__all__ = ["AVAILABLE", "USER_AGENT", "collect_sources"]
