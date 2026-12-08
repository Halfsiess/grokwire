"""YouTube channels: the Data API v3 when YOUTUBE_API_KEY is set, otherwise
each channel's public RSS feed (https://www.youtube.com/feeds/videos.xml?channel_id=...).

The RSS feed needs no key. It lists the channel's latest 15 uploads, Shorts
included. Only recent uploads are kept (48 hours by default).
"""

from __future__ import annotations

import json
import re
import urllib.parse
from datetime import datetime, timedelta, timezone
from html import unescape
from xml.etree import ElementTree

from grokwire.config import Channel
from grokwire.errors import SourceError
from grokwire.http import USER_AGENT, Transport
from grokwire.models import SourceItem, Story
from grokwire.regions import infer_region

_MAX_VIDEOS = 5
# Quality tag for uploads from unofficial (creator) channels. Drafting treats
# it like a confirmed story, so it goes through the normal draft flow, while
# real rumors are still skipped. It is not a fact-check of the video.
CREATOR_VIDEO = "creator_video"
_KEY_RE = re.compile(r"(key=)[^&\s]+")
_RAW_PREFIX_RE = re.compile(r"^\s*raw(?:\s+\d+(?:\.\d+)?x)?\s*:\s*", re.IGNORECASE)
_SPACE_RE = re.compile(r"\s+")

FEED_URL = "https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
DEFAULT_MAX_AGE_HOURS = 48.0
# Uploads kept per channel after the age filter, newest first.
DEFAULT_PER_CHANNEL = 2
# Uploads kept across all channels, newest first. The digest only passes 30
# source items to Grok, so this keeps creator videos from crowding out news.
DEFAULT_MAX_TOTAL = 10


def _redact(text: str) -> str:
    return _KEY_RE.sub(r"\1***", text)


def credit_name(channel: Channel) -> str:
    """Credit shown in posts: "via <Creator> on YouTube". Official company
    channels keep their plain name ("via Tesla")."""
    name = (channel.name or "").strip() or "YouTube"
    if channel.official or name.lower().endswith(" on youtube"):
        return name
    return f"{name} on YouTube"


def _item(
    channel: Channel,
    title: str,
    video_id: str,
    description: str,
    published: str,
) -> SourceItem:
    return SourceItem(
        title=title,
        url=f"https://www.youtube.com/watch?v={video_id}",
        source=credit_name(channel),
        origin="youtube",
        region=infer_region(f"{title} {description}", default=channel.region),
        language=channel.language or "en",
        summary=description,
        published=published,
        quality="confirmed" if channel.official else CREATOR_VIDEO,
        original_title=title if (channel.language or "en") != "en" else "",
    )


def parse_search(payload: dict, channel: Channel) -> list[SourceItem]:
    items: list[SourceItem] = []
    for entry in payload.get("items") or []:
        identity = entry.get("id")
        video_id = ""
        if isinstance(identity, dict):
            video_id = str(identity.get("videoId") or "")
        elif isinstance(identity, str):
            video_id = identity
        snippet = entry.get("snippet") or {}
        title = unescape(str(snippet.get("title") or "")).strip()
        if not video_id or not title:
            continue
        description = unescape(str(snippet.get("description") or "")).strip()[:400]
        published = str(snippet.get("publishedAt") or "")[:10]
        items.append(_item(channel, title, video_id, description, published))
        if len(items) >= _MAX_VIDEOS:
            break
    return items


def _get_json(transport: Transport, url: str, timeout: float = 12) -> dict:
    status, body = transport("GET", url, {"User-Agent": USER_AGENT, "Accept": "application/json"}, None, timeout)
    if status >= 400:
        raise SourceError(f"HTTP {status}")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SourceError(f"response was not JSON ({exc})") from exc
    if not isinstance(payload, dict):
        raise SourceError("response was not JSON")
    if payload.get("error"):
        message = payload["error"].get("message") if isinstance(payload["error"], dict) else payload["error"]
        raise SourceError(_redact(str(message)))
    return payload


def resolve_channel_id(channel: Channel, api_key: str, transport: Transport) -> str:
    if channel.channel_id:
        return channel.channel_id
    url = "https://www.googleapis.com/youtube/v3/channels?" + urllib.parse.urlencode(
        {"part": "id", "forHandle": channel.handle, "key": api_key}
    )
    payload = _get_json(transport, url)
    items = payload.get("items") or []
    if not items or not items[0].get("id"):
        raise SourceError(f"handle @{channel.handle} was not found")
    return str(items[0]["id"])


def fetch_channels(
    channels: list[Channel],
    api_key: str,
    transport: Transport,
) -> tuple[list[SourceItem], list[str]]:
    found: list[SourceItem] = []
    notes: list[str] = []
    for channel in channels:
        try:
            channel_id = resolve_channel_id(channel, api_key, transport)
            url = "https://www.googleapis.com/youtube/v3/search?" + urllib.parse.urlencode(
                {
                    "part": "snippet",
                    "channelId": channel_id,
                    "order": "date",
                    "type": "video",
                    "maxResults": str(_MAX_VIDEOS),
                    "key": api_key,
                }
            )
            found.extend(parse_search(_get_json(transport, url), channel))
        except Exception as exc:
            notes.append(f"YouTube {channel.name}: {_redact(str(exc))}")
    return found, notes


# --- Public RSS feeds (no key) -------------------------------------------------


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child_text(element: ElementTree.Element, name: str) -> str:
    for child in list(element):
        if _local(child.tag) == name:
            value = "".join(child.itertext()).strip()
            if value:
                return value
    return ""


def _descendant_text(element: ElementTree.Element, name: str) -> str:
    for child in element.iter():
        if child is not element and _local(child.tag) == name:
            value = "".join(child.itertext()).strip()
            if value:
                return value
    return ""


def parse_timestamp(value: str) -> datetime | None:
    value = (value or "").strip()
    if not value:
        return None
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _title_key(title: str) -> str:
    stripped = _RAW_PREFIX_RE.sub("", title or "")
    return _SPACE_RE.sub(" ", stripped).strip().casefold()


def parse_channel_feed(
    body: bytes,
    channel: Channel,
    *,
    now: datetime | None = None,
    max_age_hours: float = DEFAULT_MAX_AGE_HOURS,
    per_channel: int = DEFAULT_PER_CHANNEL,
) -> list[tuple[datetime, SourceItem]]:
    """Parse a channel's Atom feed, keep uploads from the last `max_age_hours`,
    drop "Raw 1x:" duplicates of an edited upload, newest first.

    Returns (published, item) pairs so callers can rank across channels."""
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError as exc:
        raise SourceError(f"could not parse YouTube feed XML ({exc})") from exc
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=max_age_hours) if max_age_hours and max_age_hours > 0 else None

    rows: list[tuple[datetime, str, str, str, bool]] = []
    for entry in root.iter():
        if _local(entry.tag) != "entry":
            continue
        video_id = _child_text(entry, "videoId")
        title = unescape(_child_text(entry, "title")).strip()
        published = parse_timestamp(_child_text(entry, "published"))
        if not video_id or not title or published is None:
            continue
        if cutoff is not None and published < cutoff:
            continue
        description = unescape(_descendant_text(entry, "description")).strip()[:400]
        is_raw = bool(_RAW_PREFIX_RE.match(title))
        rows.append((published, video_id, title, description, is_raw))

    edited_keys = {_title_key(title) for _p, _v, title, _d, is_raw in rows if not is_raw}
    rows = [row for row in rows if not (row[4] and _title_key(row[2]) in edited_keys)]
    rows.sort(key=lambda row: row[0], reverse=True)

    dated: list[tuple[datetime, SourceItem]] = []
    seen: set[str] = set()
    for published, video_id, title, description, _is_raw in rows:
        if video_id in seen:
            continue
        seen.add(video_id)
        dated.append((published, _item(channel, title, video_id, description, published.date().isoformat())))
        if per_channel and len(dated) >= per_channel:
            break
    return dated


def fetch_channel_feeds(
    channels: list[Channel],
    transport: Transport,
    *,
    now: datetime | None = None,
    max_age_hours: float = DEFAULT_MAX_AGE_HOURS,
    per_channel: int = DEFAULT_PER_CHANNEL,
    max_total: int = DEFAULT_MAX_TOTAL,
    timeout: float = 12,
) -> tuple[list[SourceItem], list[str]]:
    """Read each channel's public RSS feed. One bad channel never sinks the rest.

    Results are newest first and capped at `max_total` across all channels."""
    dated: list[tuple[datetime, SourceItem]] = []
    notes: list[str] = []
    headers = {"User-Agent": USER_AGENT, "Accept": "application/atom+xml, application/xml, text/xml"}
    for channel in channels:
        if not channel.channel_id:
            notes.append(f"YouTube {channel.name}: no channel_id, and YOUTUBE_API_KEY is not set")
            continue
        url = FEED_URL.format(channel_id=urllib.parse.quote(channel.channel_id))
        try:
            status, body = transport("GET", url, headers, None, timeout)
            if status >= 400:
                raise SourceError(f"HTTP {status}")
            dated.extend(
                parse_channel_feed(
                    body,
                    channel,
                    now=now,
                    max_age_hours=max_age_hours,
                    per_channel=per_channel,
                )
            )
        except Exception as exc:
            notes.append(f"YouTube {channel.name}: {exc}")
    dated.sort(key=lambda pair: pair[0], reverse=True)
    found = [item for _published, item in dated]
    if max_total and max_total > 0 and len(found) > max_total:
        notes.append(f"YouTube: kept the {max_total} newest of {len(found)} recent uploads")
        found = found[:max_total]
    return found, notes


def creator_story(item: SourceItem) -> Story:
    """A draft candidate for a creator upload. No section guess is needed:
    these go to the post queue, not into a brief section."""
    return Story(
        headline=item.title,
        summary=item.summary or item.title,
        url=item.url,
        source=item.source,
        region=item.region,
        confidence=item.quality,
        published=item.published,
        original_language=item.language or "en",
        identity=item.identity,
    )


def collect_creator_stories(
    config,
    transport: Transport,
    *,
    youtube_key: str = "",
) -> tuple[list[Story], list[str]]:
    """Recent uploads from unofficial (creator) channels, as draft candidates.

    Uses the Data API when a key is set, otherwise the public RSS feeds. The
    RSS path keeps the last `youtube_max_age_hours`; the API path is filtered
    the same way when the publish date is known.
    """
    creators = [channel for channel in config.channels if not channel.official]
    if not creators:
        return [], []
    if youtube_key:
        items, notes = fetch_channels(creators, youtube_key, transport)
        items = _recent_by_date(items, config.youtube_max_age_hours)
    else:
        items, notes = fetch_channel_feeds(
            creators,
            transport,
            max_age_hours=config.youtube_max_age_hours,
            per_channel=config.youtube_per_channel,
            max_total=config.youtube_max_total,
        )
    return [creator_story(item) for item in items if item.quality == CREATOR_VIDEO], notes


def _recent_by_date(items: list[SourceItem], max_age_hours: float) -> list[SourceItem]:
    """Drop API results whose published date is older than the window.

    The API only gives a date here, so the comparison is by day."""
    if not max_age_hours or max_age_hours <= 0:
        return items
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=max_age_hours)).date()
    kept = []
    for item in items:
        try:
            day = datetime.strptime(item.published[:10], "%Y-%m-%d").date()
        except ValueError:
            kept.append(item)
            continue
        if day >= cutoff:
            kept.append(item)
    return kept
