"""OAuth 2.0 user-context tokens for the X API.

X apps created on or after December 1, 2026 cannot use OAuth 1.0a. They sign in
with OAuth 2.0 (PKCE) instead. The sign-in writes a tokens file with the
access token, the refresh token, and the user it belongs to. This module reads
that file, refreshes the access token when it is close to expiring, and writes
the rotated tokens back atomically with mode 600.

Nothing here prints a token.
"""

from __future__ import annotations

import base64
import json
import os
import tempfile
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from grokwire.errors import ConfigError, SourceError
from grokwire.http import USER_AGENT, Transport, urllib_transport

TOKEN_URL = "https://api.x.com/2/oauth2/token"
DEFAULT_TOKEN_FILE = Path(".grokwire") / "x_tokens.json"
TOKEN_FILE_ENV = "X_OAUTH2_TOKEN_FILE"

# Refresh this many seconds before the access token actually expires.
REFRESH_MARGIN_SECONDS = 120


def token_file_from_env() -> Path:
    value = os.environ.get(TOKEN_FILE_ENV, "").strip()
    return Path(value).expanduser() if value else DEFAULT_TOKEN_FILE


def oauth2_configured() -> bool:
    """OAuth 2.0 is in use when a token file path is set or the default file exists."""
    if os.environ.get(TOKEN_FILE_ENV, "").strip():
        return True
    return DEFAULT_TOKEN_FILE.is_file()


@dataclass
class OAuth2Tokens:
    access_token: str
    refresh_token: str = ""
    expires_in: int | None = None
    obtained_at: int | None = None
    scope: str = ""
    username: str = ""
    user: dict | None = None
    extra: dict | None = None

    @classmethod
    def from_dict(cls, raw: object, source: str) -> "OAuth2Tokens":
        if not isinstance(raw, dict):
            raise ConfigError(f"{source} is not a JSON object of OAuth 2.0 tokens")
        access = str(raw.get("access_token") or "").strip()
        if not access:
            raise ConfigError(f"{source} has no access_token")
        user = raw.get("user") if isinstance(raw.get("user"), dict) else {}
        known = {
            "access_token",
            "refresh_token",
            "expires_in",
            "obtained_at",
            "scope",
            "user",
        }
        return cls(
            access_token=access,
            refresh_token=str(raw.get("refresh_token") or "").strip(),
            expires_in=_int_or_none(raw.get("expires_in")),
            obtained_at=_int_or_none(raw.get("obtained_at")),
            scope=str(raw.get("scope") or ""),
            username=str(user.get("username") or ""),
            user=dict(user) if user else None,
            extra={key: value for key, value in raw.items() if key not in known},
        )

    def to_dict(self) -> dict:
        data: dict = dict(self.extra or {})
        data["access_token"] = self.access_token
        if self.refresh_token:
            data["refresh_token"] = self.refresh_token
        if self.expires_in is not None:
            data["expires_in"] = self.expires_in
        if self.scope:
            data["scope"] = self.scope
        if self.obtained_at is not None:
            data["obtained_at"] = self.obtained_at
        if self.user:
            data["user"] = dict(self.user)
        return data

    def expires_at(self) -> int | None:
        if self.expires_in is None or self.obtained_at is None:
            return None
        return self.obtained_at + self.expires_in

    def needs_refresh(self, now: float, margin: int = REFRESH_MARGIN_SECONDS) -> bool:
        expires = self.expires_at()
        if expires is None:
            return False
        return now >= expires - margin


def _int_or_none(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(float(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def load_tokens(path: Path) -> OAuth2Tokens:
    if not path.is_file():
        raise ConfigError(
            f"OAuth 2.0 token file not found: {path}. Sign in to X first, "
            f"then run: grokwire auth import <tokens.json>"
        )
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"could not read OAuth 2.0 token file {path}: {type(exc).__name__}") from exc
    return OAuth2Tokens.from_dict(raw, str(path))


def write_private_json(path: Path, data: dict) -> None:
    """Write JSON atomically: temp file in the same directory, mode 600, then rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        try:
            os.fchmod(fd, 0o600)
        except (AttributeError, OSError):
            pass
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def save_tokens(path: Path, tokens: OAuth2Tokens) -> None:
    write_private_json(path, tokens.to_dict())


def import_tokens(source: Path, destination: Path) -> OAuth2Tokens:
    """Validate a tokens file and copy it to the configured location with mode 600."""
    tokens = load_tokens(source)
    if source.resolve() == destination.resolve():
        try:
            os.chmod(destination, 0o600)
        except OSError:
            pass
        return tokens
    save_tokens(destination, tokens)
    return tokens


def _basic_auth(client_id: str, client_secret: str) -> str:
    pair = f"{urllib.parse.quote(client_id, safe='')}:{urllib.parse.quote(client_secret, safe='')}"
    return "Basic " + base64.b64encode(pair.encode("utf-8")).decode("ascii")


def _error_detail(raw: bytes, *secrets: str) -> str:
    detail = raw.decode("utf-8", errors="replace")[:300]
    for secret in secrets:
        if secret:
            detail = detail.replace(secret, "[redacted]")
    return detail


def refresh_tokens(
    tokens: OAuth2Tokens,
    client_id: str,
    client_secret: str,
    transport: Transport | None = None,
    timeout: float = 30,
    now: float | None = None,
) -> OAuth2Tokens:
    if not tokens.refresh_token:
        raise ConfigError(
            "the OAuth 2.0 token file has no refresh_token. Sign in to X again with the offline.access scope."
        )
    if not client_id or not client_secret:
        raise ConfigError(
            "refreshing the OAuth 2.0 token needs X_CLIENT_ID and X_CLIENT_SECRET (the app's OAuth 2.0 Client ID and Secret)."
        )
    transport = transport or urllib_transport
    body = urllib.parse.urlencode(
        {"grant_type": "refresh_token", "refresh_token": tokens.refresh_token}
    ).encode("utf-8")
    try:
        status, raw = transport(
            "POST",
            TOKEN_URL,
            {
                "Authorization": _basic_auth(client_id, client_secret),
                "Content-Type": "application/x-www-form-urlencoded",
                "User-Agent": USER_AGENT,
            },
            body,
            timeout,
        )
    except SourceError as exc:
        raise ConfigError(f"could not reach X to refresh the OAuth 2.0 token: {exc}") from exc
    if status >= 400:
        detail = _error_detail(raw, tokens.refresh_token, tokens.access_token, client_secret)
        raise ConfigError(
            f"X OAuth 2.0 refresh returned {status}: {detail}. "
            "If the refresh token was revoked, sign in to X again and re-import the tokens file."
        )
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError("X OAuth 2.0 refresh response was not JSON") from exc
    if not isinstance(payload, dict) or not str(payload.get("access_token") or "").strip():
        raise ConfigError("X OAuth 2.0 refresh response did not include an access_token")
    refreshed = OAuth2Tokens(
        access_token=str(payload["access_token"]).strip(),
        # X rotates refresh tokens. Keep the old one only if none came back.
        refresh_token=str(payload.get("refresh_token") or "").strip() or tokens.refresh_token,
        expires_in=_int_or_none(payload.get("expires_in")),
        obtained_at=int(time.time() if now is None else now),
        scope=str(payload.get("scope") or tokens.scope),
        username=tokens.username,
        user=tokens.user,
        extra=tokens.extra,
    )
    return refreshed


class OAuth2TokenStore:
    """Loads the tokens file, refreshes when needed, and saves rotated tokens."""

    def __init__(
        self,
        path: Path,
        client_id: str = "",
        client_secret: str = "",
        transport: Transport | None = None,
        clock=time.time,
    ) -> None:
        self.path = Path(path)
        self.client_id = client_id
        self.client_secret = client_secret
        self.transport = transport
        self.clock = clock

    @classmethod
    def from_env(cls, transport: Transport | None = None) -> "OAuth2TokenStore":
        return cls(
            token_file_from_env(),
            client_id=os.environ.get("X_CLIENT_ID", "").strip(),
            client_secret=os.environ.get("X_CLIENT_SECRET", "").strip(),
            transport=transport,
        )

    def load(self) -> OAuth2Tokens:
        return load_tokens(self.path)

    def refresh(self, tokens: OAuth2Tokens) -> OAuth2Tokens:
        refreshed = refresh_tokens(
            tokens,
            self.client_id,
            self.client_secret,
            transport=self.transport,
            now=self.clock(),
        )
        save_tokens(self.path, refreshed)
        return refreshed

    def access_token(self) -> str:
        tokens = self.load()
        if tokens.needs_refresh(self.clock()):
            tokens = self.refresh(tokens)
        return tokens.access_token

    def force_refresh(self) -> str:
        return self.refresh(self.load()).access_token
