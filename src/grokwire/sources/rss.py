"""RSS 2.0, Atom, and RDF. One bad feed never sinks the others."""

from __future__ import annotations

import re
from email.utils import parsedate_to_datetime
from xml.etree import ElementTree

from grokwire.config import Feed
from grokwire.errors import SourceError
from grokwire.http import USER_AGENT, Transport
from grokwire.models import SourceItem
from grokwire.quality import quality_for
from grokwire.regions import infer_region

_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")
_MAX_ITEMS = 8


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(element: ElementTree.Element, name: str) -> list[ElementTree.Element]:
    return [child for child in list(element) if _local(child.tag) == name]


def _text(element: ElementTree.Element, name: str) -> str:
    for child in _children(element, name):
        value = "".join(child.itertext()).strip()
        if value:
            return value
    return ""


def _link(element: ElementTree.Element) -> str:
    for child in _children(element, "link"):
        href = (child.attrib.get("href") or "").strip()
        rel = (child.attrib.get("rel") or "alternate").strip()
        if href.startswith("http") and rel in {"alternate", ""}:
            return href
        text = (child.text or "").strip()
        if text.startswith("http"):
            return text
    return ""


def strip_html(value: str) -> str:
    text = _TAG_RE.sub(" ", value or "")
    return _SPACE_RE.sub(" ", text).strip()


def normalize_date(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    if len(value) >= 10 and value[4] == "-" and value[7] == "-":
        return value[:10]
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return value[:32]
    if parsed is None:
        return value[:32]
    return parsed.date().isoformat()


def parse_feed(body: bytes, feed: Feed, extra_domains: frozenset[str] | set[str] | None = None) -> list[SourceItem]:
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError as exc:
        raise SourceError(f"could not parse feed XML ({exc})") from exc
    nodes = [element for element in root.iter() if _local(element.tag) in {"item", "entry"}]
    items: list[SourceItem] = []
    for node in nodes[:_MAX_ITEMS]:
        title = strip_html(_text(node, "title"))
        url = _link(node)
        if not title or not url.startswith("http"):
            continue
        summary = strip_html(
            _text(node, "description") or _text(node, "summary") or _text(node, "content")
        )[:400]
        published = normalize_date(
            _text(node, "pubDate") or _text(node, "published") or _text(node, "updated") or _text(node, "date")
        )
        language = feed.language or "en"
        region = infer_region(f"{title} {summary}", default=feed.region)
        items.append(
            SourceItem(
                title=title,
                url=url,
                source=feed.name,
                origin="rss",
                region=region,
                language=language,
                summary=summary,
                published=published,
                quality=quality_for(url, "rss", extra_domains=extra_domains),
                original_title=title if language != "en" else "",
            )
        )
    return items


def fetch_feed(
    feed: Feed,
    transport: Transport,
    extra_domains: frozenset[str] | set[str] | None = None,
    timeout: float = 12,
) -> list[SourceItem]:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml",
    }
    status, body = transport("GET", feed.url, headers, None, timeout)
    if status >= 400:
        raise SourceError(f"HTTP {status}")
    head = body.lstrip()[:800].lower()
    if not (head.startswith(b"<?xml") or head.startswith(b"<rss") or head.startswith(b"<feed") or b"<rdf" in head or b"<rss" in head):
        raise SourceError("response was not a feed")
    return parse_feed(body, feed, extra_domains)
