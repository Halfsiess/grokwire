"""Region tags. Keywords correct a feed's home region when the dateline is elsewhere."""

from __future__ import annotations

import re

REGIONS: tuple[str, ...] = (
    "north_america",
    "china",
    "europe",
    "middle_east",
    "asia_pacific",
    "latin_america",
    "africa",
    "global",
    "unknown",
)

REGION_LABELS = {
    "north_america": "North America",
    "china": "China",
    "europe": "Europe",
    "middle_east": "Middle East",
    "asia_pacific": "Asia-Pacific",
    "latin_america": "Latin America",
    "africa": "Africa",
    "global": "Global",
    "unknown": "Unknown",
}

# Longer phrases are matched as substrings. Short tokens use a word boundary
# so "ai" or "us" inside another word does not move the dateline.
_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "china",
        (
            "giga shanghai",
            "gigafactory shanghai",
            "shanghai",
            "shenzhen",
            "beijing",
            "guangzhou",
            "china",
            "chinese",
            "中国",
            "上海",
            "深圳",
            "北京",
        ),
    ),
    (
        "europe",
        (
            "giga berlin",
            "gigafactory berlin",
            "grünheide",
            "grunheide",
            "berlin",
            "germany",
            "deutschland",
            "europe",
            "european",
            "unece",
            "netherlands",
            "norway",
            "sweden",
            "france",
            "britain",
            "uk",
            "eu",
        ),
    ),
    (
        "middle_east",
        (
            "middle east",
            "uae",
            "dubai",
            "abu dhabi",
            "saudi",
            "qatar",
            "bahrain",
            "israel",
            "kuwait",
            "oman",
        ),
    ),
    (
        "asia_pacific",
        (
            "asia-pacific",
            "asia pacific",
            "japan",
            "japanese",
            "korea",
            "korean",
            "australia",
            "australian",
            "india",
            "indian",
            "singapore",
            "taiwan",
            "indonesia",
            "thailand",
            "vietnam",
            "new zealand",
            "apac",
        ),
    ),
    (
        "latin_america",
        (
            "latin america",
            "mexico",
            "brazilian",
            "brazil",
            "chile",
            "argentina",
            "colombia",
        ),
    ),
    (
        "africa",
        (
            "south africa",
            "nigeria",
            "kenya",
            "africa",
            "african",
        ),
    ),
    (
        "north_america",
        (
            "united states",
            "california",
            "texas",
            "starbase",
            "cpuc",
            "nasdaq",
            "canada",
            "mexico city",
            "us",
            "u.s.",
        ),
    ),
)


def region_label(region: str) -> str:
    return REGION_LABELS.get(region, "Unknown")


def canonicalize_region(value: str) -> str:
    token = (value or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "asia_pacific": "asia_pacific",
        "asiapacific": "asia_pacific",
        "apac": "asia_pacific",
        "middleeast": "middle_east",
        "middle_east": "middle_east",
        "us": "north_america",
        "usa": "north_america",
        "northamerica": "north_america",
        "latam": "latin_america",
        "latinamerica": "latin_america",
    }
    token = aliases.get(token, token)
    if token in REGIONS:
        return token
    return "unknown"


def infer_region(text: str, default: str = "unknown") -> str:
    """Pick one region from the text. Two real datelines means the story is global."""
    haystack = (text or "").lower()
    matched: list[tuple[str, str]] = []
    for region, patterns in _RULES:
        for pattern in patterns:
            if _hit(haystack, pattern):
                matched.append((region, pattern))
    patterns_hit = [pattern for _region, pattern in matched]
    scores: dict[str, int] = {}
    for region, pattern in matched:
        if any(pattern != other and pattern in other for other in patterns_hit):
            continue
        points = 2 if (" " in pattern or len(pattern) > 6) else 1
        scores[region] = scores.get(region, 0) + points
    if not scores:
        fallback = canonicalize_region(default)
        return fallback if fallback in REGIONS else "unknown"
    if len(scores) >= 2:
        ordered = sorted(scores.values(), reverse=True)
        if ordered[1] * 2 >= ordered[0]:
            return "global"
    return max(scores, key=lambda region: scores[region])


def _hit(haystack: str, pattern: str) -> bool:
    if any(ord(char) > 127 for char in pattern) or " " in pattern or len(pattern) > 4:
        return pattern in haystack
    return re.search(rf"(?<![a-z0-9]){re.escape(pattern)}(?![a-z0-9])", haystack) is not None
