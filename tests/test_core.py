import json
import unittest
from datetime import datetime, timezone

from grokwire.config import default_feeds
from grokwire.digest import build_digest, degraded_digest, digest_from_fixture
from grokwire.errors import GrokError, GrokParseError
from grokwire.grok import (
    DEFAULT_TIMEOUT,
    GrokClient,
    build_request,
    default_tools,
    extract_output,
    json_from_model_text,
    tools_after_error,
)
from grokwire.mix import mix_by_region
from grokwire.models import SECTION_IDS, SourceItem, StockSnapshot
from grokwire.prompts import DIGEST_SYSTEM, digest_user_message
from grokwire.regions import infer_region
from grokwire.schema import DIGEST_SCHEMA
from grokwire.urls import normalize_url, titles_similar, valid_url
from grokwire.validate import apply_grounding, clean_story, parse_digest_body


ROOT_PHRASES = (
    "China",
    "Europe",
    "Middle East",
    "Asia-Pacific",
    "Giga Shanghai",
    "Giga Berlin",
    "Starlink",
    "robotaxi",
    "translate",
    "original",
)


def story(url="https://www.reuters.com/world/sample", **overrides):
    raw = {
        "headline": "A sourced headline",
        "summary": "A sourced summary.",
        "url": url,
        "source": "Reuters",
        "published": "2026-12-06",
        "confidence": "confirmed",
        "region": "europe",
        "original_language": "en",
        "original_title": "",
    }
    raw.update(overrides)
    return raw


class RegionsAndPrompts(unittest.TestCase):
    def test_prompt_is_explicitly_global(self):
        for phrase in ROOT_PHRASES:
            self.assertIn(phrase, DIGEST_SYSTEM)
        self.assertIn("FSD", DIGEST_SYSTEM)
        user = digest_user_message(
            "2026-12-06",
            [
                SourceItem(
                    title="上海超级工厂出口",
                    url="https://36kr.com/p/1",
                    source="36Kr",
                    origin="rss",
                    region="china",
                    language="zh",
                )
            ],
        )
        self.assertIn("Shanghai", user)
        self.assertIn("36kr.com", user)
        self.assertIn("Translate", user)

    def test_schema_requires_region_and_original_title(self):
        required = DIGEST_SCHEMA["properties"]["sections"]["items"]["properties"]["stories"]["items"]["required"]
        self.assertIn("region", required)
        self.assertIn("original_title", required)
        self.assertIn("original_language", required)
        regions = DIGEST_SCHEMA["properties"]["sections"]["items"]["properties"]["stories"]["items"]["properties"]["region"]["enum"]
        for region in ("china", "europe", "middle_east", "asia_pacific"):
            self.assertIn(region, regions)

    def test_default_feeds_cover_the_world_and_other_languages(self):
        feeds = default_feeds()
        regions = {feed.region for feed in feeds}
        for region in ("north_america", "china", "europe", "middle_east", "asia_pacific"):
            self.assertIn(region, regions)
        languages = {feed.language for feed in feeds}
        self.assertIn("en", languages)
        self.assertTrue(any(language != "en" for language in languages))
        self.assertTrue(any(feed.language == "zh" for feed in feeds))
        self.assertTrue(any(feed.language == "de" for feed in feeds))

    def test_region_inference(self):
        self.assertEqual(infer_region("Giga Shanghai exports", default="north_america"), "china")
        self.assertEqual(infer_region("Giga Berlin hiring", default="north_america"), "europe")
        self.assertEqual(infer_region("Starlink gets a UAE license", default="north_america"), "middle_east")
        self.assertEqual(infer_region("FSD approval in Japan", default="north_america"), "asia_pacific")
        self.assertEqual(infer_region("Tesla earnings next week", default="north_america"), "north_america")
        self.assertEqual(infer_region("Berlin and Shanghai both shipped cars"), "global")

    def test_mix_does_not_let_us_items_crowd_out_china(self):
        items = [
            SourceItem("US", f"https://electrek.co/{index}", "Electrek", "rss", "north_america", "en")
            for index in range(10)
        ]
        items.append(SourceItem("CN", "https://36kr.com/p/1", "36Kr", "rss", "china", "zh"))
        mixed = mix_by_region(items, limit=4)
        self.assertIn("china", {item.region for item in mixed})


class Validation(unittest.TestCase):
    def test_drops_missing_and_placeholder_links(self):
        kept, reason = clean_story(story(url=""))
        self.assertIsNone(kept)
        self.assertIn("source link", reason)
        kept, reason = clean_story(story(url="https://example.com/story"))
        self.assertIsNone(kept)
        self.assertFalse(valid_url("http://localhost/a"))
        self.assertTrue(valid_url("https://www.reuters.com/world/a"))

    def test_keeps_translation_fields_and_coerces_region(self):
        kept, reason = clean_story(
            story(
                url="https://36kr.com/p/1",
                source="36Kr",
                region="China",
                original_language="zh",
                original_title="上海超级工厂出口",
                headline="Shanghai exports, in English",
            )
        )
        self.assertIsNone(reason)
        self.assertEqual(kept.region, "china")
        self.assertEqual(kept.original_language, "zh")
        self.assertEqual(kept.original_title, "上海超级工厂出口")
        self.assertEqual(kept.url, "https://36kr.com/p/1")
        self.assertEqual(kept.source, "36Kr")

    def test_english_story_does_not_keep_an_original_title(self):
        kept, _reason = clean_story(story(original_title="should be cleared"))
        self.assertEqual(kept.original_title, "")

    def test_grounding_drops_uncited_stories_and_keeps_utm_variants(self):
        headline, sections, _watch, dropped, _notes = parse_digest_body(
            {
                "headline": "Day",
                "sections": [
                    {
                        "id": "fsd",
                        "title": "FSD",
                        "stories": [
                            story(url="https://www.reuters.com/world/fsd?utm_source=rss"),
                            story(url="https://example.com/nope", headline="Invented"),
                        ],
                    }
                ],
                "watch": ["A topic"],
            }
        )
        allowed = {normalize_url("https://reuters.com/world/fsd")}
        grounded, extra, ungrounded = apply_grounding(sections, allowed, require_match=True)
        self.assertFalse(ungrounded)
        urls = [item.url for item in grounded[0].stories]
        self.assertEqual(urls, ["https://www.reuters.com/world/fsd?utm_source=rss"])
        self.assertTrue(any("example.com" in line or "Invented" in line for line in dropped + extra))
        self.assertEqual(headline, "Day")
        self.assertEqual(len(grounded), len(SECTION_IDS))

    def test_missing_citations_are_flagged_instead_of_inventing_certainty(self):
        _headline, sections, _watch, _dropped, _notes = parse_digest_body(
            {"headline": "Day", "sections": [{"id": "fsd", "title": "FSD", "stories": [story()]}], "watch": ["x"]}
        )
        kept, _extra, ungrounded = apply_grounding(sections, set(), require_match=False)
        self.assertTrue(ungrounded)
        self.assertEqual(len(kept[0].stories), 1)

    def test_titles_and_urls_normalize(self):
        self.assertEqual(
            normalize_url("https://www.reuters.com/a/?utm_source=x"),
            normalize_url("https://reuters.com/a"),
        )
        self.assertEqual(
            normalize_url("https://twitter.com/spacex/status/1"),
            normalize_url("https://x.com/spacex/status/1"),
        )
        self.assertEqual(
            normalize_url("https://youtu.be/abc123"),
            "https://youtube.com/watch?v=abc123",
        )
        self.assertTrue(titles_similar("Tesla FSD v14 ships to customers", "Tesla FSD v14 ships to customers today"))
        self.assertFalse(titles_similar("Starship stacks on the pad", "Optimus hand demo at the lab"))


class GrokRequest(unittest.TestCase):
    def test_request_uses_responses_api_shape(self):
        tools = default_tools()
        body = build_request("grok-4.7", "system", "user", {"type": "object"}, "grokwire_digest", tools)
        self.assertEqual(body["model"], "grok-4.7")
        self.assertEqual(body["tools"], [{"type": "web_search"}, {"type": "x_search"}])
        self.assertTrue(body["text"]["format"]["strict"])
        self.assertEqual(body["text"]["format"]["name"], "grokwire_digest")
        self.assertEqual(body["reasoning"]["effort"], "low")
        self.assertNotIn("api_key", json.dumps(body))
        self.assertEqual(DEFAULT_TIMEOUT, 300)

    def test_x_search_can_be_dropped_after_a_rejection(self):
        tools = default_tools()
        narrowed = tools_after_error("unknown tool x_search", tools)
        self.assertEqual(narrowed, [{"type": "web_search"}])
        self.assertIsNone(tools_after_error("rate limit", tools))

    def test_extracts_json_and_citations(self):
        payload = {
            "citations": ["https://www.reuters.com/a"],
            "output": [
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": '{"headline": "Hi"}',
                            "annotations": [{"type": "url_citation", "url": "https://www.scmp.com/a?utm_source=x"}],
                        }
                    ],
                }
            ],
        }
        text, citations = extract_output(payload)
        self.assertEqual(json_from_model_text(text)["headline"], "Hi")
        self.assertIn("https://www.reuters.com/a", citations)
        self.assertIn("https://www.scmp.com/a?utm_source=x", citations)

    def test_fenced_json(self):
        self.assertEqual(json_from_model_text('```json\n{"a": 1}\n```')["a"], 1)

    def test_extracts_final_message_from_a_tool_payload(self):
        payload = {
            "status": "completed",
            "output": [
                {
                    "type": "reasoning",
                    "status": "completed",
                    "summary": [{"type": "summary_text", "text": "I will search, then return JSON."}],
                },
                {
                    "type": "web_search_call",
                    "status": "completed",
                    "action": {
                        "type": "search",
                        "query": "Tesla",
                        "sources": [{"type": "url", "url": "https://www.reuters.com/world/tesla"}],
                    },
                },
                {
                    "type": "message",
                    "role": "assistant",
                    "status": "completed",
                    "content": [
                        {
                            "type": "output_text",
                            "text": '{"headline": "Hi"}',
                            "annotations": [{"type": "url_citation", "url": "https://www.reuters.com/world/tesla"}],
                        }
                    ],
                },
            ],
        }
        text, citations = extract_output(payload)
        self.assertEqual(json_from_model_text(text)["headline"], "Hi")
        self.assertIn("https://www.reuters.com/world/tesla", citations)

    def test_extracts_only_the_last_assistant_message(self):
        payload = {
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": "searching for sources..."}],
                },
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": '{"headline": "Done"}'}],
                },
            ]
        }
        text, _citations = extract_output(payload)
        self.assertEqual(json_from_model_text(text)["headline"], "Done")

    def test_json_extraction_skips_preamble_and_an_earlier_object(self):
        blob = 'Note {"ignored": true} then the answer follows\n{"headline": "Keep me"}'
        self.assertEqual(json_from_model_text(blob)["headline"], "Keep me")

    def test_double_encoded_json_object(self):
        self.assertEqual(json_from_model_text('"{\\"headline\\": \\"Hi\\"}"')["headline"], "Hi")


class FakeTransportClient(unittest.TestCase):
    def _client(self, payload, status=200):
        raw = json.dumps(payload).encode("utf-8")

        def transport(method, url, headers, body, timeout):
            self.assertIn("/responses", url)
            self.assertTrue(headers.get("Authorization", "").startswith("Bearer "))
            sent = json.loads(body.decode("utf-8"))
            self.assertEqual(sent["reasoning"]["effort"], "low")
            return status, raw

        return GrokClient("test-key", transport=transport, timeout=30)

    def test_complete_parses_a_tool_response(self):
        payload = {
            "status": "completed",
            "output": [
                {"type": "reasoning", "summary": [{"type": "summary_text", "text": "planning"}]},
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": '{"headline": "Live"}'}],
                },
            ],
            "citations": ["https://www.reuters.com/a"],
        }
        parsed, citations = self._client(payload).complete("sys", "user", {"type": "object"}, "grokwire_digest", [])
        self.assertEqual(parsed["headline"], "Live")
        self.assertIn("https://www.reuters.com/a", citations)

    def test_incomplete_truncated_json_is_a_clear_parse_error(self):
        payload = {
            "status": "incomplete",
            "incomplete_details": {"reason": "max_time_limit"},
            "output": [
                {
                    "type": "message",
                    "status": "incomplete",
                    "content": [{"type": "output_text", "text": '{"headline": "Cut off", "sections": ['}],
                }
            ],
        }
        with self.assertRaises(GrokParseError) as ctx:
            self._client(payload).complete("sys", "user", {"type": "object"}, "grokwire_digest", [])
        self.assertIn("max_time_limit", str(ctx.exception))
        self.assertIn("did not return JSON", str(ctx.exception))


class FakeClient:
    def __init__(self, payload=None, citations=None, error=None):
        self.payload = payload or {
            "headline": "A quiet day",
            "sections": [
                {
                    "id": "fsd",
                    "title": "FSD",
                    "stories": [
                        story(url="https://www.reuters.com/world/fsd"),
                        story(url="https://not-in-citations.example.org/nope", headline="Hallucinated"),
                    ],
                }
            ],
            "watch": ["Watch the calendar"],
        }
        self.citations = citations if citations is not None else ["https://www.reuters.com/world/fsd"]
        self.error = error
        self.calls = []
        self.model = "grok-4.7"

    def complete(self, system, user, schema, name, tools):
        self.calls.append({"system": system, "user": user, "tools": tools, "name": name})
        if self.error:
            raise GrokError(self.error)
        return self.payload, self.citations


class Build(unittest.TestCase):
    def test_build_grounds_stories_and_sends_the_global_prompt(self):
        client = FakeClient()
        source = SourceItem(
            title="上海工厂",
            url="https://36kr.com/p/9",
            source="36Kr",
            origin="rss",
            region="china",
            language="zh",
            summary="出口",
        )
        digest = build_digest(
            config=None,
            client=client,
            source_items=[source],
            source_notes=[],
            stock=StockSnapshot(price=1, previous_close=1, change=0, change_percent=0, trend="flat"),
            moment=datetime(2026, 12, 6, tzinfo=timezone.utc),
        )
        self.assertIn("Giga Shanghai", client.calls[0]["system"])
        self.assertIn("36kr.com", client.calls[0]["user"])
        self.assertEqual(client.calls[0]["tools"][0]["type"], "web_search")
        urls = [item.url for item in digest.stories()]
        self.assertIn("https://www.reuters.com/world/fsd", urls)
        self.assertNotIn("https://not-in-citations.example.org/nope", urls)
        self.assertTrue(digest.live)
        self.assertEqual(digest.date, "2026-12-06")

    def test_search_off_keeps_only_supplied_sources(self):
        client = FakeClient(
            payload={
                "headline": "Feeds",
                "sections": [
                    {
                        "id": "fsd",
                        "title": "FSD",
                        "stories": [
                            story(url="https://electrek.co/fsd-note", source="Electrek"),
                            story(url="https://www.reuters.com/invented", headline="Not in the feed"),
                        ],
                    }
                ],
                "watch": ["Watch"],
            },
            citations=[],
        )
        source = SourceItem(
            "FSD note",
            "https://electrek.co/fsd-note",
            "Electrek",
            "rss",
            "north_america",
            "en",
            summary="A note",
        )
        digest = build_digest(
            config=None,
            client=client,
            source_items=[source],
            source_notes=[],
            stock=StockSnapshot(error="down"),
            search=False,
            moment=datetime(2026, 12, 6, tzinfo=timezone.utc),
        )
        self.assertEqual(client.calls[0]["tools"], [])
        urls = [item.url for item in digest.stories()]
        self.assertEqual(urls, ["https://electrek.co/fsd-note"])
        self.assertFalse(digest.live)

    def test_api_failure_degrades_to_fetched_items(self):
        item = SourceItem(
            title="Full Self-Driving update notes",
            url="https://www.tesla.com/support/fsd",
            source="Tesla",
            origin="rss",
            region="north_america",
            language="en",
            summary="Release notes.",
            quality="confirmed",
        )
        digest = degraded_digest([item], StockSnapshot(error="down"), "Grok was unavailable (timeout).")
        self.assertEqual(digest.sections[0].id, "fsd")
        self.assertEqual(digest.sections[0].stories[0].url, item.url)
        self.assertIn("Grok was unavailable", digest.notes[0])
        self.assertFalse(digest.live)

    def test_fixture_is_labeled_and_translated(self):
        from pathlib import Path

        path = Path(__file__).resolve().parents[1] / "examples" / "sample_bundle.json"
        digest = digest_from_fixture(str(path))
        self.assertIn("SAMPLE", digest.headline)
        self.assertFalse(digest.live)
        self.assertTrue(any("Illustrative fixture" in note for note in digest.notes))
        regions = {item.region for item in digest.stories()}
        for region in ("china", "europe", "middle_east", "north_america"):
            self.assertIn(region, regions)
        translated = [item for item in digest.stories() if item.original_language == "zh"]
        self.assertEqual(len(translated), 1)
        self.assertIn("36kr.com", translated[0].url)
        self.assertEqual(translated[0].original_title, "示例：上海超级工厂出口")
        self.assertEqual(translated[0].source, "36Kr")
        empty = [section for section in digest.sections if section.id == "x"]
        self.assertEqual(empty[0].stories, [])


if __name__ == "__main__":
    unittest.main()
