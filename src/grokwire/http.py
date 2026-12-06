"""A tiny HTTP helper. Tests pass their own transport and never touch the network."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Callable

from grokwire.errors import SourceError

USER_AGENT = "grokwire/0.1 (worldwide company digest)"

Transport = Callable[[str, str, dict, bytes | None, float], tuple[int, bytes]]


def urllib_transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except urllib.error.URLError as exc:
        raise SourceError(getattr(exc, "reason", exc)) from exc


def decode_json(body: bytes) -> dict:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SourceError(f"response was not JSON ({exc})") from exc
    if not isinstance(payload, dict):
        raise SourceError("response JSON was not an object")
    return payload
