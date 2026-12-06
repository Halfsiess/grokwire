"""Round-robin stories so a long US feed cannot crowd out the rest of the world."""

from __future__ import annotations

from grokwire.models import SourceItem
from grokwire.regions import REGIONS

# Required regions are pulled first. North America is still included; it just
# does not go first when the prompt budget is tight.
REGION_ORDER = (
    "china",
    "europe",
    "middle_east",
    "asia_pacific",
    "latin_america",
    "africa",
    "north_america",
    "global",
    "unknown",
)


def mix_by_region(items: list[SourceItem], limit: int = 30) -> list[SourceItem]:
    buckets: dict[str, list[SourceItem]] = {region: [] for region in REGION_ORDER}
    for item in items:
        buckets.setdefault(item.region if item.region in REGIONS else "unknown", []).append(item)
    picked: list[SourceItem] = []
    while len(picked) < limit and any(buckets.values()):
        for region in list(buckets):
            if not buckets[region]:
                continue
            picked.append(buckets[region].pop(0))
            if len(picked) >= limit:
                break
    return picked
