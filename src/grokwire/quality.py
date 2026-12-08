"""Source-quality tags.

"confirmed" means the link is a company, a regulator, or a newsroom on the
list below. "rumor" means a forum, an aggregator, an unrecognized domain, or
a social account that is not an official one. This is not an independent
fact-check of the article.
"""

from __future__ import annotations

import re

from grokwire.urls import hostname

# Quality tags that the draft step turns into pending drafts by default.
# "rumor" is left out unless --include-rumors is passed. "creator_video" is an
# upload from a YouTube creator Christopher follows: not a confirmed newsroom,
# but drafted through the normal flow and still approval-only.
DRAFTABLE_QUALITIES = frozenset({"confirmed", "creator_video"})
KNOWN_QUALITIES = DRAFTABLE_QUALITIES | {"rumor"}

CONFIRMED_DOMAINS = frozenset(
    {
        "tesla.com",
        "spacex.com",
        "starlink.com",
        "x.ai",
        "neuralink.com",
        "boringcompany.com",
        "sec.gov",
        "cpuc.ca.gov",
        "dmv.ca.gov",
        "faa.gov",
        "nasa.gov",
        "federalregister.gov",
        "europa.eu",
        "unece.org",
        "reuters.com",
        "apnews.com",
        "bloomberg.com",
        "wsj.com",
        "ft.com",
        "cnbc.com",
        "bbc.co.uk",
        "bbc.com",
        "theguardian.com",
        "dw.com",
        "france24.com",
        "euronews.com",
        "lemonde.fr",
        "handelsblatt.com",
        "heise.de",
        "scmp.com",
        "arabnews.com",
        "aljazeera.com",
        "japantimes.co.jp",
        "channelnewsasia.com",
        "abc.net.au",
        "spacenews.com",
        "electrek.co",
        "teslarati.com",
        "theverge.com",
        "arstechnica.com",
        "space.com",
        "nasaspaceflight.com",
        "finance.yahoo.com",
    }
)

# Handles we are willing to treat as a primary source. Anything else on X
# stays a rumor even when the post is confident.
OFFICIAL_X_HANDLES = frozenset(
    {
        "tesla",
        "spacex",
        "starlink",
        "xai",
        "neuralink",
        "boringcompany",
        "elonmusk",
    }
)

_STATUS_RE = re.compile(r"/(?P<handle>[A-Za-z0-9_]{1,15})/status/\d+")


def host_matches(host: str, domains: frozenset[str] | set[str]) -> bool:
    host = host.lower()
    if host.startswith("www."):
        host = host[4:]
    for domain in domains:
        if host == domain or host.endswith("." + domain):
            return True
    return False


def x_handle(url: str) -> str:
    host = hostname(url)
    if host not in {"x.com", "twitter.com"}:
        return ""
    path = url.split(host, 1)[-1]
    match = _STATUS_RE.search(path)
    if not match:
        return ""
    return match.group("handle").lower()


def quality_for(
    url: str,
    origin: str,
    *,
    official_channel: bool = False,
    extra_domains: frozenset[str] | set[str] | None = None,
) -> str:
    host = hostname(url)
    if host == "reddit.com" or host.endswith(".reddit.com"):
        return "rumor"
    if origin == "youtube" and (host == "youtube.com" or host.endswith(".youtube.com")):
        return "confirmed" if official_channel else "creator_video"
    if host in {"x.com", "twitter.com"}:
        handle = x_handle(url)
        return "confirmed" if handle in OFFICIAL_X_HANDLES else "rumor"
    domains = set(CONFIRMED_DOMAINS)
    if extra_domains:
        domains.update(item.lower() for item in extra_domains)
    if host_matches(host, domains):
        return "confirmed"
    return "rumor"
