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
class AiReviewConfig:
    """Advisory Grok pre-check of new drafts (grokwire.ai). It never blocks or posts anything."""

    enabled: bool = True


@dataclass
class AppConfig:
    feeds: list[Feed] = field(default_factory=list)
    subreddits: list[str] = field(default_factory=list)
    channels: list[Channel] = field(default_factory=list)
    extra_confirmed_domains: list[str] = field(default_factory=list)
    # YouTube RSS fallback (no API key): keep uploads from the last N hours,
    # at most M per channel.
    youtube_max_age_hours: float = 48.0
    youtube_per_channel: int = 2
    youtube_max_total: int = 10
    posting: PostingConfig = field(default_factory=PostingConfig)
    watch: WatchConfig = field(default_factory=WatchConfig)
    ai_review: AiReviewConfig = field(default_factory=AiReviewConfig)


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
    """Tesla and SpaceX, plus the Tesla/EV YouTubers Christopher follows.

    Every channel has a channel_id so the public RSS feed works without a
    YouTube API key. Each id was checked against the channel page and its feed
    title on 2026-12-08. Out of Spec Guide and Out of Spec Podcast now publish
    as Out of Spec Deals and Out of Spec BITS (same channel ids).
    """
    return [
        Channel("Tesla", handle="tesla", channel_id="UC5WjFrtBdufl6CZojX3D8dQ", official=True),
        Channel("SpaceX", handle="spacex", channel_id="UCtI0Hodo5o5dUb67FeUjDeA", official=True),
        Channel("Dirty Tesla", handle="DirtyTesla", channel_id="UCaBOIBVD_f6eyRRRBRrCz8w"),
        Channel("Whole Mars Catalog", handle="WholeMars", channel_id="UC64s9c3fmDQ1as6nD83fKOA"),
        Channel("Joe Tegtmeyer", handle="JoeTegtmeyer", channel_id="UC4UwT7zCc-T_BN9_E45FVNA"),
        Channel("Chuck Cook", handle="ChuckCook", channel_id="UCwdbsDtaMAh6QXvcbp08YzQ"),
        Channel("AI DRIVR", handle="AIDRIVR", channel_id="UCMXzc5fADodNEdkSbHXZlpg"),
        Channel("Iowa Tesla Guy", handle="iowatesla", channel_id="UCFOMi555hn7mUDdQYBKQQXA"),
        Channel("Jeremiah Jones", handle="JremiahJones", channel_id="UCp4OwNM6hPwqB1Tq51Q2SGA"),
        Channel("Rich Rebuilds", handle="RichRebuilds", channel_id="UCfV0_wbjG8KJADuZT2ct4SA"),
        Channel("Everyday Chris", handle="EverydayChris", channel_id="UC6xhx04M7BesmhstRzbqE8Q"),
        Channel("Kim Java", handle="ItsKimJava", channel_id="UCLdTYHvdML-EXsPeiiYJLqA"),
        Channel("Out of Spec Reviews", handle="OutofSpecReviews", channel_id="UCVRZKu68-4tQIk7_3CJ_wKA"),
        Channel("Out of Spec Motoring", handle="OutofSpecMotoring", channel_id="UCyIzTVZNIAMY9JhzKc-rriQ"),
        Channel("Out of Spec Dave", handle="outofspecdave1554", channel_id="UC24YEMb6_pMxCjeRVNF3sEA"),
        Channel("Out of Spec Detailing", handle="OutofSpecDetailing", channel_id="UCSLky7ZLny5UhJ9bKUaxWFA"),
        Channel("Out of Spec Deals", handle="outofspecdeals", channel_id="UCV42XO3vqTU2wZxfFi-5DQA"),
        Channel("Out of Spec BITS", handle="OutofSpecBITS", channel_id="UCvzAhsatPsUkRsxJfY6zB3A"),
        Channel("CarsWithKev", handle="carswithkevfsd", channel_id="UC2uIqMlYlu0CcnMC_uXD6JQ"),
        Channel("Brighter with Herbert", handle="BrighterwithHerbert", channel_id="UC4DBLlq1x0AKmip1QJUcbXg"),
        Channel("Nico Murillo", handle="NicoMurillo", channel_id="UCN9R5KD8MS6GUz3IUWBOnCQ"),
        Channel("Wham Baam Teslacam", handle="WhamBaamTeslacam", channel_id="UCbMoDtZ6Ani-eyHzCvxeVCw"),
        Channel("Now You Know", handle="NowYouKnowChannel", channel_id="UCMFmrcGuFNu_59L0pHcR0OA"),
        Channel("David Moss", handle="DavidMossAI", channel_id="UC0Jn3i_LWIRdYuljWTkAp9w"),
        Channel("JoshWest247", handle="JoshWest247", channel_id="UC2gLwLvZ8CdhYN9ww7O_CZw"),
        Channel("Gjeebs", handle="Gjeebs", channel_id="UCC1Mi4fVXKETdFGDlW7rC3w"),
        Channel("Tesla Flex", handle="TeslaFlex", channel_id="UCIMasKY5YlgzcOmxVW4loaw"),
        Channel("Farzad", handle="FARZAD-FM", channel_id="UCgbyN_o-Guwpyqfuuz3pyIw"),
        Channel("Everyday Sandro", handle="EverydaySandro", channel_id="UCrCuAJQFy9Wy1AfFmfWKP-g"),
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
        "youtube": {
            "max_age_hours": config.youtube_max_age_hours,
            "per_channel": config.youtube_per_channel,
            "max_total": config.youtube_max_total,
        },
        "watch": asdict(config.watch),
        "posting": asdict(config.posting),
        "ai_review": asdict(config.ai_review),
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
    youtube = raw.get("youtube") or {}
    if isinstance(youtube, dict):
        if "max_age_hours" in youtube:
            config.youtube_max_age_hours = float(youtube["max_age_hours"])
        if "per_channel" in youtube:
            config.youtube_per_channel = int(youtube["per_channel"])
        if "max_total" in youtube:
            config.youtube_max_total = int(youtube["max_total"])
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
    ai_review = raw.get("ai_review") or {}
    if isinstance(ai_review, dict) and "enabled" in ai_review:
        config.ai_review.enabled = bool(ai_review["enabled"])
    return config


def write_default_config(path: Path) -> None:
    if path.exists():
        raise ConfigError(f"{path} already exists")
    path.write_text(
        json.dumps(config_to_dict(default_config()), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
