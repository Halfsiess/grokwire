"""Read-only X API v2 calls made with the @GrokWire OAuth 2.0 user token.

Nothing here writes to X. Missing scopes and plan limits come back as
XApiError, and `explain_error` turns them into one plain sentence.
"""

from __future__ import annotations

import json
import urllib.parse
from datetime import datetime, timezone

from grokwire.errors import ConfigError, XApiError
from grokwire.http import USER_AGENT, Transport, urllib_transport
from grokwire.xpost.oauth2 import OAuth2TokenStore, oauth2_configured

API = "https://api.x.com/2"

USER_FIELDS = "id,name,username,description,url,pinned_tweet_id,public_metrics,created_at,verified,entities"
TWEET_FIELDS = "created_at,public_metrics,referenced_tweets,entities,lang,attachments,author_id,text"
OWN_TWEET_FIELDS = TWEET_FIELDS + ",non_public_metrics,organic_metrics"


def iso(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def explain_error(exc: XApiError, need: str = "") -> str:
    """One sentence a person can act on."""
    detail = (exc.detail or "").lower()
    if exc.status == 401:
        return "X rejected the token (401). Re-run the OAuth 2.0 sign-in as @GrokWire."
    if exc.status == 429:
        return "X rate limit reached (429). Try again in a few minutes."
    if exc.status == 403:
        if "scope" in detail or "unsupported-authentication" in detail or "forbidden" in detail:
            extra = f" It needs the {need} scope or plan access." if need else ""
            return f"X refused this call (403: {exc.detail[:120].strip()}).{extra}"
        return f"X refused this call (403: {exc.detail[:160].strip()})."
    return f"X API error {exc.status}: {exc.detail[:160].strip()}"


class XReader:
    """GET-only client. Refreshes the token once on a 401."""

    def __init__(self, store: OAuth2TokenStore, transport: Transport | None = None, timeout: float = 30) -> None:
        self.store = store
        self.transport = transport or urllib_transport
        self.timeout = timeout
        self.calls = 0

    @classmethod
    def from_env(cls, transport: Transport | None = None) -> "XReader":
        if not oauth2_configured():
            raise ConfigError("this command needs the OAuth 2.0 token file (see: grokwire auth status)")
        store = OAuth2TokenStore.from_env(transport=transport)
        store.load()
        return cls(store, transport=transport)

    @property
    def scopes(self) -> list[str]:
        return self.store.load().scope.split()

    def get(self, path: str, params: dict | None = None) -> dict:
        query = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v not in (None, "")})
        url = f"{API}{path}" + (f"?{query}" if query else "")
        token = self.store.access_token()
        status, raw = self._send(url, token)
        if status == 401:
            token = self.store.force_refresh()
            status, raw = self._send(url, token)
        text = raw.decode("utf-8", errors="replace")
        if status >= 400:
            raise XApiError(f"X API returned {status}: {text[:200]}", status=status, detail=_detail(text))
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise XApiError("X API returned non-JSON", status=status, detail=text[:200]) from exc
        return payload if isinstance(payload, dict) else {}

    def _send(self, url: str, token: str) -> tuple[int, bytes]:
        self.calls += 1
        return self.transport(
            "GET", url, {"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT}, None, self.timeout
        )

    # --- lookups -------------------------------------------------------

    def me(self, expansions_pinned: bool = True) -> dict:
        params = {"user.fields": USER_FIELDS}
        if expansions_pinned:
            params.update({"expansions": "pinned_tweet_id", "tweet.fields": "created_at,public_metrics,text"})
        return self.get("/users/me", params)

    def users_by_username(self, usernames: list[str]) -> list[dict]:
        found: list[dict] = []
        for start in range(0, len(usernames), 100):
            chunk = usernames[start : start + 100]
            payload = self.get("/users/by", {"usernames": ",".join(chunk), "user.fields": "id,name,username,public_metrics"})
            found.extend(payload.get("data") or [])
        return found

    def user_posts(
        self,
        user_id: str,
        *,
        start_time: datetime | None = None,
        max_results: int = 10,
        exclude: str = "",
        own: bool = False,
        pages: int = 1,
    ) -> tuple[list[dict], dict]:
        """Newest-first posts. Returns (posts, includes of the last page)."""
        posts: list[dict] = []
        token = ""
        includes: dict = {}
        for _ in range(max(1, pages)):
            params = {
                "max_results": max(5, min(100, max_results)),
                "tweet.fields": OWN_TWEET_FIELDS if own else TWEET_FIELDS,
                "expansions": "attachments.media_keys" if own else "",
                "media.fields": "type" if own else "",
                "exclude": exclude,
                "start_time": iso(start_time) if start_time else "",
                "pagination_token": token,
            }
            payload = self.get(f"/users/{user_id}/tweets", params)
            posts.extend(payload.get("data") or [])
            includes = payload.get("includes") or includes
            token = str((payload.get("meta") or {}).get("next_token") or "")
            if not token:
                break
        return posts, includes


def _detail(text: str) -> str:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return text[:200]
    if isinstance(payload, dict):
        return str(payload.get("detail") or payload.get("title") or payload.get("error") or text[:200])
    return text[:200]
