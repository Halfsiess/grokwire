import unittest
from datetime import datetime, timezone
from pathlib import Path

from grokwire.config import AppConfig, Channel, Feed, default_channels, load_config
from grokwire.sources import collect_sources
from grokwire.sources.youtube import credit_name, fetch_channel_feeds, parse_channel_feed
from grokwire.xpost.compose import credit_for_name

FEED = (Path(__file__).parent / "fixtures_youtube_feed.xml").read_bytes()
NOW = datetime(2026, 12, 8, 8, 0, tzinfo=timezone.utc)
WMC = Channel("Whole Mars Catalog", handle="WholeMars", channel_id="UC64s9c3fmDQ1as6nD83fKOA")


class YouTubeRss(unittest.TestCase):
    def test_keeps_recent_uploads_and_drops_raw_duplicates(self):
        dated = parse_channel_feed(FEED, WMC, now=NOW, max_age_hours=48, per_channel=5)
        titles = [item.title for _published, item in dated]
        self.assertEqual(
            titles,
            [
                "Tesla Self-Driving 15.0.3 First Impressions",
                "Tesla Self-Driving 15.0.3 takes me to Silverlake Trader Joe's",
                "Robotaxi reality check #shorts",
            ],
        )
        urls = [item.url for _published, item in dated]
        self.assertIn("https://www.youtube.com/watch?v=edit1", urls)
        self.assertNotIn("https://www.youtube.com/watch?v=raw1", urls)
        # Shorts are cited with the normal watch URL so dedupe matches.
        self.assertIn("https://www.youtube.com/watch?v=short1", urls)

    def test_per_channel_cap_keeps_newest(self):
        dated = parse_channel_feed(FEED, WMC, now=NOW, per_channel=1)
        self.assertEqual(len(dated), 1)
        self.assertEqual(dated[0][1].title, "Tesla Self-Driving 15.0.3 First Impressions")

    def test_creator_credit_and_creator_video_quality(self):
        _published, item = parse_channel_feed(FEED, WMC, now=NOW)[0]
        self.assertEqual(item.source, "Whole Mars Catalog on YouTube")
        self.assertEqual(credit_for_name(item.source), "via Whole Mars Catalog on YouTube")
        self.assertEqual(item.quality, "creator_video")
        self.assertEqual(item.origin, "youtube")
        self.assertEqual(item.published, "2026-12-08")

    def test_official_channel_keeps_plain_credit_and_is_confirmed(self):
        tesla = Channel("Tesla", handle="tesla", channel_id="UC5WjFrtBdufl6CZojX3D8dQ", official=True)
        self.assertEqual(credit_name(tesla), "Tesla")
        _published, item = parse_channel_feed(FEED, tesla, now=NOW)[0]
        self.assertEqual(item.quality, "confirmed")

    def test_fetch_uses_rss_without_key_and_isolates_failures(self):
        calls = []

        def transport(method, url, headers, body, timeout):
            calls.append(url)
            if "BAD" in url:
                return 404, b""
            return 200, FEED

        channels = [WMC, Channel("Broken", channel_id="UCBAD"), Channel("Handle only", handle="x")]
        items, notes = fetch_channel_feeds(channels, transport, now=NOW, max_total=10)
        self.assertTrue(all("feeds/videos.xml?channel_id=" in url for url in calls))
        self.assertEqual(len(calls), 2)
        self.assertTrue(items)
        self.assertTrue(any("Broken" in note and "404" in note for note in notes))
        self.assertTrue(any("Handle only" in note and "no channel_id" in note for note in notes))

    def test_total_cap_across_channels(self):
        def transport(method, url, headers, body, timeout):
            return 200, FEED

        channels = [Channel(f"C{i}", channel_id=f"UC{i}") for i in range(4)]
        items, notes = fetch_channel_feeds(channels, transport, now=NOW, per_channel=2, max_total=3)
        self.assertEqual(len(items), 3)
        self.assertTrue(any("newest of" in note for note in notes))

    def test_collect_sources_falls_back_to_rss_and_interleaves(self):
        rss = b"""<?xml version="1.0"?><rss version="2.0"><channel><item>
          <title>Giga Shanghai exports rise</title><link>https://www.scmp.com/a</link>
          </item></channel></rss>"""

        def transport(method, url, headers, body, timeout):
            if "feeds/videos.xml" in url:
                return 200, FEED
            return 200, rss

        config = AppConfig(
            feeds=[Feed("SCMP", "https://www.scmp.com/rss", "china", "en")],
            channels=[WMC],
        )
        items, notes = collect_sources(config, transport, youtube_key="")
        self.assertEqual(items[0].origin, "youtube")
        self.assertEqual(items[1].origin, "rss")
        self.assertFalse(any("YOUTUBE_API_KEY" in note for note in notes))

    def test_default_channels_have_ids_and_keep_tesla_spacex(self):
        channels = default_channels()
        names = [channel.name for channel in channels]
        self.assertEqual(names[:2], ["Tesla", "SpaceX"])
        self.assertTrue(all(channel.channel_id.startswith("UC") for channel in channels))
        self.assertEqual(len({channel.channel_id for channel in channels}), len(channels))
        for name in ("Dirty Tesla", "Out of Spec Reviews", "Out of Spec BITS", "Farzad"):
            self.assertIn(name, names)

    def test_youtube_settings_load_from_config(self):
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "c.json"
            path.write_text(json.dumps({"youtube": {"max_age_hours": 24, "per_channel": 1, "max_total": 4}}))
            config = load_config(path)
        self.assertEqual(config.youtube_max_age_hours, 24)
        self.assertEqual(config.youtube_per_channel, 1)
        self.assertEqual(config.youtube_max_total, 4)


if __name__ == "__main__":
    unittest.main()
