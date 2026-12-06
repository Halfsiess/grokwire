"""JSON schemas sent to Grok. Every object is closed and fully required."""

from __future__ import annotations

from grokwire.models import SECTION_IDS
from grokwire.regions import REGIONS

STORY_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "headline",
        "summary",
        "url",
        "source",
        "published",
        "confidence",
        "region",
        "original_language",
        "original_title",
    ],
    "properties": {
        "headline": {
            "type": "string",
            "description": "English headline. Translate it when the source is not English.",
        },
        "summary": {
            "type": "string",
            "description": "One or two English sentences. No markdown.",
        },
        "url": {
            "type": "string",
            "description": "The exact http(s) URL of the page you used. Do not invent one.",
        },
        "source": {
            "type": "string",
            "description": "Publisher name, kept in its original form.",
        },
        "published": {
            "type": "string",
            "description": "YYYY-MM-DD, or an empty string if the date is not on the page.",
        },
        "confidence": {
            "type": "string",
            "enum": ["confirmed", "rumor"],
            "description": "confirmed for an official site, regulator, or established newsroom; rumor otherwise.",
        },
        "region": {
            "type": "string",
            "enum": list(REGIONS),
            "description": "Where the news happened, not where the server is hosted.",
        },
        "original_language": {
            "type": "string",
            "description": "ISO 639-1 code of the source page, or en, or unknown.",
        },
        "original_title": {
            "type": "string",
            "description": "Headline in the source language. Empty string when the source is English.",
        },
    },
}

SECTION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["id", "title", "stories"],
    "properties": {
        "id": {"type": "string", "enum": list(SECTION_IDS)},
        "title": {"type": "string"},
        "stories": {"type": "array", "items": STORY_SCHEMA},
    },
}

DIGEST_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["date", "headline", "sections", "watch"],
    "properties": {
        "date": {"type": "string", "description": "The briefing date, YYYY-MM-DD."},
        "headline": {
            "type": "string",
            "description": "One English sentence covering the day. No stock price.",
        },
        "sections": {"type": "array", "items": SECTION_SCHEMA},
        "watch": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Three to five things to watch next. No new factual claims.",
        },
    },
}

SCORE_CATEGORIES = [
    "fsd",
    "robotaxi",
    "optimus",
    "cybercab",
    "spacex",
    "xai",
    "x",
    "neuralink",
    "boring",
    "tsla",
    "other",
]

SCORE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["items"],
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "id",
                    "score",
                    "category",
                    "reason",
                    "english_title",
                    "english_summary",
                ],
                "properties": {
                    "id": {"type": "string"},
                    "score": {"type": "integer"},
                    "category": {"type": "string", "enum": SCORE_CATEGORIES},
                    "reason": {"type": "string"},
                    "english_title": {
                        "type": "string",
                        "description": "English translation of the title. Empty if the item is already English.",
                    },
                    "english_summary": {
                        "type": "string",
                        "description": "English translation of the summary. Empty if the item is already English.",
                    },
                },
            },
        },
    },
}

POST_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["text"],
    "properties": {
        "text": {
            "type": "string",
            "description": "One post under 240 characters. Include the exact credit and the exact URL.",
        }
    },
}
