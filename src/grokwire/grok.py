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
) -> dict:
    body: dict = {
        "model": model,
        "input": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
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
            if kind == "output_text" and isinstance(node.get("text"), str):
                texts.append(node["text"])
            listed = node.get("citations")
            if isinstance(listed, list):
                for entry in listed:
                    take_citation(entry)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(payload.get("output"))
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


def json_from_model_text(text: str) -> dict:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1]
        if cleaned.endswith("```"):
            cleaned = cleaned[: cleaned.rfind("```")]
        cleaned = cleaned.strip()
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end <= start:
            raise GrokParseError("model did not return JSON")
        try:
            value = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError as exc:
            raise GrokParseError("model did not return JSON") from exc
    if not isinstance(value, dict):
        raise GrokParseError("model JSON was not an object")
    return value


class GrokClient:
    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        base_url: str = DEFAULT_BASE,
        transport: Transport | None = None,
        timeout: float = 180,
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
        status, payload, raw = self._post(build_request(self.model, system, user, schema, name, tools))
        if status >= 400:
            narrowed = tools_after_error(raw, list(tools or []))
            if narrowed is not None:
                status, payload, raw = self._post(
                    build_request(self.model, system, user, schema, name, narrowed)
                )
        if status >= 400:
            raise GrokError(f"xAI API returned {status}: {raw[:500]}")
        if not isinstance(payload, dict):
            raise GrokParseError("xAI API returned a non-object response")
        text, citations = extract_output(payload)
        if not text:
            raise GrokParseError("xAI API returned no output text")
        return json_from_model_text(text), citations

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
