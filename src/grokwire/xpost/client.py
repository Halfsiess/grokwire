"""POST https://api.x.com/2/tweets with OAuth 1.0a user context."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass

from grokwire.errors import ConfigError, GrokError
from grokwire.http import USER_AGENT, Transport, urllib_transport
from grokwire.xpost.oauth import authorization_header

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


def post_tweet(
    text: str,
    credentials: XCredentials,
    transport: Transport | None = None,
    timeout: float = 30,
) -> str:
    transport = transport or urllib_transport
    body = json.dumps({"text": text}).encode("utf-8")
    header = authorization_header(
        method="POST",
        url=TWEET_URL,
        consumer_key=credentials.api_key,
        consumer_secret=credentials.api_secret,
        token=credentials.access_token,
        token_secret=credentials.access_secret,
    )
    status, raw = transport(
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
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        payload = {}
    if status >= 400 or not isinstance(payload, dict):
        detail = raw.decode("utf-8", errors="replace")[:300]
        raise GrokError(f"X API returned {status}: {detail}")
    data = payload.get("data") or {}
    tweet_id = data.get("id") if isinstance(data, dict) else None
    if not tweet_id:
        raise GrokError("X API response did not include a post id")
    return str(tweet_id)
