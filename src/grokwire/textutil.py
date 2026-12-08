"""Length counting that follows X's rule: each URL weighs 23 characters."""

from __future__ import annotations

import re

from grokwire.urls import extract_urls

_URL_RE = re.compile(r"https?://[^\s)>\]]+")


def sanitize(text: str) -> str:
    """Drop control characters so model text cannot smuggle terminal escapes."""
    kept = []
    for char in text or "":
        code = ord(char)
        if char in "\n\t" or code >= 32:
            if code != 127:
                kept.append(char)
    return "".join(kept)


def _weight(text: str) -> int:
    total = 0
    for char in text:
        # A rough stand-in for X's wide-character weights.
        total += 2 if ord(char) >= 0x1100 else 1
    return total


def weighted_length(text: str) -> int:
    total = 0
    index = 0
    for match in _URL_RE.finditer(text or ""):
        total += _weight(text[index : match.start()])
        total += 23
        index = match.end()
    total += _weight((text or "")[index:])
    return total


# "via" as a word, then whitespace, then a source name or @handle. The name is
# the run of non-space tokens up to the end of the line or the next URL, and it
# has to contain a letter or digit ("via -" and a bare "via @" do not count).
_CREDIT_RE = re.compile(
    r"(?<!\w)via\s+(?P<name>(?:(?!https?://)\S+)(?:[ \t]+(?!https?://)\S+)*)",
    re.IGNORECASE,
)
MISSING_CREDIT = "missing source credit (expected 'via <source> <url>')"


def has_credit(text: str) -> bool:
    """True when the text has "via <source name or @handle>"."""
    for match in _CREDIT_RE.finditer(text or ""):
        name = match.group("name")
        if any(char.isalnum() for char in name):
            return True
    return False


def check_news_post(text: str) -> str | None:
    """The source-credit rule for news posts: "via <source>" plus an http(s) URL.

    Replies are exempt; they are checked by check_reply instead.
    """
    body = text or ""
    if not has_credit(body):
        return MISSING_CREDIT
    if not extract_urls(body):
        return "source link is missing"
    return None


def check_post(text: str, source_url: str) -> str | None:
    """Return a reason not to post a news post, or None when the draft is still safe.

    A news post needs "via <source name or @handle>" and a link. The original
    source link has to survive an edit. A replacement link does not count: the
    credit has to point at the story that was queued.
    """
    body = (text or "").strip("\n")
    if not body.strip():
        return "the post is empty"
    length = weighted_length(body)
    if length > 280:
        return f"over the 280-character limit ({length})"
    problem = check_news_post(body)
    if problem:
        return problem
    from grokwire.urls import normalize_url

    wanted = normalize_url(source_url)
    if not wanted or wanted not in {normalize_url(url) for url in extract_urls(body)}:
        return "original source link is no longer in the post"
    return None
