"""POST https://api.x.com/2/tweets with OAuth 2.0 (preferred) or OAuth 1.0a user context."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass

from grokwire.errors import ConfigError, GrokError, XApiError
from grokwire.http import USER_AGENT, Transport, urllib_transport
from grokwire.xpost.oauth import authorization_header
from grokwire.xpost.oauth2 import OAuth2TokenStore, oauth2_configured

TWEET_URL = "https://api.x.com/2/tweets"


@dataclass(frozen=True)
class XCredentials:
    api_key: str
    api_secret: str
    access_token: str
    access_secret: str


def credentials_from_env() -> XCredentials:
    values = {
        "X_API_KEY": os.environ.get("X_API_KEY", "").strip(),
        "X_API_SECRET": os.environ.get("X_API_SECRET", "").strip(),
        "X_ACCESS_TOKEN": os.environ.get("X_ACCESS_TOKEN", "").strip(),
        "X_ACCESS_SECRET": os.environ.get("X_ACCESS_SECRET", "").strip(),
    }
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise ConfigError(
            "X posting needs "
            + ", ".join(missing)
            + ". Approval still works as a queue without them; posting does not."
        )
    return XCredentials(
        api_key=values["X_API_KEY"],
        api_secret=values["X_API_SECRET"],
        access_token=values["X_ACCESS_TOKEN"],
        access_secret=values["X_ACCESS_SECRET"],
    )


def _send_tweet(
    text: str,
    header: str,
    transport: Transport,
    timeout: float,
    in_reply_to: str | None = None,
) -> tuple[int, bytes]:
    payload: dict = {"text": text}
    if in_reply_to:
        payload["reply"] = {"in_reply_to_tweet_id": str(in_reply_to)}
    body = json.dumps(payload).encode("utf-8")
    return transport(
        "POST",
        TWEET_URL,
        {
            "Authorization": header,
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
        body,
        timeout,
    )


def _tweet_id_from_response(status: int, raw: bytes) -> str:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        payload = {}
    if status >= 400 or not isinstance(payload, dict):
        detail = raw.decode("utf-8", errors="replace")[:300]
        raise XApiError(f"X API returned {status}: {detail}", status=status, detail=detail)
    data = payload.get("data") or {}
    tweet_id = data.get("id") if isinstance(data, dict) else None
    if not tweet_id:
        raise GrokError("X API response did not include a post id")
    return str(tweet_id)


def post_tweet(
    text: str,
    credentials: XCredentials,
    transport: Transport | None = None,
    timeout: float = 30,
    in_reply_to: str | None = None,
) -> str:
    """Post with OAuth 1.0a user context (apps created before December 1, 2026)."""
    transport = transport or urllib_transport
    header = authorization_header(
        method="POST",
        url=TWEET_URL,
        consumer_key=credentials.api_key,
        consumer_secret=credentials.api_secret,
        token=credentials.access_token,
        token_secret=credentials.access_secret,
    )
    status, raw = _send_tweet(text, header, transport, timeout, in_reply_to)
    return _tweet_id_from_response(status, raw)


def post_tweet_oauth2(
    text: str,
    store: OAuth2TokenStore,
    transport: Transport | None = None,
    timeout: float = 30,
    in_reply_to: str | None = None,
) -> str:
    """Post with an OAuth 2.0 user access token. Refreshes and retries once on a 401."""
    transport = transport or urllib_transport
    token = store.access_token()
    status, raw = _send_tweet(text, f"Bearer {token}", transport, timeout, in_reply_to)
    if status == 401:
        token = store.force_refresh()
        status, raw = _send_tweet(text, f"Bearer {token}", transport, timeout, in_reply_to)
    return _tweet_id_from_response(status, raw)


OAUTH1_ENV = ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET")


def oauth1_configured() -> bool:
    return all(os.environ.get(name, "").strip() for name in OAUTH1_ENV)


def auth_mode() -> str:
    """'oauth2' when a token file is configured, else 'oauth1' if all four keys exist, else 'none'."""
    if oauth2_configured():
        return "oauth2"
    if oauth1_configured():
        return "oauth1"
    return "none"


def make_poster(transport: Transport | None = None):
    """Return a callable(text) -> tweet id using the preferred auth mode."""
    mode = auth_mode()
    if mode == "oauth2":
        store = OAuth2TokenStore.from_env(transport=transport)
        store.load()  # fail early, before any approval prompt, if the file is missing or bad

        def oauth2_poster(text: str, in_reply_to: str | None = None) -> str:
            return post_tweet_oauth2(text, store, transport=transport, in_reply_to=in_reply_to)

        return oauth2_poster
    credentials = credentials_from_env()

    def oauth1_poster(text: str, in_reply_to: str | None = None) -> str:
        return post_tweet(text, credentials, transport=transport, in_reply_to=in_reply_to)

    return oauth1_poster
