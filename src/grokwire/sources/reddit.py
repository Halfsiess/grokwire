"""Reddit's public JSON listing. No OAuth, no scraping of logged-in pages."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from grokwire.errors import SourceError
from grokwire.http import Transport
from grokwire.models import SourceItem
from grokwire.regions import infer_region

_MAX_POSTS = 10
_UA = "grokwire/0.1 (worldwide company digest; public json)"


def parse_listing(payload: dict, subreddit: str) -> list[SourceItem]:
    children = ((payload.get("data") or {}).get("children")) or []
    items: list[SourceItem] = []
    for child in children:
        data = (child or {}).get("data") or {}
        if data.get("stickied"):
            continue
        title = str(data.get("title") or "").strip()
        if not title:
            continue
        permalink = str(data.get("permalink") or "")
        external = str(data.get("url") or "")
        if data.get("is_self") or "reddit.com" in external or not external.startswith("http"):
            url = "https://www.reddit.com" + permalink if permalink.startswith("/") else external
        else:
            url = external
        if not url.startswith("http"):
            continue
        summary = str(data.get("selftext") or "").strip()[:400]
        published = ""
        created = data.get("created_utc")
        if isinstance(created, (int, float)):
            published = datetime.fromtimestamp(created, timezone.utc).strftime("%Y-%m-%d")
        items.append(
            SourceItem(
                title=title,
                url=url,
                source=f"r/{subreddit}",
                origin="reddit",
                region=infer_region(f"{title} {summary}", default="global"),
                language="en",
                summary=summary,
                published=published,
                quality="rumor",
                author=str(data.get("author") or ""),
            )
        )
        if len(items) >= _MAX_POSTS:
            break
    return items


def fetch_subreddit(subreddit: str, transport: Transport, timeout: float = 12) -> list[SourceItem]:
    url = f"https://www.reddit.com/r/{subreddit}/new.json?limit=15&raw_json=1"
    status, body = transport(
        "GET",
        url,
        {"User-Agent": _UA, "Accept": "application/json"},
        None,
        timeout,
    )
    if status >= 400:
        raise SourceError(f"HTTP {status}")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SourceError(f"listing was not JSON ({exc})") from exc
    if not isinstance(payload, dict):
        raise SourceError("listing was not JSON")
    return parse_listing(payload, subreddit)
