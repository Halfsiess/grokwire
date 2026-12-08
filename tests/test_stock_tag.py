import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from grokwire.breaking import stock_alert, story_from_alert
from grokwire.config import PostingConfig
from grokwire.models import StockSnapshot, Story
from grokwire.store import StateStore
from grokwire.textutil import check_post, weighted_length
from grokwire.xpost.stocktag import add_stock_tag, is_stock_story, stock_tag
from grokwire.xpost.workflow import draft_stories

WHEN = datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)
SNAPSHOT = StockSnapshot(price=412.35, previous_close=407.46, change=4.89, change_percent=1.2)
TAG = "$TSLA 412.35 (+1.2%)"


def story(headline: str, summary: str = "", **overrides) -> Story:
    raw = dict(
        headline=headline,
        summary=summary or headline,
        url="https://www.reuters.com/business/autos/story-2026-12-08/",
        source="Reuters",
        region="north_america",
        confidence="confirmed",
    )
    raw.update(overrides)
    return Story(**raw)


class Detection(unittest.TestCase):
    def test_stock_wording_is_detected(self):
        for headline in (
            "Tesla stock jumps 7% after robotaxi expansion",
            "TSLA shares fall 3% on delivery miss",
            "Wall Street analysts raise Tesla price targets",
            "Tesla Q3 earnings beat estimates",
            "Tesla reports quarterly results",
            "Shares of Tesla climb after earnings",
            "Tesla\u2019s market cap tops $1 trillion",
            "$TSLA hits record high",
        ):
            with self.subTest(headline=headline):
                self.assertTrue(is_stock_story(story(headline)))

    def test_non_stock_tesla_and_other_equity_are_not_detected(self):
        for headline in (
            "Tesla Assisted Driving gets partial approval in China, but it\u2019s still hands-on",
            "Tesla\u2019s Miami robotaxi zone crosses to Miami Beach",
            "Musk tells shareholders a useful, scaled Optimus is about a year out",
            "Musk says SpaceX shares could reach Trump Accounts within a week - CNBC",
            "Tesla and SpaceX end merger talks over valuation and other terms",
            "Tesla shares a new FSD video",
            "Falcon 9 launches 32 Eutelsat OneWeb satellites from California",
            "Tesla delivers record number of cars in Q3",
        ):
            with self.subTest(headline=headline):
                self.assertFalse(is_stock_story(story(headline)))

    def test_category_and_price_move_alert(self):
        self.assertTrue(is_stock_story(story("Something", category="tsla")))
        move = stock_alert(SNAPSHOT, "2026-12-08", threshold=1.0)
        self.assertIsNotNone(move)
        self.assertEqual(story_from_alert(move).category, "tsla")
        self.assertTrue(is_stock_story(story_from_alert(move)))


class TagFormat(unittest.TestCase):
    def test_tag_text(self):
        self.assertEqual(stock_tag(SNAPSHOT), TAG)
        down = StockSnapshot(price=1234.5, change_percent=-3.456)
        self.assertEqual(stock_tag(down), "$TSLA 1,234.50 (-3.5%)")
        no_change = StockSnapshot(price=400.0)
        self.assertEqual(stock_tag(no_change), "$TSLA 400.00")

    def test_missing_or_failed_snapshot_has_no_tag(self):
        self.assertIsNone(stock_tag(None))
        self.assertIsNone(stock_tag(StockSnapshot(error="market feed failed")))
        self.assertIsNone(stock_tag(StockSnapshot(price=400.0, error="stale")))


class Overflow(unittest.TestCase):
    url = "https://www.reuters.com/business/autos/tesla-stock-jumps-after-robotaxi-expansion-2026-12-08/"

    def test_appends_when_it_fits(self):
        text = f"Tesla stock jumps 7% after robotaxi expansion. via @Reuters {self.url}"
        out = add_stock_tag(text, TAG, self.url)
        self.assertEqual(out, f"{text} {TAG}")

    def test_overflow_shortens_lead_and_keeps_credit_and_link(self):
        text = f"Tesla stock jumps via @Reuters\n{self.url}"
        while weighted_length(text + " after robotaxi news") <= 276:
            text = "Tesla stock jumps" + " after robotaxi news" + text[len("Tesla stock jumps"):]
        self.assertLessEqual(weighted_length(text), 280)
        self.assertGreater(weighted_length(f"{text} {TAG}"), 280)
        out = add_stock_tag(text, TAG, self.url)
        self.assertTrue(out.endswith(f" via @Reuters\n{self.url} {TAG}"), out)
        self.assertLessEqual(weighted_length(out), 280)
        self.assertIn("\u2026", out)
        self.assertIsNone(check_post(out, self.url))
        self.assertTrue(out.startswith("Tesla stock jumps"))

    def test_impossible_omits_tag(self):
        # A very long credit leaves no room to shorten the lead enough for the tag.
        credit = "via X" + "Extremely Long Source Credit " * 8
        text = f"Tesla stock lead {credit}{self.url}"
        self.assertLessEqual(weighted_length(text), 280)
        self.assertGreater(weighted_length(f"{credit}{self.url} {TAG}"), 280)
        out = add_stock_tag(text, TAG, self.url)
        self.assertEqual(out, text)
        self.assertNotIn("$TSLA", out)

    def test_tag_not_duplicated(self):
        text = f"Tesla stock jumps. via @Reuters {self.url} {TAG}"
        self.assertEqual(add_stock_tag(text, TAG, self.url), text)


class Drafting(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = StateStore(Path(self.tmp.name))
        self.posting = PostingConfig()

    def tearDown(self):
        self.tmp.cleanup()

    def queued_texts(self) -> list[str]:
        return [item.text for item in self.store.load_queue()]

    def draft(self, stories, stock=None, mode="approve"):
        return draft_stories(
            stories,
            mode=mode,
            store=self.store,
            posting=self.posting,
            when=WHEN,
            stock=stock,
        )

    def test_stock_post_gets_tag_non_stock_does_not(self):
        stories = [
            story("Tesla stock jumps 7% after robotaxi expansion", url="https://www.reuters.com/a-stock/"),
            story("Tesla\u2019s Miami robotaxi zone crosses to Miami Beach", url="https://www.notateslaapp.com/b/"),
            story("Falcon 9 launches 32 satellites", url="https://spacenews.com/c/"),
        ]
        self.draft(stories, stock=SNAPSHOT)
        texts = self.queued_texts()
        self.assertEqual(len(texts), 3)
        tagged = [text for text in texts if TAG in text]
        self.assertEqual(len(tagged), 1)
        self.assertIn("Tesla stock jumps", tagged[0])

    def test_price_move_alert_gets_tag(self):
        move = stock_alert(SNAPSHOT, "2026-12-08", threshold=1.0)
        self.draft([story_from_alert(move)], stock=SNAPSHOT)
        texts = self.queued_texts()
        self.assertEqual(len(texts), 1)
        self.assertIn(TAG, texts[0])
        self.assertIn("via Yahoo Finance", texts[0])

    def test_missing_snapshot_means_no_tag(self):
        stories = [story("Tesla stock jumps 7% after robotaxi expansion")]
        self.draft(stories, stock=None)
        self.assertNotIn("$TSLA", self.queued_texts()[0])

    def test_failed_snapshot_means_no_tag(self):
        stories = [story("Tesla stock jumps 7% after robotaxi expansion")]
        self.draft(stories, stock=StockSnapshot(error="market feed returned HTTP 503"))
        self.assertNotIn("$TSLA", self.queued_texts()[0])

    def test_dry_run_message_includes_tag_for_stock_story(self):
        messages = self.draft([story("TSLA shares fall 3% on delivery miss")], stock=SNAPSHOT, mode="dry-run")
        self.assertTrue(any(TAG in message for message in messages))
        self.assertEqual(self.store.load_queue(), [])


class CliDraft(unittest.TestCase):
    def test_post_draft_uses_archived_brief_snapshot(self):
        import contextlib
        import io
        import os
        from unittest import mock

        from grokwire.cli import main

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            archive = state / "archive"
            archive.mkdir(parents=True)
            digest = {
                "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                "headline": "h",
                "sections": [
                    {
                        "id": "fsd",
                        "title": "FSD",
                        "stories": [
                            story("Tesla stock climbs 2% on earnings beat", url="https://www.reuters.com/s1/").to_dict(),
                            story("France backs Tesla assisted driving at EU meeting", url="https://www.reuters.com/s2/").to_dict(),
                        ],
                    }
                ],
                "watch": [],
                "stock": SNAPSHOT.to_dict(),
                "model": "m",
                "generated_at": "",
            }
            (archive / f"{digest['date']}.json").write_text(json.dumps(digest), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out), mock.patch("grokwire.cli.load_dotenv", lambda *a, **k: None):
                code = main(["--state-dir", str(state), "post", "draft", "--no-grok"])
            self.assertEqual(code, 0)
            queue = json.loads((state / "queue.json").read_text(encoding="utf-8"))
            items = queue if isinstance(queue, list) else queue.get("items", [])
            by_headline = {item["url"]: item["text"] for item in items}
            self.assertIn(TAG, by_headline["https://www.reuters.com/s1/"])
            self.assertNotIn("$TSLA", by_headline["https://www.reuters.com/s2/"])


if __name__ == "__main__":
    unittest.main()
