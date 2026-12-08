"""Build a brief: sources, one Grok call, validation, then the market snapshot."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from grokwire.config import AppConfig
from grokwire.errors import GrokError
from grokwire.grok import GrokClient, default_tools
from grokwire.mix import mix_by_region
from grokwire.quality import KNOWN_QUALITIES
from grokwire.models import SECTIONS, Digest, Section, SourceItem, StockSnapshot, Story
from grokwire.prompts import DIGEST_SYSTEM, digest_user_message
from grokwire.schema import DIGEST_SCHEMA
from grokwire.urls import normalize_url
from grokwire.validate import apply_grounding, parse_digest_body

_SECTION_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("cybercab", ("cybercab",)),
    ("optimus", ("optimus",)),
    ("robotaxi", ("robotaxi", "cpuc", "permit")),
    ("fsd", ("full self-driving", "fsd", "autopilot")),
    ("neuralink", ("neuralink",)),
    ("boring", ("boring company", "prufrock")),
    ("xai", ("xai", "grok")),
    ("spacex", ("starship", "starlink", "falcon", "spacex")),
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _display_date(moment: datetime) -> str:
    return f"{moment.strftime('%A, %B')} {moment.day}, {moment.year}"


def guess_section(text: str) -> str:
    haystack = text.lower()
    for section_id, needles in _SECTION_HINTS:
        if any(needle in haystack for needle in needles):
            return section_id
    return ""


def story_from_source(item: SourceItem) -> Story | None:
    section_id = guess_section(f"{item.title} {item.summary}")
    if not section_id:
        return None
    headline = item.title
    language = item.language or "en"
    original = item.original_title
    if language != "en" and not original:
        original = item.title
    return Story(
        headline=headline,
        summary=item.summary or item.title,
        url=item.url,
        source=item.source,
        region=item.region,
        confidence=item.quality if item.quality in KNOWN_QUALITIES else "rumor",
        published=item.published,
        original_language=language,
        original_title=original if language != "en" else "",
        identity=item.identity,
    )


def degraded_digest(
    items: list[SourceItem],
    stock: StockSnapshot,
    note: str,
    *,
    moment: datetime | None = None,
) -> Digest:
    """When Grok is down, show only the items we actually fetched."""
    moment = moment or _now()
    buckets: dict[str, list[Story]] = {section_id: [] for section_id, _title in SECTIONS}
    unfiled = 0
    for item in items:
        story = story_from_source(item)
        if story is None:
            unfiled += 1
            continue
        section_id = guess_section(f"{item.title} {item.summary}")
        if len(buckets[section_id]) < 3:
            buckets[section_id].append(story)
    sections = [Section(section_id, title, buckets[section_id]) for section_id, title in SECTIONS]
    notes = [note, "These items were not rewritten by Grok."]
    if unfiled:
        notes.append(f"{unfiled} sourced items did not match a section and were left out.")
    return Digest(
        date=moment.strftime("%Y-%m-%d"),
        display_date=_display_date(moment),
        headline="Source items only — Grok was unavailable",
        sections=sections,
        watch=["Grok was unavailable, so there is no model-written watch list."],
        stock=stock,
        model="unavailable",
        generated_at=moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
        notes=notes,
        live=False,
    )


def build_digest(
    config: AppConfig,
    client: GrokClient,
    *,
    source_items: list[SourceItem],
    source_notes: list[str],
    stock: StockSnapshot,
    search: bool = True,
    x_search: bool = True,
    moment: datetime | None = None,
) -> Digest:
    moment = moment or _now()
    mixed = mix_by_region(source_items, limit=30)
    tools = default_tools(search=search, x_search=x_search and search)
    try:
        raw, citations = client.complete(
            DIGEST_SYSTEM,
            digest_user_message(moment.strftime("%Y-%m-%d"), mixed),
            DIGEST_SCHEMA,
            "grokwire_digest",
            tools,
        )
    except GrokError as exc:
        digest = degraded_digest(mixed, stock, f"Grok was unavailable ({exc}).")
        digest.notes.extend(source_notes)
        return digest
    headline, sections, watch, dropped, notes = parse_digest_body(raw)
    allowed = {normalize_url(url) for url in citations if normalize_url(url)}
    allowed |= {normalize_url(item.url) for item in mixed if normalize_url(item.url)}
    require_match = (not search) or bool(citations)
    sections, grounded_drops, ungrounded = apply_grounding(
        sections,
        allowed,
        require_match=require_match,
    )
    dropped.extend(grounded_drops)
    if not search:
        notes.append("Live search was off, so only items from the configured sources are included.")
    elif ungrounded:
        notes.append(
            "The response did not include citation metadata. Links were taken from the structured output and were not cross-checked."
        )
    notes.extend(source_notes)
    return Digest(
        date=moment.strftime("%Y-%m-%d"),
        display_date=_display_date(moment),
        headline=headline,
        sections=sections,
        watch=watch,
        stock=stock,
        model=client.model,
        generated_at=moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
        notes=notes,
        dropped=dropped,
        live=search,
    )


def digest_from_fixture(path: str, *, moment: datetime | None = None) -> Digest:
    with open(path, encoding="utf-8") as handle:
        bundle = json.load(handle)
    if not isinstance(bundle, dict) or not isinstance(bundle.get("digest"), dict):
        raise ValueError("fixture must be an object with a digest object")
    citations = bundle.get("citations")
    if not isinstance(citations, list):
        citations = []
    text = json.dumps(bundle["digest"])
    payload = {
        "output_text": text,
        "citations": citations,
        "output": [
            {
                "type": "message",
                "content": [
                    {
                        "type": "output_text",
                        "text": text,
                        "annotations": [{"type": "url_citation", "url": url} for url in citations],
                    }
                ],
            }
        ],
    }
    from grokwire.grok import extract_output, json_from_model_text
    from grokwire.stock import stock_from_fixture

    raw_text, found = extract_output(payload)
    raw = json_from_model_text(raw_text)
    headline, sections, watch, dropped, notes = parse_digest_body(raw)
    allowed = {normalize_url(url) for url in found if normalize_url(url)}
    sections, grounded_drops, ungrounded = apply_grounding(sections, allowed, require_match=bool(found))
    dropped.extend(grounded_drops)
    raw_date = str(bundle["digest"].get("date") or "")
    if moment is None and re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_date):
        moment = datetime.strptime(raw_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    moment = moment or _now()
    notes.insert(0, "Illustrative fixture, not a live Grok search.")
    if ungrounded:
        notes.append("Fixture did not include citations.")
    from grokwire.stock import QUOTE_URL

    stock = stock_from_fixture(bundle.get("stock") if isinstance(bundle.get("stock"), dict) else None)
    if not stock.source_url:
        stock.source_url = QUOTE_URL
    return Digest(
        date=str(bundle["digest"].get("date") or moment.strftime("%Y-%m-%d")),
        display_date=_display_date(moment),
        headline=headline,
        sections=sections,
        watch=watch,
        stock=stock,
        model="fixture",
        generated_at=moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
        notes=notes,
        dropped=dropped,
        live=False,
    )
