"""Poll sources, score what is new, and tag confirmed vs rumor locally.

Grok may translate and score. It does not get to mark a rumor as confirmed.
That tag comes from the domain list, and a cluster is confirmed if any member is.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from grokwire.config import AppConfig
from grokwire.dedupe import cluster_items, represent
from grokwire.errors import GrokError
from grokwire.grok import GrokClient
from grokwire.quality import KNOWN_QUALITIES
from grokwire.models import SourceItem, StockSnapshot, Story
from grokwire.regions import region_label
from grokwire.prompts import SCORE_SYSTEM, score_user_message
from grokwire.schema import SCORE_CATEGORIES, SCORE_SCHEMA
from grokwire.urls import normalize_url

_HINTS: tuple[tuple[int, str, tuple[str, ...]], ...] = (
    (92, "robotaxi", ("robotaxi", "cpuc", "dmv permit")),
    (90, "fsd", ("full self-driving", "fsd")),
    (90, "spacex", ("starship", "falcon 9", "falcon heavy")),
    (88, "spacex", ("starlink",)),
    (86, "optimus", ("optimus",)),
    (84, "cybercab", ("cybercab",)),
    (80, "xai", ("xai", "grok")),
    (78, "other", ("giga shanghai", "giga berlin", "gigafactory")),
    (70, "neuralink", ("neuralink",)),
    (68, "boring", ("boring company", "prufrock")),
)


@dataclass
class Alert:
    item: SourceItem
    score: int
    category: str
    reason: str


def heuristic(item: SourceItem) -> tuple[int, str]:
    text = f"{item.title} {item.summary}".lower()
    best = (15, "other")
    for score, category, needles in _HINTS:
        if any(needle in text for needle in needles) and score > best[0]:
            best = (score, category)
    return best


def apply_scores(items: list[SourceItem], payload: dict | None) -> list[Alert]:
    by_id: dict[str, dict] = {}
    if isinstance(payload, dict):
        for entry in payload.get("items") or []:
            if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                by_id[entry["id"]] = entry
    alerts: list[Alert] = []
    for index, item in enumerate(items):
        score, category = heuristic(item)
        reason = "keyword heuristic"
        entry = by_id.get(str(index))
        if entry:
            try:
                score = max(0, min(100, int(entry.get("score"))))
            except (TypeError, ValueError):
                score, _category = heuristic(item)
            proposed = str(entry.get("category") or "")
            if proposed in SCORE_CATEGORIES:
                category = proposed
            if isinstance(entry.get("reason"), str) and entry["reason"].strip():
                reason = entry["reason"].strip()
            if item.language not in {"en", "unknown", ""}:
                title = entry.get("english_title")
                summary = entry.get("english_summary")
                if isinstance(title, str) and title.strip():
                    item.original_title = item.original_title or item.title
                    item.title = title.strip()
                if isinstance(summary, str) and summary.strip():
                    item.summary = summary.strip()
        alerts.append(Alert(item, score, category, reason))
    return alerts


def score_items(items: list[SourceItem], client: GrokClient | None = None, limit: int = 20) -> list[Alert]:
    if client is None or not items:
        return apply_scores(items, None)
    head = items[:limit]
    tail = items[limit:]
    payload = None
    try:
        payload, _citations = client.complete(
            SCORE_SYSTEM,
            score_user_message(head),
            SCORE_SCHEMA,
            "grokwire_scores",
            tools=None,
        )
    except GrokError:
        payload = None
    alerts = apply_scores(head, payload)
    alerts.extend(apply_scores(tail, None))
    return alerts


def stock_alert(stock: StockSnapshot, today: str, threshold: float) -> Alert | None:
    if not stock.ok or stock.change_percent is None:
        return None
    if abs(stock.change_percent) < threshold:
        return None
    direction = "up" if stock.change_percent > 0 else "down"
    item = SourceItem(
        title=f"TSLA is {direction} {stock.change_percent:+.1f}% on the Nasdaq session",
        url=stock.source_url,
        source="Yahoo Finance",
        origin="market",
        region="north_america",
        language="en",
        summary=f"Nasdaq listing move of {stock.change_percent:+.2f}% versus the previous close.",
        quality="confirmed",
        identity=f"market:TSLA:{today}",
    )
    score = 90 if abs(stock.change_percent) >= 5 else 78
    return Alert(item, score, "tsla", "price move versus the previous close")


def story_from_alert(alert: Alert) -> Story:
    item = alert.item
    return Story(
        headline=item.title,
        summary=item.summary or item.title,
        url=item.url,
        source=item.source,
        region=item.region,
        confidence=item.quality if item.quality in KNOWN_QUALITIES else "rumor",
        published=item.published,
        original_language=item.language or "en",
        original_title=item.original_title,
        identity=identity_of(item),
        category=alert.category,
    )


def render_alert(alert: Alert) -> str:
    item = alert.item
    lines = [
        f"[{alert.score}] {alert.category} · {region_label(item.region)} · {item.quality}",
        item.title,
    ]
    if item.original_title and item.original_title != item.title:
        lines.append(f"Original ({item.language}): {item.original_title}")
    if item.summary:
        lines.append(item.summary)
    if item.also:
        lines.append("also: " + ", ".join(item.also))
    lines.append(f"via {item.source}")
    lines.append(item.url)
    lines.append(alert.reason)
    return "\n".join(lines)


def identity_of(item: SourceItem) -> str:
    if item.identity:
        return item.identity
    return normalize_url(item.url)


def pull_once(
    config: AppConfig,
    items: list[SourceItem],
    stock: StockSnapshot,
    seen: set[str],
    *,
    client: GrokClient | None = None,
    today: str | None = None,
    min_score: int | None = None,
) -> tuple[list[Alert], set[str]]:
    """Return alerts at or above the threshold, and the identities now seen."""
    today = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    threshold = config.watch.min_score if min_score is None else min_score
    fresh = [item for item in items if identity_of(item) not in seen]
    leads = [represent(group) for group in cluster_items(fresh)]
    alerts = score_items(leads, client)
    move = stock_alert(stock, today, config.watch.move_percent)
    if move and identity_of(move.item) not in seen:
        alerts.append(move)
    newly_seen = set(seen)
    newly_seen.update(identity_of(item) for item in fresh)
    if move:
        newly_seen.add(identity_of(move.item))
    visible = [alert for alert in alerts if alert.score >= threshold]
    visible.sort(key=lambda alert: (-alert.score, alert.item.title))
    return visible, newly_seen
