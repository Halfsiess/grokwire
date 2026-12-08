"""Turn model JSON into a brief, and drop anything that is not sourced."""

from __future__ import annotations

import re

from grokwire.models import SECTION_TITLES, SECTIONS, Digest, Section, Story
from grokwire.regions import canonicalize_region
from grokwire.quality import KNOWN_QUALITIES
from grokwire.urls import normalize_url, valid_url

_LANG_RE = re.compile(r"^[a-z]{2}(-[a-z0-9]+)?$")
_MAX_STORIES = 3
_MAX_WATCH = 5


def clean_story(raw: object) -> tuple[Story | None, str | None]:
    if not isinstance(raw, dict):
        return None, "dropped a story that was not an object"
    url = str(raw.get("url") or "").strip()
    headline = str(raw.get("headline") or "").strip()
    if not valid_url(url):
        label = headline or url or "untitled"
        return None, f"dropped {label!r} because it had no usable source link"
    source = str(raw.get("source") or "").strip()
    if not source:
        return None, f"dropped {url} because it had no source credit"
    summary = str(raw.get("summary") or "").strip()
    if not headline or not summary:
        return None, f"dropped {url} because the headline or summary was empty"
    region = canonicalize_region(str(raw.get("region") or ""))
    confidence = str(raw.get("confidence") or "rumor").strip().lower()
    if confidence not in KNOWN_QUALITIES:
        confidence = "rumor"
    language = str(raw.get("original_language") or "en").strip().lower() or "en"
    if language != "unknown" and not _LANG_RE.fullmatch(language):
        language = "unknown"
    original = str(raw.get("original_title") or "").strip()
    if language == "en":
        original = ""
    published = str(raw.get("published") or "").strip()[:32]
    story = Story(
        headline=headline[:300],
        summary=summary[:1200],
        url=url,
        source=source[:120],
        region=region,
        confidence=confidence,
        published=published,
        original_language=language,
        original_title=original[:300],
    )
    return story, None


def assemble_sections(raw_sections: object) -> tuple[list[Section], list[str], list[str]]:
    dropped: list[str] = []
    notes: list[str] = []
    by_id: dict[str, list[Story]] = {}
    if raw_sections is None:
        raw_sections = []
    if not isinstance(raw_sections, list):
        return _empty_sections(), ["sections were not a list; all sections were left empty"], notes
    for section in raw_sections:
        if not isinstance(section, dict):
            dropped.append("dropped a section that was not an object")
            continue
        section_id = str(section.get("id") or "")
        if section_id not in SECTION_TITLES:
            dropped.append(f"dropped unknown section {section_id!r}")
            continue
        stories: list[Story] = []
        for item in section.get("stories") or []:
            story, reason = clean_story(item)
            if story is None:
                dropped.append(reason or "dropped a story")
                continue
            stories.append(story)
        by_id[section_id] = stories[:_MAX_STORIES]
        overflow = len(section.get("stories") or []) - len(stories)
        if overflow > 0 and len(stories) == _MAX_STORIES:
            notes.append(f"{section_id} was trimmed to {_MAX_STORIES} stories")
    sections: list[Section] = []
    for section_id, title in SECTIONS:
        if section_id not in by_id:
            notes.append(f"section {section_id} was missing and left empty")
        sections.append(Section(section_id, title, by_id.get(section_id, [])))
    return sections, dropped, notes


def apply_grounding(
    sections: list[Section],
    allowed: set[str],
    *,
    require_match: bool,
) -> tuple[list[Section], list[str], bool]:
    """Keep a story when its URL was cited or was one we fetched.

    When the API returns no citations, stories with a real URL are kept and
    the brief is marked ungrounded so the page can say so. Search-disabled
    runs set require_match and pass only the fetched URLs.
    """
    dropped: list[str] = []
    if require_match and not allowed:
        emptied = [Section(section.id, section.title, []) for section in sections]
        for section in sections:
            for story in section.stories:
                dropped.append(f"dropped {story.url} because live search was off and it was not in the source list")
        return emptied, dropped, False
    if not allowed and not require_match:
        return sections, [], True
    kept_sections: list[Section] = []
    for section in sections:
        kept: list[Story] = []
        for story in section.stories:
            if normalize_url(story.url) in allowed:
                kept.append(story)
            else:
                dropped.append(
                    f"dropped {story.headline!r} because {story.url} was not in the citations or the source list"
                )
        kept_sections.append(Section(section.id, section.title, kept))
    return kept_sections, dropped, False


def watch_items(raw: object) -> tuple[list[str], str | None]:
    items: list[str] = []
    if isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, str) and entry.strip():
                items.append(entry.strip()[:240])
    items = items[:_MAX_WATCH]
    if items:
        return items, None
    return ["No specific follow-ups were returned."], "watch list was empty"


def parse_digest_body(raw: dict) -> tuple[str, list[Section], list[str], list[str], list[str]]:
    headline = str(raw.get("headline") or "").strip() or "Daily brief"
    sections, dropped, notes = assemble_sections(raw.get("sections"))
    watch, watch_note = watch_items(raw.get("watch"))
    if watch_note:
        notes.append(watch_note)
    return headline[:400], sections, watch, dropped, notes


def _empty_sections() -> list[Section]:
    return [Section(section_id, title, []) for section_id, title in SECTIONS]
