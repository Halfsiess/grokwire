"""OAuth 1.0a for the X API. JSON bodies are not part of the signature."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
import urllib.parse


def percent(value: str) -> str:
    return urllib.parse.quote(str(value), safe="-._~")


def sign(method: str, url: str, params: dict[str, str], consumer_secret: str, token_secret: str) -> str:
    pieces = [f"{percent(key)}={percent(params[key])}" for key in sorted(params)]
    parameter_string = "&".join(pieces)
    base = "&".join([method.upper(), percent(url), percent(parameter_string)])
    key = f"{percent(consumer_secret)}&{percent(token_secret)}"
    digest = hmac.new(key.encode("utf-8"), base.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode("ascii")


def authorization_header(
    *,
    method: str,
    url: str,
    consumer_key: str,
    consumer_secret: str,
    token: str,
    token_secret: str,
    extra_params: dict[str, str] | None = None,
    nonce: str | None = None,
    timestamp: str | None = None,
) -> str:
    oauth = {
        "oauth_consumer_key": consumer_key,
        "oauth_nonce": nonce or secrets.token_hex(16),
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": timestamp or str(int(time.time())),
        "oauth_token": token,
        "oauth_version": "1.0",
    }
    signed = dict(oauth)
    if extra_params:
        signed.update(extra_params)
    oauth["oauth_signature"] = sign(method, url, signed, consumer_secret, token_secret)
    order = (
        "oauth_consumer_key",
        "oauth_nonce",
        "oauth_signature",
        "oauth_signature_method",
        "oauth_timestamp",
        "oauth_token",
        "oauth_version",
    )
    rendered = ", ".join(f'{name}="{percent(oauth[name])}"' for name in order)
    return "OAuth " + rendered
