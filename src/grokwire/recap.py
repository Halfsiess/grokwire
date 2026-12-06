"""A weekly thread assembled from archived briefs.

Dry-run is the default. The thread is built from stories that were already
sourced, so it cannot introduce a link the daily brief did not have. Grok
may tighten the wording only when every rewritten post still passes the checks.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from grokwire.errors import GrokError
from grokwire.models import SECTIONS, Digest, Story
from grokwire.prompts import RECAP_SYSTEM
from grokwire.regions import region_label
from grokwire.store import StateStore
from grokwire.textutil import check_post, weighted_length
from grokwire.urls import extract_urls, normalize_url
from grokwire.xpost.compose import credit_for_name, fit_post


@dataclass
class ThreadPost:
    text: str
    kind: str
    url: str
    identity: str = ""


def collect_stories(digests: list[Digest]) -> list[Story]:
    """Latest confirmed story per section. Rumors stay out of the thread."""
    by_section: dict[str, Story] = {}
    for digest in reversed(digests):
        for section in digest.sections:
            if section.id in by_section:
                continue
            for story in section.stories:
                if story.confidence == "confirmed" and (story.identity or normalize_url(story.url)):
                    by_section[section.id] = story
                    break
    picked: list[Story] = []
    seen: set[str] = set()
    for section_id, _title in SECTIONS:
        story = by_section.get(section_id)
        if story is None:
            continue
        key = story.identity or normalize_url(story.url)
        if key in seen:
            continue
        seen.add(key)
        picked.append(story)
    return picked


def _fit_lead(lead: str, suffix: str) -> str:
    text = lead
    if weighted_length(text + suffix) <= 280:
        return text + suffix
    trimmed = lead
    while trimmed and weighted_length(trimmed + "…" + suffix) > 280:
        trimmed = trimmed[:-1].rstrip()
    trimmed = trimmed.rstrip(" .,;:") + "…"
    while trimmed and weighted_length(trimmed + suffix) > 280:
        trimmed = trimmed[:-2].rstrip(" .,;:") + "…"
    return trimmed + suffix


def build_thread(digests: list[Digest]) -> list[ThreadPost]:
    if not digests:
        return []
    start = digests[0].date
    end = digests[-1].date
    stories = collect_stories(digests)
    intro = (
        f"Week of {start} to {end}. Worldwide notes on Tesla, SpaceX, xAI, "
        "Neuralink, the Boring Company, and X."
    )
    close_bits = digests[-1].watch[:3]
    close = "Watching next: " + "; ".join(close_bits) if close_bits else "Watching next week."
    drafts = [ThreadPost(intro, "intro", "")]
    for story in stories:
        credit = credit_for_name(story.source)
        drafts.append(
            ThreadPost(
                f"{region_label(story.region)}: {story.headline}",
                "story",
                story.url,
                story.identity or normalize_url(story.url),
            )
        )
        # stash credit on the text later, once we know the numbering
        drafts[-1].text = f"{region_label(story.region)}: {story.headline}||{credit}"
    drafts.append(ThreadPost(close, "close", ""))
    total = len(drafts)
    numbered: list[ThreadPost] = []
    for index, post in enumerate(drafts, start=1):
        prefix = f"{index}/{total} "
        if post.kind == "story":
            lead, credit = post.text.rsplit("||", 1)
            suffix = f" {credit} {post.url}"
            text = _fit_lead(prefix + lead, suffix)
            problem = check_post(text, post.url)
            if problem:
                text = fit_post(prefix + lead, credit, post.url)
        else:
            text = prefix + post.text
            if weighted_length(text) > 280:
                trimmed = text
                while trimmed and weighted_length(trimmed) > 279:
                    trimmed = trimmed[:-1]
                text = trimmed.rstrip() + "…"
        numbered.append(ThreadPost(text, post.kind, post.url, post.identity))
    return numbered


def thread_ok(posts: list[ThreadPost]) -> bool:
    known = {normalize_url(post.url) for post in posts if post.url}
    if len(posts) < 2:
        return False
    for post in posts:
        if weighted_length(post.text) > 280:
            return False
        if post.kind == "story":
            if check_post(post.text, post.url):
                return False
        else:
            for url in extract_urls(post.text):
                if normalize_url(url) not in known:
                    return False
    return True


def polish_thread(posts: list[ThreadPost], rewriter) -> list[ThreadPost]:
    if not posts:
        return posts
    try:
        candidate = rewriter(posts)
    except GrokError:
        return posts
    if not isinstance(candidate, list) or len(candidate) != len(posts):
        return posts
    rewritten: list[ThreadPost] = []
    for original, text in zip(posts, candidate):
        if not isinstance(text, str):
            return posts
        rewritten.append(ThreadPost(text.strip(), original.kind, original.url, original.identity))
    if not thread_ok(rewritten):
        return posts
    return rewritten


def grok_rewriter(client):
    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["posts"],
        "properties": {
            "posts": {"type": "array", "items": {"type": "string"}},
        },
    }

    def rewrite(posts: list[ThreadPost]) -> list[str]:
        numbered = "\n---\n".join(post.text for post in posts)
        raw, _citations = client.complete(
            RECAP_SYSTEM,
            "Rewrite these posts. Keep the count, the URLs, and the credits.\n\n" + numbered,
            schema,
            "grokwire_recap",
            tools=None,
        )
        return list(raw.get("posts") or [])

    return rewrite


def load_week(store: StateStore, days: int = 7, today: datetime | None = None) -> list[Digest]:
    today = today or datetime.now(timezone.utc)
    return store.load_digests(today - timedelta(days=days - 1), today)
