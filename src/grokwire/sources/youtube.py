"""YouTube Data API v3. Optional: skipped cleanly when YOUTUBE_API_KEY is unset."""

from __future__ import annotations

import json
import re
import urllib.parse
from html import unescape

from grokwire.config import Channel
from grokwire.errors import SourceError
from grokwire.http import USER_AGENT, Transport
from grokwire.models import SourceItem
from grokwire.regions import infer_region

_MAX_VIDEOS = 5
_KEY_RE = re.compile(r"(key=)[^&\s]+")


def _redact(text: str) -> str:
    return _KEY_RE.sub(r"\1***", text)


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
        name = channel.name or str(snippet.get("channelTitle") or "YouTube")
        items.append(
            SourceItem(
                title=title,
                url=f"https://www.youtube.com/watch?v={video_id}",
                source=name,
                origin="youtube",
                region=infer_region(f"{title} {description}", default=channel.region),
                language=channel.language or "en",
                summary=description,
                published=published,
                quality="confirmed" if channel.official else "rumor",
                original_title=title if (channel.language or "en") != "en" else "",
            )
        )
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
