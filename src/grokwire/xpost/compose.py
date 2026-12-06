"""Short posts. A template is always available; Grok's draft is used only if it still cites the source."""

from __future__ import annotations

from grokwire.errors import GrokError
from grokwire.models import Story
from grokwire.prompts import POST_SYSTEM, post_user_message
from grokwire.schema import POST_SCHEMA
from grokwire.textutil import check_post, weighted_length

# Only handles we are willing to put in a draft the owner might approve.
# Unknown outlets get "via Name" with no @, so we never invent a handle.
HANDLES = {
    "teslarati": "@Teslarati",
    "electrek": "@ElectrekCo",
    "reuters": "@Reuters",
    "bloomberg": "@Bloomberg",
    "cnbc": "@CNBC",
    "nasaspaceflight": "@NASASpaceflight",
    "the verge": "@verge",
    "bbc": "@BBCNews",
    "bbc technology": "@BBCNews",
    "the guardian": "@guardian",
    "the guardian technology": "@guardian",
    "al jazeera": "@AJEnglish",
    "dw english": "@dwnews",
    "deutsche welle": "@dwnews",
}


def credit_for_name(source: str) -> str:
    cleaned = " ".join((source or "").split())
    if cleaned.lower().startswith("r/"):
        return f"via {cleaned}"
    handle = HANDLES.get(cleaned.lower())
    if handle:
        return f"via {handle}"
    return f"via {cleaned}" if cleaned else "via source"


def fit_post(headline: str, credit: str, url: str) -> str:
    suffix = f" {credit} {url}"
    lead = " ".join((headline or "").split()) or "Update"
    text = lead
    if weighted_length(text + suffix) <= 280:
        return text + suffix
    trimmed = lead
    while trimmed and weighted_length(trimmed + "…" + suffix) > 280:
        trimmed = trimmed[:-1].rstrip()
    trimmed = trimmed.rstrip(" .,;:") + "…"
    while trimmed and weighted_length(trimmed + suffix) > 280:
        trimmed = trimmed[:-2].rstrip(" .,;:") + "…"
    return (trimmed + suffix).strip()


def compose_fallback(headline: str, url: str, credit: str) -> str:
    return fit_post(headline, credit, url)


def compose_story(story: Story, client=None) -> str:
    credit = credit_for_name(story.source)
    fallback = compose_fallback(story.headline, story.url, credit)
    if client is None:
        return fallback
    try:
        raw, _citations = client.complete(
            POST_SYSTEM,
            post_user_message(story.headline, story.summary, story.url, credit, story.region),
            POST_SCHEMA,
            "grokwire_post",
            tools=None,
        )
    except GrokError:
        return fallback
    text = str((raw or {}).get("text") or "").strip()
    if check_post(text, story.url):
        return fallback
    return text
