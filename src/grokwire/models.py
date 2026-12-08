"""Plain data for briefs, source items, and the market snapshot."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field


SECTIONS: tuple[tuple[str, str], ...] = (
    ("fsd", "FSD"),
    ("robotaxi", "Robotaxi"),
    ("optimus", "Optimus"),
    ("cybercab", "Cybercab"),
    ("spacex", "SpaceX & Starship"),
    ("xai", "xAI & Grok"),
    ("x", "X"),
    ("neuralink", "Neuralink"),
    ("boring", "The Boring Company"),
)

SECTION_IDS = tuple(sid for sid, _title in SECTIONS)
SECTION_TITLES = dict(SECTIONS)


@dataclass
class Story:
    headline: str
    summary: str
    url: str
    source: str
    region: str
    confidence: str
    published: str = ""
    original_language: str = "en"
    original_title: str = ""
    identity: str = ""
    # Watch score category (for example "tsla"). Brief stories leave it empty.
    category: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict) -> Story:
        return cls(
            category=str(raw.get("category") or ""),
            headline=str(raw.get("headline") or ""),
            summary=str(raw.get("summary") or ""),
            url=str(raw.get("url") or ""),
            source=str(raw.get("source") or ""),
            region=str(raw.get("region") or "unknown"),
            confidence=str(raw.get("confidence") or "rumor"),
            published=str(raw.get("published") or ""),
            original_language=str(raw.get("original_language") or "en"),
            original_title=str(raw.get("original_title") or ""),
            identity=str(raw.get("identity") or ""),
        )


@dataclass
class Section:
    id: str
    title: str
    stories: list[Story] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "stories": [story.to_dict() for story in self.stories],
        }

    @classmethod
    def from_dict(cls, raw: dict) -> Section:
        return cls(
            id=str(raw.get("id") or ""),
            title=str(raw.get("title") or ""),
            stories=[Story.from_dict(item) for item in raw.get("stories") or []],
        )


@dataclass
class StockSnapshot:
    symbol: str = "TSLA"
    price: float | None = None
    previous_close: float | None = None
    change: float | None = None
    change_percent: float | None = None
    currency: str = "USD"
    as_of: str = ""
    trend: str = "unknown"
    closes: list[float] = field(default_factory=list)
    source_url: str = "https://finance.yahoo.com/quote/TSLA"
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.price is not None and not self.error

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict | None) -> StockSnapshot:
        if not raw:
            return cls(error="no market snapshot")
        closes = []
        for value in raw.get("closes") or []:
            if isinstance(value, (int, float)):
                closes.append(float(value))
        price = raw.get("price")
        previous = raw.get("previous_close")
        return cls(
            symbol=str(raw.get("symbol") or "TSLA"),
            price=float(price) if isinstance(price, (int, float)) else None,
            previous_close=float(previous) if isinstance(previous, (int, float)) else None,
            change=float(raw["change"]) if isinstance(raw.get("change"), (int, float)) else None,
            change_percent=(
                float(raw["change_percent"])
                if isinstance(raw.get("change_percent"), (int, float))
                else None
            ),
            currency=str(raw.get("currency") or "USD"),
            as_of=str(raw.get("as_of") or ""),
            trend=str(raw.get("trend") or "unknown"),
            closes=closes,
            source_url=str(raw.get("source_url") or "https://finance.yahoo.com/quote/TSLA"),
            error=str(raw.get("error") or ""),
        )


@dataclass
class Digest:
    date: str
    display_date: str
    headline: str
    sections: list[Section]
    watch: list[str]
    stock: StockSnapshot
    model: str
    generated_at: str
    notes: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    live: bool = True

    def stories(self) -> list[Story]:
        found: list[Story] = []
        for section in self.sections:
            found.extend(section.stories)
        return found

    def to_dict(self) -> dict:
        return {
            "date": self.date,
            "display_date": self.display_date,
            "headline": self.headline,
            "sections": [section.to_dict() for section in self.sections],
            "watch": list(self.watch),
            "stock": self.stock.to_dict(),
            "model": self.model,
            "generated_at": self.generated_at,
            "notes": list(self.notes),
            "dropped": list(self.dropped),
            "live": self.live,
        }

    @classmethod
    def from_dict(cls, raw: dict) -> Digest:
        return cls(
            date=str(raw.get("date") or ""),
            display_date=str(raw.get("display_date") or raw.get("date") or ""),
            headline=str(raw.get("headline") or ""),
            sections=[Section.from_dict(item) for item in raw.get("sections") or []],
            watch=[str(item) for item in raw.get("watch") or []],
            stock=StockSnapshot.from_dict(raw.get("stock")),
            model=str(raw.get("model") or ""),
            generated_at=str(raw.get("generated_at") or ""),
            notes=[str(item) for item in raw.get("notes") or []],
            dropped=[str(item) for item in raw.get("dropped") or []],
            live=bool(raw.get("live", True)),
        )


@dataclass
class SourceItem:
    title: str
    url: str
    source: str
    origin: str
    region: str
    language: str
    summary: str = ""
    published: str = ""
    quality: str = "rumor"
    author: str = ""
    original_title: str = ""
    also: list[str] = field(default_factory=list)
    identity: str = ""
