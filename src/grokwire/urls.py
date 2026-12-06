"""URL checks, normalization, and the same-story comparison used for dedupe."""

from __future__ import annotations

import re
import urllib.parse

TRACKING = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "utm_id",
    "ref",
    "ref_src",
    "fbclid",
    "gclid",
    "igshid",
    "mc_cid",
    "mc_eid",
    "si",
    "feature",
    "guce_referrer",
    "guce_referrer_sig",
}

_BLOCKED_HOSTS = {"example.com", "example.org", "example.net", "localhost"}
_URL_RE = re.compile(r"https?://[^\s)>\]]+")
_STOP = {
    "the",
    "a",
    "an",
    "of",
    "to",
    "and",
    "for",
    "in",
    "on",
    "with",
    "as",
    "at",
    "by",
    "from",
    "its",
    "after",
    "over",
    "into",
}


def valid_url(url: str) -> bool:
    if not url or any(ch.isspace() for ch in url):
        return False
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host in _BLOCKED_HOSTS or host.endswith((".example", ".invalid", ".test", ".local")):
        return False
    if "." not in host:
        return False
    return True


def hostname(url: str) -> str:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def extract_urls(text: str) -> list[str]:
    found = []
    for match in _URL_RE.findall(text or ""):
        cleaned = match.rstrip(".,;:!?")
        if cleaned:
            found.append(cleaned)
    return found


def normalize_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urllib.parse.urlsplit(raw)
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host in {"mobile.twitter.com", "twitter.com", "mobile.x.com"}:
        host = "x.com"
    path = urllib.parse.unquote(parsed.path or "")
    query_pairs = [
        (key, value)
        for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
        if key.lower() not in TRACKING
    ]
    if host == "youtu.be":
        video = path.strip("/")
        host = "youtube.com"
        path = "/watch"
        query_pairs = [("v", video)] if video else []
    elif host in {"youtube.com", "m.youtube.com"}:
        host = "youtube.com"
        if path.rstrip("/") == "/watch":
            path = "/watch"
            query_pairs = [(key, value) for key, value in query_pairs if key == "v"]
    path = re.sub(r"/+$", "", path) or "/"
    query = urllib.parse.urlencode(sorted(query_pairs))
    return urllib.parse.urlunsplit(("https", host, path, query, ""))


def tokens(title: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-z0-9]+", (title or "").lower())
        if token not in _STOP and len(token) > 2
    }


def titles_similar(left: str, right: str) -> bool:
    left_tokens = tokens(left)
    right_tokens = tokens(right)
    if len(left_tokens) < 3 or len(right_tokens) < 3:
        return False
    union = left_tokens | right_tokens
    if not union:
        return False
    return (len(left_tokens & right_tokens) / len(union)) >= 0.6
