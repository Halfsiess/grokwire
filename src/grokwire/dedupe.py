"""Cluster the same story across feeds.

URL identity is the strong key (tracking parameters ignored). Titles are a
fallback for outlets that rewrite the same piece under different links.
"""

from __future__ import annotations

from grokwire.models import SourceItem
from grokwire.urls import normalize_url, titles_similar


def same_story(left: SourceItem, right: SourceItem) -> bool:
    left_url = normalize_url(left.url)
    right_url = normalize_url(right.url)
    if left_url and left_url == right_url:
        return True
    return titles_similar(left.title, right.title) or titles_similar(
        left.original_title or left.title,
        right.original_title or right.title,
    )


def cluster_items(items: list[SourceItem]) -> list[list[SourceItem]]:
    groups: list[list[SourceItem]] = []
    for item in items:
        for group in groups:
            if any(same_story(item, other) for other in group):
                group.append(item)
                break
        else:
            groups.append([item])
    return groups


def represent(group: list[SourceItem]) -> SourceItem:
    """Prefer a confirmed outlet as the face of the cluster."""
    ranked = sorted(
        group,
        key=lambda item: (item.quality != "confirmed", -len(item.summary or ""), item.title),
    )
    lead = ranked[0]
    copy = SourceItem(
        title=lead.title,
        url=lead.url,
        source=lead.source,
        origin=lead.origin,
        region=lead.region,
        language=lead.language,
        summary=lead.summary,
        published=lead.published,
        quality="confirmed" if any(item.quality == "confirmed" for item in group) else lead.quality,
        author=lead.author,
        original_title=lead.original_title,
        identity=lead.identity,
    )
    seen = {normalize_url(copy.url)}
    also: list[str] = []
    for item in group:
        key = normalize_url(item.url)
        if not key or key in seen:
            continue
        seen.add(key)
        if item.source not in also:
            also.append(item.source)
    copy.also = also
    return copy
