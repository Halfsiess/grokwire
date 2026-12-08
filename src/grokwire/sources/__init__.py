"""Pluggable inputs: RSS, Reddit's public JSON, and YouTube.

YouTube uses the Data API v3 when YOUTUBE_API_KEY is set. Without a key it
falls back to each channel's public RSS feed, which needs no key.

Instagram and Facebook are not sources. Their terms do not allow this kind
of collection, and GrokWire does not scrape them.
"""

from __future__ import annotations

from grokwire.config import AppConfig
from grokwire.http import USER_AGENT, Transport, urllib_transport
from grokwire.models import SourceItem
from grokwire.sources.reddit import fetch_subreddit
from grokwire.sources.rss import fetch_feed
from grokwire.sources.youtube import fetch_channel_feeds, fetch_channels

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
    youtube_items: list[SourceItem] = []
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
        try:
            found, channel_notes = fetch_channel_feeds(
                config.channels,
                transport,
                max_age_hours=config.youtube_max_age_hours,
                per_channel=config.youtube_per_channel,
                max_total=config.youtube_max_total,
            )
            youtube_items = found
            notes.extend(channel_notes)
        except Exception as exc:
            notes.append(f"YouTube: {exc}")
    elif config.channels:
        try:
            found, channel_notes = fetch_channels(config.channels, youtube_key, transport)
            youtube_items = found
            notes.extend(channel_notes)
        except Exception as exc:
            notes.append(f"YouTube: {exc}")
    return _interleave(youtube_items, items), notes


def _interleave(first: list[SourceItem], rest: list[SourceItem]) -> list[SourceItem]:
    """Alternate YouTube uploads with the other sources, so the digest's
    30-item, region-balanced cut still includes some creator videos."""
    merged: list[SourceItem] = []
    for index in range(max(len(first), len(rest))):
        if index < len(first):
            merged.append(first[index])
        if index < len(rest):
            merged.append(rest[index])
    return merged


__all__ = ["AVAILABLE", "USER_AGENT", "collect_sources"]
