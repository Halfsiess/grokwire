"""Queue, posted-story log, seen URLs, and the daily archive."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from grokwire.models import Digest
from grokwire.urls import normalize_url


def save_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def load_json(path: Path, default: object) -> object:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


@dataclass
class QueueItem:
    id: str
    status: str
    text: str
    url: str
    credit: str
    headline: str
    region: str
    created_at: str
    kind: str = "story"
    thread: list[dict] = field(default_factory=list)
    posted_count: int = 0
    identity: str = ""
    error: str = ""

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "status": self.status,
            "text": self.text,
            "url": self.url,
            "credit": self.credit,
            "headline": self.headline,
            "region": self.region,
            "created_at": self.created_at,
            "kind": self.kind,
            "thread": self.thread,
            "posted_count": self.posted_count,
            "identity": self.identity or normalize_url(self.url),
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, raw: dict) -> QueueItem:
        return cls(
            id=str(raw.get("id") or ""),
            status=str(raw.get("status") or "pending"),
            text=str(raw.get("text") or ""),
            url=str(raw.get("url") or ""),
            credit=str(raw.get("credit") or ""),
            headline=str(raw.get("headline") or ""),
            region=str(raw.get("region") or ""),
            created_at=str(raw.get("created_at") or ""),
            kind=str(raw.get("kind") or "story"),
            thread=list(raw.get("thread") or []),
            posted_count=int(raw.get("posted_count") or 0),
            identity=str(raw.get("identity") or ""),
            error=str(raw.get("error") or ""),
        )


class StateStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.queue_path = root / "queue.json"
        self.posted_path = root / "posted.json"
        self.seen_path = root / "seen.json"
        self.archive_dir = root / "archive"

    def load_queue(self) -> list[QueueItem]:
        raw = load_json(self.queue_path, {"items": []})
        items = raw.get("items") if isinstance(raw, dict) else []
        return [QueueItem.from_dict(item) for item in items or []]

    def save_queue(self, items: list[QueueItem]) -> None:
        save_json(self.queue_path, {"items": [item.to_dict() for item in items]})

    def load_posted(self) -> list[dict]:
        raw = load_json(self.posted_path, {"posts": []})
        posts = raw.get("posts") if isinstance(raw, dict) else []
        return list(posts or [])

    def save_posted(self, posts: list[dict]) -> None:
        save_json(self.posted_path, {"posts": posts})

    def posted_identities(self) -> set[str]:
        found = set()
        for post in self.load_posted():
            identity = str(post.get("identity") or "") or normalize_url(str(post.get("url") or ""))
            if identity:
                found.add(identity)
        return found

    def already_posted(self, identity: str) -> bool:
        return identity in self.posted_identities()

    def record_post(self, identity: str, url: str, text: str, tweet_id: str, when: datetime) -> None:
        posts = self.load_posted()
        posts.append(
            {
                "identity": identity,
                "url": url,
                "text": text,
                "tweet_id": tweet_id,
                "at": when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
        )
        self.save_posted(posts)

    def posts_today(self, when: datetime) -> list[dict]:
        day = when.astimezone(timezone.utc).strftime("%Y-%m-%d")
        return [post for post in self.load_posted() if str(post.get("at") or "").startswith(day)]

    def last_post_at(self) -> datetime | None:
        posts = self.load_posted()
        if not posts:
            return None
        stamp = str(posts[-1].get("at") or "")
        if not stamp:
            return None
        return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)

    def block_reason(
        self,
        when: datetime,
        *,
        mode: str,
        daily_cap: int,
        min_seconds: int,
    ) -> str | None:
        if len(self.posts_today(when)) >= daily_cap:
            return f"daily cap of {daily_cap} posts reached"
        if mode == "auto":
            last = self.last_post_at()
            if last is not None:
                elapsed = (when.astimezone(timezone.utc) - last).total_seconds()
                if elapsed < min_seconds:
                    return f"rate limit: wait {int(min_seconds - elapsed)}s"
        return None

    def seen(self) -> set[str]:
        raw = load_json(self.seen_path, {"ids": []})
        values = raw.get("ids") if isinstance(raw, dict) else []
        return {str(item) for item in values or []}

    def mark_seen(self, identities: set[str]) -> None:
        save_json(self.seen_path, {"ids": sorted(identities)})

    def archive_digest(self, digest: Digest) -> Path:
        path = self.archive_dir / f"{digest.date}.json"
        save_json(path, digest.to_dict())
        return path

    def load_digests(self, since: datetime, until: datetime) -> list[Digest]:
        if not self.archive_dir.exists():
            return []
        start = since.astimezone(timezone.utc).date()
        end = until.astimezone(timezone.utc).date()
        found: list[Digest] = []
        for path in sorted(self.archive_dir.glob("*.json")):
            try:
                day = datetime.strptime(path.stem, "%Y-%m-%d").date()
            except ValueError:
                continue
            if day < start or day > end:
                continue
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                found.append(Digest.from_dict(raw))
        return found

    def latest_digest(self) -> Digest | None:
        until = datetime.now(timezone.utc)
        found = self.load_digests(until - timedelta(days=14), until)
        return found[-1] if found else None
