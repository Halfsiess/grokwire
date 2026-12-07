"""A tiny HTTP helper. Tests pass their own transport and never touch the network."""

from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.request
from typing import Callable

from grokwire.errors import SourceError

USER_AGENT = "grokwire/0.1 (worldwide company digest)"

Transport = Callable[[str, str, dict, bytes | None, float], tuple[int, bytes]]

_INCOMPLETE_ATTEMPTS = 3
_INCOMPLETE_RETRY_SECONDS = 0.4


def _is_incomplete(exc: BaseException) -> http.client.IncompleteRead | None:
    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, http.client.IncompleteRead):
            return current
        current = current.__cause__ or current.__context__
    return None


def _read_body(response: object) -> bytes:
    read = getattr(response, "read", None)
    if not callable(read):
        return b""
    try:
        return read()
    except http.client.IncompleteRead:
        raise


def urllib_transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    last_incomplete: http.client.IncompleteRead | None = None
    for attempt in range(_INCOMPLETE_ATTEMPTS):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, _read_body(response)
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, _read_body(exc)
            except http.client.IncompleteRead as read_exc:
                return exc.code, read_exc.partial or b""
        except http.client.IncompleteRead as exc:
            last_incomplete = exc
        except urllib.error.URLError as exc:
            incomplete = _is_incomplete(exc) or _is_incomplete(getattr(exc, "reason", exc))
            if incomplete is None and not isinstance(getattr(exc, "reason", None), http.client.IncompleteRead):
                raise SourceError(getattr(exc, "reason", exc)) from exc
            last_incomplete = incomplete or getattr(exc, "reason", None)
            if not isinstance(last_incomplete, http.client.IncompleteRead):
                raise SourceError(getattr(exc, "reason", exc)) from exc
        if attempt + 1 < _INCOMPLETE_ATTEMPTS:
            time.sleep(_INCOMPLETE_RETRY_SECONDS * (attempt + 1))
    detail = last_incomplete or "incomplete response"
    raise SourceError(detail) from (last_incomplete if isinstance(last_incomplete, BaseException) else None)


def decode_json(body: bytes) -> dict:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SourceError(f"response was not JSON ({exc})") from exc
    if not isinstance(payload, dict):
        raise SourceError("response JSON was not an object")
    return payload
