import http.client
import json
import unittest
from unittest.mock import MagicMock, patch
from xml.etree import ElementTree

from grokwire.config import AppConfig, Feed
from grokwire.errors import SourceError
from grokwire.http import urllib_transport
from grokwire.quality import quality_for
from grokwire.sources import AVAILABLE, collect_sources
from grokwire.sources.reddit import parse_listing
from grokwire.sources.rss import parse_feed
from grokwire.sources.youtube import parse_search
from grokwire.config import Channel
from grokwire.stock import fetch_stock, parse_yahoo_chart, trend_from_closes


RSS = b"""<?xml version="1.0"?>
<rss version="2.0"><channel>
<item>
  <title>Giga Shanghai exports rise</title>
  <link>https://www.scmp.com/shanghai?utm_source=rss</link>
  <pubDate>Sun, 06 Dec 2026 12:00:00 GMT</pubDate>
  <description>Exports &lt;b&gt;rose&lt;/b&gt;.</description>
</item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<entry>
  <title>Berliner Werk erweitert</title>
  <link href="https://www.heise.de/berlin"/>
  <updated>2026-12-06T08:00:00Z</updated>
  <summary>Kurzmeldung.</summary>
</entry>
</feed>"""


class Stock(unittest.TestCase):
    def test_parses_a_chart_and_a_failure(self):
        snapshot = parse_yahoo_chart(
            {
                "chart": {
                    "result": [
                        {
                            "meta": {
                                "symbol": "TSLA",
                                "regularMarketPrice": 430.12,
                                "chartPreviousClose": 421.55,
                                "currency": "USD",
                                "regularMarketTime": 1765065600,
                            },
                            "indicators": {"quote": [{"close": [400, 410, 421.55, 430.12]}]},
                        }
                    ]
                }
            }
        )
        self.assertTrue(snapshot.ok)
        self.assertAlmostEqual(snapshot.change, 8.57, places=2)
        self.assertEqual(snapshot.trend, "up")
        self.assertIn("finance.yahoo.com", snapshot.source_url)
        empty = parse_yahoo_chart({"chart": {"result": None, "error": {"description": "nope"}}})
        self.assertFalse(empty.ok)
        self.assertIn("nope", empty.error)

    def test_trend(self):
        self.assertEqual(trend_from_closes([10, 10, 10]), "flat")
        self.assertEqual(trend_from_closes([10, 9]), "down")
        self.assertEqual(trend_from_closes([]), "unknown")

    def test_fetch_failure_is_a_snapshot_not_a_crash(self):
        def boom(*_args):
            raise TimeoutError("slow")

        snapshot = fetch_stock(boom)
        self.assertFalse(snapshot.ok)
        self.assertIn("slow", snapshot.error)


class Sources(unittest.TestCase):
    def test_only_the_allowed_modules_exist(self):
        self.assertEqual(set(AVAILABLE), {"rss", "reddit", "youtube"})

    def test_rss_and_atom_keep_region_language_and_link(self):
        english = parse_feed(RSS, Feed("SCMP", "https://www.scmp.com/rss/91/feed", "china", "en"))
        self.assertEqual(english[0].region, "china")
        self.assertEqual(english[0].language, "en")
        self.assertEqual(english[0].original_title, "")
        self.assertIn("scmp.com/shanghai", english[0].url)
        self.assertNotIn("<b>", english[0].summary)
        self.assertEqual(english[0].quality, "confirmed")
        german = parse_feed(ATOM, Feed("Heise", "https://www.heise.de/rss/heise-atom.xml", "europe", "de"))
        self.assertEqual(german[0].language, "de")
        self.assertEqual(german[0].original_title, "Berliner Werk erweitert")
        self.assertEqual(german[0].region, "europe")
        self.assertEqual(german[0].url, "https://www.heise.de/berlin")

    def test_reddit_is_a_rumor_and_skips_stickies(self):
        payload = {
            "data": {
                "children": [
                    {"data": {"stickied": True, "title": "Read me", "permalink": "/r/teslamotors/x", "is_self": True}},
                    {
                        "data": {
                            "title": "FSD in Shanghai this week",
                            "permalink": "/r/teslamotors/comments/abc/fsd/",
                            "is_self": True,
                            "selftext": "rumor",
                            "author": "someone",
                            "created_utc": 1765000000,
                        }
                    },
                ]
            }
        }
        items = parse_listing(payload, "teslamotors")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].quality, "rumor")
        self.assertEqual(items[0].source, "r/teslamotors")
        self.assertTrue(items[0].url.startswith("https://www.reddit.com/"))
        self.assertEqual(items[0].region, "china")

    def test_youtube_official_channel_is_confirmed(self):
        payload = {
            "items": [
                {
                    "id": {"videoId": "abc123"},
                    "snippet": {
                        "title": "Starship flight test",
                        "description": "A launch.",
                        "publishedAt": "2026-12-06T00:00:00Z",
                        "channelTitle": "SpaceX",
                    },
                }
            ]
        }
        items = parse_search(payload, Channel("SpaceX", handle="spacex", official=True))
        self.assertEqual(items[0].url, "https://www.youtube.com/watch?v=abc123")
        self.assertEqual(items[0].quality, "confirmed")
        unofficial = parse_search(payload, Channel("Fan", handle="fan", official=False))
        self.assertEqual(unofficial[0].quality, "creator_video")

    def test_collect_isolates_a_bad_feed_and_skips_youtube_without_a_key(self):
        config = AppConfig(
            feeds=[
                Feed("Good", "https://feeds.example/good", "europe", "en"),
                Feed("Bad", "https://feeds.example/bad", "china", "zh"),
            ],
            subreddits=[],
            channels=[Channel("Tesla", handle="tesla", official=True)],
        )

        def transport(method, url, headers, body, timeout):
            if url.endswith("/bad"):
                return 500, b"no"
            return 200, RSS

        items, notes = collect_sources(config, transport, youtube_key="")
        self.assertEqual(len(items), 1)
        self.assertTrue(any("Bad" in note for note in notes))
        self.assertTrue(any("YOUTUBE_API_KEY" in note for note in notes))

    def test_quality_overrides_social_guesses(self):
        self.assertEqual(quality_for("https://www.reddit.com/r/teslamotors/x", "reddit"), "rumor")
        self.assertEqual(quality_for("https://x.com/elonmusk/status/1", "grok"), "confirmed")
        self.assertEqual(quality_for("https://x.com/randomperson/status/2", "grok"), "rumor")
        self.assertEqual(quality_for("https://www.cpuc.ca.gov/hearing", "rss"), "confirmed")
        self.assertEqual(quality_for("https://news.google.com/rss/articles/abc", "rss"), "rumor")


class XmlSanity(unittest.TestCase):
    def test_atom_bytes_are_xml(self):
        ElementTree.fromstring(ATOM)
        json.dumps({"ok": True})


if __name__ == "__main__":
    unittest.main()



class HttpTransport(unittest.TestCase):
    def test_retries_incomplete_read_then_succeeds(self):
        calls = {"n": 0}

        def urlopen(*_args, **_kwargs):
            calls["n"] += 1
            response = MagicMock()
            response.status = 200
            response.__enter__.return_value = response
            response.__exit__.return_value = False
            if calls["n"] == 1:
                response.read.side_effect = http.client.IncompleteRead(b"{" * 1, 157140)
            else:
                response.read.return_value = b'{"kind": "Listing", "data": {"children": []}}'
            return response

        with patch("grokwire.http.urllib.request.urlopen", side_effect=urlopen), patch(
            "grokwire.http.time.sleep"
        ):
            status, body = urllib_transport(
                "GET",
                "https://www.reddit.com/r/teslamotors/new.json?limit=15&raw_json=1",
                {"User-Agent": "test"},
                None,
                12,
            )
        self.assertEqual(calls["n"], 2)
        self.assertEqual(status, 200)
        self.assertIn(b"Listing", body)

    def test_incomplete_read_after_retries_is_a_source_error(self):
        def urlopen(*_args, **_kwargs):
            response = MagicMock()
            response.status = 200
            response.__enter__.return_value = response
            response.__exit__.return_value = False
            response.read.side_effect = http.client.IncompleteRead(b"partial", 157140)
            return response

        with patch("grokwire.http.urllib.request.urlopen", side_effect=urlopen), patch(
            "grokwire.http.time.sleep"
        ):
            with self.assertRaises(SourceError) as ctx:
                urllib_transport("GET", "https://www.reddit.com/r/teslamotors/new.json", {}, None, 12)
        self.assertIn("IncompleteRead", str(ctx.exception))
