import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from grokwire.config import AppConfig, Channel, PostingConfig
from grokwire.models import Story
from grokwire.sources.youtube import collect_creator_stories
from grokwire.store import StateStore
from grokwire.xpost.workflow import draft_stories

FEED = (Path(__file__).parent / "fixtures_youtube_feed.xml").read_bytes()
WHEN = datetime(2026, 12, 8, 8, 0, tzinfo=timezone.utc)


def story(headline: str, url: str, confidence: str, source: str = "Outlet") -> Story:
    return Story(
        headline=headline,
        summary=headline,
        url=url,
        source=source,
        region="north_america",
        confidence=confidence,
    )


class CreatorVideoDrafts(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.store = StateStore(Path(self.folder.name))
        self.posting = PostingConfig()

    def tearDown(self):
        self.folder.cleanup()

    def test_creator_video_is_queued_but_rumor_is_skipped(self):
        stories = [
            story("Forum says robotaxi paused", "https://www.reddit.com/r/teslamotors/comments/x/", "rumor"),
            story(
                "Tesla Self-Driving 15.0.3 First Impressions",
                "https://www.youtube.com/watch?v=new1",
                "creator_video",
                "Whole Mars Catalog on YouTube",
            ),
            story("Reuters story", "https://www.reuters.com/a", "confirmed"),
        ]
        messages = draft_stories(
            stories, mode="approve", store=self.store, posting=self.posting, when=WHEN, limit=10
        )
        queued = self.store.load_queue()
        self.assertEqual([item.url for item in queued], [
            "https://www.youtube.com/watch?v=new1",
            "https://www.reuters.com/a",
        ])
        self.assertTrue(all(item.status == "pending" for item in queued))
        creator = queued[0]
        self.assertEqual(creator.credit, "via Whole Mars Catalog on YouTube")
        self.assertIn("via Whole Mars Catalog on YouTube", creator.text)
        self.assertIn("https://www.youtube.com/watch?v=new1", creator.text)
        self.assertFalse(any("Forum says" in message for message in messages))

    def test_creator_video_is_deduped_against_the_queue(self):
        creator = story(
            "Tesla Self-Driving 15.0.3 First Impressions",
            "https://www.youtube.com/watch?v=new1",
            "creator_video",
            "Whole Mars Catalog on YouTube",
        )
        draft_stories([creator], mode="approve", store=self.store, posting=self.posting, when=WHEN)
        again = draft_stories([creator], mode="approve", store=self.store, posting=self.posting, when=WHEN)
        self.assertEqual(len(self.store.load_queue()), 1)
        self.assertTrue(any("already tracked" in message for message in again))

    def test_collect_creator_stories_skips_official_channels(self):
        calls = []

        def transport(method, url, headers, body, timeout):
            calls.append(url)
            return 200, FEED

        config = AppConfig(
            channels=[
                Channel("Tesla", handle="tesla", channel_id="UCtesla", official=True),
                Channel("Whole Mars Catalog", channel_id="UC64s9c3fmDQ1as6nD83fKOA"),
            ]
        )
        stories, notes = collect_creator_stories(config, transport, youtube_key="")
        self.assertEqual(len(calls), 1)
        self.assertIn("UC64s9c3fmDQ1as6nD83fKOA", calls[0])
        self.assertTrue(stories)
        self.assertTrue(all(item.confidence == "creator_video" for item in stories))
        self.assertTrue(all(item.source == "Whole Mars Catalog on YouTube" for item in stories))


if __name__ == "__main__":
    unittest.main()
