"""Defaults and the optional grokwire.config.json file.

A config file replaces the feed list when it contains rss_feeds, so an edit
is the whole list, not a surprise merge. `grokwire config init` writes the
defaults out for you.
"""

from __future__ import annotations

import json
import urllib.parse
from dataclasses import asdict, dataclass, field
from pathlib import Path

from grokwire.errors import ConfigError
from grokwire.regions import REGIONS

_EN_QUERY = (
    'Tesla OR SpaceX OR Starlink OR xAI OR Neuralink OR "The Boring Company" '
    'OR Optimus OR Cybercab OR "Giga Shanghai" OR "Giga Berlin" OR robotaxi '
    'OR "full self-driving"'
)
_ZH_QUERY = "特斯拉 OR 上海超级工厂 OR 柏林 OR SpaceX OR 星链 OR Neuralink OR Optimus"


def _gnews(query: str, hl: str, gl: str, ceid: str) -> str:
    return "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": query, "hl": hl, "gl": gl, "ceid": ceid}
    )


@dataclass(frozen=True)
class Feed:
    name: str
    url: str
    region: str
    language: str


@dataclass(frozen=True)
class Channel:
    name: str
    handle: str = ""
    channel_id: str = ""
    region: str = "north_america"
    language: str = "en"
    official: bool = False


@dataclass
class PostingConfig:
    """Drafts are written for this account. The X tokens must belong to it."""

    mode: str = "approve"
    account: str = "GrokWire"
    run_by: str = "halfintelligens"
    daily_cap: int = 12
    min_seconds_between_posts: int = 120


def handle(name: str, default: str) -> str:
    cleaned = (name or "").strip().lstrip("@")
    return cleaned or default


def posting_label(posting: PostingConfig) -> str:
    account = handle(posting.account, "GrokWire")
    operator = handle(posting.run_by, "")
    if operator:
        return f"@{account} (run by @{operator})"
    return f"@{account}"


@dataclass
class WatchConfig:
    interval_seconds: int = 900
    min_score: int = 70
    move_percent: float = 3.0


@dataclass
class AppConfig:
    feeds: list[Feed] = field(default_factory=list)
    subreddits: list[str] = field(default_factory=list)
    channels: list[Channel] = field(default_factory=list)
    extra_confirmed_domains: list[str] = field(default_factory=list)
    posting: PostingConfig = field(default_factory=PostingConfig)
    watch: WatchConfig = field(default_factory=WatchConfig)


def default_feeds() -> list[Feed]:
    """US outlets and international ones, including non-English newsrooms.

    Google News rows are regional search feeds. They are leads: the digest
    asks Grok to prefer the publisher's own URL when search finds it. Direct
    outlet feeds are listed beside them. A feed that fails is skipped.
    """
    return [
        Feed("Electrek", "https://electrek.co/feed/", "north_america", "en"),
        Feed("Teslarati", "https://www.teslarati.com/feed/", "north_america", "en"),
        Feed("SpaceNews", "https://spacenews.com/feed/", "north_america", "en"),
        Feed("The Verge", "https://www.theverge.com/rss/index.xml", "north_america", "en"),
        Feed("BBC Technology", "https://feeds.bbci.co.uk/news/technology/rss.xml", "europe", "en"),
        Feed("The Guardian Technology", "https://www.theguardian.com/technology/rss", "europe", "en"),
        Feed("DW English", "https://rss.dw.com/rdf/rss-en-all", "europe", "en"),
        Feed("France 24", "https://www.france24.com/en/rss", "europe", "en"),
        Feed("Euronews", "https://www.euronews.com/rss", "europe", "en"),
        Feed("Le Monde", "https://www.lemonde.fr/en/rss/une.xml", "europe", "en"),
        Feed("Heise", "https://www.heise.de/rss/heise-atom.xml", "europe", "de"),
        Feed("Handelsblatt", "https://www.handelsblatt.com/contentexport/feed/schlagzeilen", "europe", "de"),
        Feed("SCMP", "https://www.scmp.com/rss/91/feed", "china", "en"),
        Feed("Google News China", _gnews(_ZH_QUERY, "zh-CN", "CN", "CN:zh-Hans"), "china", "zh"),
        Feed("Al Jazeera", "https://www.aljazeera.com/xml/rss/all.xml", "middle_east", "en"),
        Feed("Arab News", "https://www.arabnews.com/rss.xml", "middle_east", "en"),
        Feed("Google News Middle East", _gnews(_EN_QUERY, "en", "AE", "AE:en"), "middle_east", "en"),
        Feed("The Japan Times", "https://www.japantimes.co.jp/feed/", "asia_pacific", "en"),
        Feed("Channel News Asia", "https://www.channelnewsasia.com/api/v1/rss-outbound-feed?_format=xml", "asia_pacific", "en"),
        Feed("ABC Australia", "https://www.abc.net.au/news/feed/51120/rss.xml", "asia_pacific", "en"),
        Feed("Google News Asia-Pacific", _gnews(_EN_QUERY, "en", "JP", "JP:en"), "asia_pacific", "en"),
        Feed("Google News Latin America", _gnews(_EN_QUERY, "en", "BR", "BR:en"), "latin_america", "en"),
        Feed("Google News Africa", _gnews(_EN_QUERY, "en", "ZA", "ZA:en"), "africa", "en"),
    ]


def default_channels() -> list[Channel]:
    return [
        Channel("Tesla", handle="tesla", official=True),
        Channel("SpaceX", handle="spacex", official=True),
    ]


def default_config() -> AppConfig:
    return AppConfig(
        feeds=default_feeds(),
        subreddits=["teslamotors", "SelfDrivingCars", "TeslaLounge"],
        channels=default_channels(),
    )


def _feed_from(raw: object) -> Feed:
    if not isinstance(raw, dict):
        raise ConfigError("each rss feed must be an object")
    name = str(raw.get("name") or "").strip()
    url = str(raw.get("url") or "").strip()
    region = str(raw.get("region") or "unknown").strip()
    language = str(raw.get("language") or "en").strip().lower() or "en"
    if not name or not url:
        raise ConfigError("each rss feed needs a name and a url")
    if region not in REGIONS:
        raise ConfigError(f"feed {name!r} has unknown region {region!r}")
    return Feed(name, url, region, language)


def _channel_from(raw: object) -> Channel:
    if not isinstance(raw, dict):
        raise ConfigError("each YouTube channel must be an object")
    name = str(raw.get("name") or "").strip()
    handle = str(raw.get("handle") or "").strip().lstrip("@")
    channel_id = str(raw.get("channel_id") or raw.get("id") or "").strip()
    if not name or not (handle or channel_id):
        raise ConfigError("each YouTube channel needs a name and a handle or channel_id")
    region = str(raw.get("region") or "north_america").strip()
    if region not in REGIONS:
        raise ConfigError(f"channel {name!r} has unknown region {region!r}")
    return Channel(
        name=name,
        handle=handle,
        channel_id=channel_id,
        region=region,
        language=str(raw.get("language") or "en").strip().lower() or "en",
        official=bool(raw.get("official", False)),
    )


def config_to_dict(config: AppConfig) -> dict:
    return {
        "rss_feeds": [asdict(feed) for feed in config.feeds],
        "subreddits": list(config.subreddits),
        "youtube_channels": [asdict(channel) for channel in config.channels],
        "confirmed_domains": list(config.extra_confirmed_domains),
        "watch": asdict(config.watch),
        "posting": asdict(config.posting),
    }


def load_config(path: Path | None = None) -> AppConfig:
    if path is None:
        default_path = Path("grokwire.config.json")
        if default_path.exists():
            path = default_path
        else:
            return default_config()
    if not path.exists():
        raise ConfigError(f"config file not found: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"config file is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError("config file must be a JSON object")
    config = default_config()
    if "rss_feeds" in raw:
        config.feeds = [_feed_from(item) for item in raw.get("rss_feeds") or []]
    if "subreddits" in raw:
        config.subreddits = [str(item) for item in raw.get("subreddits") or []]
    if "youtube_channels" in raw:
        config.channels = [_channel_from(item) for item in raw.get("youtube_channels") or []]
    if "confirmed_domains" in raw:
        config.extra_confirmed_domains = [
            str(item).lower() for item in raw.get("confirmed_domains") or []
        ]
    watch = raw.get("watch") or {}
    if isinstance(watch, dict):
        if "interval_seconds" in watch:
            config.watch.interval_seconds = int(watch["interval_seconds"])
        if "min_score" in watch:
            config.watch.min_score = int(watch["min_score"])
        if "move_percent" in watch:
            config.watch.move_percent = float(watch["move_percent"])
    posting = raw.get("posting") or {}
    if isinstance(posting, dict):
        mode = str(posting.get("mode") or config.posting.mode)
        if mode not in {"approve", "dry-run", "auto"}:
            raise ConfigError("posting.mode must be approve, dry-run, or auto")
        config.posting.mode = mode
        if "account" in posting:
            config.posting.account = handle(str(posting.get("account") or ""), "GrokWire")
        if "run_by" in posting:
            config.posting.run_by = handle(str(posting.get("run_by") or ""), "halfintelligens")
        if "daily_cap" in posting:
            config.posting.daily_cap = int(posting["daily_cap"])
        if "min_seconds_between_posts" in posting:
            config.posting.min_seconds_between_posts = int(posting["min_seconds_between_posts"])
    return config


def write_default_config(path: Path) -> None:
    if path.exists():
        raise ConfigError(f"{path} already exists")
    path.write_text(
        json.dumps(config_to_dict(default_config()), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
