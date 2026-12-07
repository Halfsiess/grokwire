"""xAI Responses API client.

The endpoint is the OpenAI-compatible base https://api.x.ai/v1. Live research
uses the server-side web_search and x_search tools, and the brief is forced
through a JSON schema so we can drop anything that is not a real link.
"""

from __future__ import annotations

import json

from grokwire.errors import ConfigError, GrokError, GrokParseError
from grokwire.http import USER_AGENT, Transport, urllib_transport

DEFAULT_MODEL = "grok-4.7"
DEFAULT_BASE = "https://api.x.ai/v1"
DEFAULT_TIMEOUT = 300
DEFAULT_REASONING_EFFORT = "low"
ALLOWED_REASONING_EFFORTS = ("low", "medium", "high", "xhigh")


def normalize_reasoning_effort(value: str | None) -> str:
    effort = (value or DEFAULT_REASONING_EFFORT).strip().lower()
    if effort not in ALLOWED_REASONING_EFFORTS:
        raise ConfigError(
            "XAI_REASONING_EFFORT must be one of: " + ", ".join(ALLOWED_REASONING_EFFORTS)
        )
    return effort


def default_tools(*, search: bool = True, x_search: bool = True) -> list[dict]:
    if not search:
        return []
    tools = [{"type": "web_search"}]
    if x_search:
        tools.append({"type": "x_search"})
    return tools


def build_request(
    model: str,
    system: str,
    user: str,
    schema: dict,
    name: str,
    tools: list[dict] | None,
    *,
    reasoning_effort: str = DEFAULT_REASONING_EFFORT,
) -> dict:
    body: dict = {
        "model": model,
        "input": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "reasoning": {"effort": normalize_reasoning_effort(reasoning_effort)},
        "text": {
            "format": {
                "type": "json_schema",
                "name": name,
                "strict": True,
                "schema": schema,
            }
        },
    }
    if tools:
        body["tools"] = tools
    return body


def tools_after_error(message: str, tools: list[dict]) -> list[dict] | None:
    """If the account rejects x_search, retry once with web search only."""
    if "x_search" not in (message or "").lower():
        return None
    if not any(tool.get("type") == "x_search" for tool in tools):
        return None
    narrowed = [tool for tool in tools if tool.get("type") != "x_search"]
    if not narrowed or len(narrowed) == len(tools):
        return None
    return narrowed


def _message_texts(message: dict) -> list[str]:
    texts: list[str] = []
    content = message.get("content")
    if isinstance(content, str) and content.strip():
        texts.append(content)
        return texts
    if not isinstance(content, list):
        return texts
    for part in content:
        if not isinstance(part, dict):
            continue
        if part.get("type") in {"output_text", "text"} and isinstance(part.get("text"), str):
            texts.append(part["text"])
    return texts


def _walk_output_texts(node: object) -> list[str]:
    found: list[str] = []
    if isinstance(node, dict):
        if node.get("type") in {"output_text", "text"} and isinstance(node.get("text"), str):
            found.append(node["text"])
        for value in node.values():
            found.extend(_walk_output_texts(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_walk_output_texts(value))
    return found


def extract_output(payload: dict) -> tuple[str, list[str]]:
    texts: list[str] = []
    citations: list[str] = []

    def take_citation(value: object) -> None:
        if isinstance(value, str) and value.startswith("http"):
            citations.append(value)
        elif isinstance(value, dict):
            url = value.get("url")
            if isinstance(url, str) and url.startswith("http"):
                citations.append(url)

    def walk(node: object) -> None:
        if isinstance(node, dict):
            kind = node.get("type")
            if kind in {"url_citation", "citation"}:
                take_citation(node)
            listed = node.get("citations")
            if isinstance(listed, list):
                for entry in listed:
                    take_citation(entry)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    output = payload.get("output")
    walk(output)
    if isinstance(output, list):
        messages = [item for item in output if isinstance(item, dict) and item.get("type") == "message"]
        if messages:
            texts = _message_texts(messages[-1])
    if not texts:
        texts = [part for part in _walk_output_texts(output) if part]
    top = payload.get("citations")
    if isinstance(top, list):
        for entry in top:
            take_citation(entry)
    if not texts and isinstance(payload.get("output_text"), str):
        texts.append(payload["output_text"])
    deduped: list[str] = []
    seen: set[str] = set()
    for url in citations:
        if url not in seen:
            seen.add(url)
            deduped.append(url)
    return "\n".join(texts).strip(), deduped


def _strip_fences(text: str) -> str:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1]
        if cleaned.endswith("```"):
            cleaned = cleaned[: cleaned.rfind("```")]
        cleaned = cleaned.strip()
    return cleaned


def _balanced_objects(text: str) -> list[str]:
    """Return complete top-level JSON objects, ignoring braces inside strings."""
    objects: list[str] = []
    start = -1
    depth = 0
    in_string = False
    escape = False
    for index, char in enumerate(text):
        if start == -1:
            if char == "{":
                start = index
                depth = 1
            continue
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0 and start != -1:
                objects.append(text[start : index + 1])
                start = -1
    return objects


def _loads_object(candidate: str) -> dict | None:
    try:
        value = json.loads(candidate)
    except json.JSONDecodeError:
        stripped = candidate.strip()
        brace = stripped.find("{")
        if brace == -1:
            return None
        try:
            value, _end = json.JSONDecoder().raw_decode(stripped[brace:])
        except json.JSONDecodeError:
            return None
    if isinstance(value, str):
        inner = value.strip()
        if inner.startswith("{") or inner.startswith("```"):
            return _loads_object(_strip_fences(inner))
        return None
    if isinstance(value, dict):
        return value
    return None


def json_from_model_text(text: str) -> dict:
    cleaned = _strip_fences(text)
    candidates: list[str] = [cleaned]
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        span = cleaned[start : end + 1]
        if span not in candidates:
            candidates.append(span)
    for block in _balanced_objects(cleaned):
        if block not in candidates:
            candidates.append(block)
    # Prefer the last complete object, which is usually the final structured answer.
    for candidate in reversed(candidates):
        value = _loads_object(candidate)
        if value is not None:
            return value
    raise GrokParseError("model did not return JSON")


def response_status_note(payload: dict) -> str | None:
    status = payload.get("status")
    if not status or status == "completed":
        return None
    details = payload.get("incomplete_details")
    reason = ""
    if isinstance(details, dict):
        reason = str(details.get("reason") or "").strip()
    if reason:
        return f"{status}: {reason}"
    return str(status)


class GrokClient:
    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        base_url: str = DEFAULT_BASE,
        transport: Transport | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        reasoning_effort: str = DEFAULT_REASONING_EFFORT,
    ) -> None:
        if not (api_key or "").strip():
            raise ConfigError(
                "XAI_API_KEY is not set. Add it to your environment or .env "
                "(see .env.example). Preview the layout with: "
                "grokwire digest --fixture examples/sample_bundle.json"
            )
        self.api_key = api_key.strip()
        self.model = model or DEFAULT_MODEL
        self.base_url = (base_url or DEFAULT_BASE).rstrip("/")
        self.transport = transport or urllib_transport
        self.timeout = timeout
        self.reasoning_effort = normalize_reasoning_effort(reasoning_effort)

    @property
    def endpoint(self) -> str:
        return f"{self.base_url}/responses"

    def complete(
        self,
        system: str,
        user: str,
        schema: dict,
        name: str,
        tools: list[dict] | None,
    ) -> tuple[dict, list[str]]:
        status, payload, raw = self._post(
            build_request(
                self.model,
                system,
                user,
                schema,
                name,
                tools,
                reasoning_effort=self.reasoning_effort,
            )
        )
        if status >= 400:
            narrowed = tools_after_error(raw, list(tools or []))
            if narrowed is not None:
                status, payload, raw = self._post(
                    build_request(
                        self.model,
                        system,
                        user,
                        schema,
                        name,
                        narrowed,
                        reasoning_effort=self.reasoning_effort,
                    )
                )
        if status >= 400:
            raise GrokError(f"xAI API returned {status}: {raw[:500]}")
        if not isinstance(payload, dict):
            raise GrokParseError("xAI API returned a non-object response")
        text, citations = extract_output(payload)
        note = response_status_note(payload)
        if not text:
            if note:
                raise GrokParseError(f"xAI API returned no output text ({note})")
            raise GrokParseError("xAI API returned no output text")
        try:
            parsed = json_from_model_text(text)
        except GrokParseError:
            if note:
                raise GrokParseError(f"model did not return JSON ({note})") from None
            raise
        return parsed, citations

    def _post(self, body: dict) -> tuple[int, dict, str]:
        data = json.dumps(body).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        }
        status, raw_bytes = self.transport("POST", self.endpoint, headers, data, self.timeout)
        text = raw_bytes.decode("utf-8", errors="replace")
        try:
            payload = json.loads(text) if text else {}
        except json.JSONDecodeError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        return status, payload, text[:500]
