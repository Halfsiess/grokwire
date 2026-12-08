"""News posts must carry "via <source> <url>"; replies are exempt; `post manual` checks the same."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from grokwire.config import PostingConfig
from grokwire.store import QueueItem, StateStore
from grokwire.textutil import check_post, weighted_length
from grokwire.xpost.replies import check_reply
from grokwire.xpost.workflow import approve_item, manual_identity, post_manual

SOURCE = "https://x.com/teslaownersSV/status/2130221231169540222"
NO_CREDIT_POST = (
    "X names 7 official livestream partners: Streamlabs, StreamElements, Restream, "
    "Riverside, Meld Studio, XSplit and Fossabot.\n\n"
    "Creators can go live on X straight from those apps, with X chat and moderation built in."
)
CREDITED_POST = NO_CREDIT_POST + f" via @teslaownersSV {SOURCE}"
MISSING = "missing source credit (expected 'via <source> <url>')"


class FakePoster:
    def __init__(self):
        self.calls: list[str] = []

    def __call__(self, text: str, in_reply_to: str | None = None) -> str:
        self.calls.append(text)
        return str(9000 + len(self.calls))


class SourceCreditRule(unittest.TestCase):
    def test_tonights_post_without_a_source_is_blocked(self):
        self.assertEqual(check_post(NO_CREDIT_POST, SOURCE), MISSING)

    def test_via_with_no_source_name_is_blocked(self):
        self.assertEqual(check_post(f"News via {SOURCE}", SOURCE), MISSING)
        self.assertEqual(check_post(f"News via - {SOURCE}", SOURCE), MISSING)
        self.assertEqual(check_post(f"News via\n{SOURCE}", SOURCE), MISSING)

    def test_via_glued_to_the_url_is_blocked(self):
        self.assertEqual(check_post(f"News via{SOURCE}", SOURCE), MISSING)

    def test_credited_posts_pass(self):
        self.assertIsNone(check_post(CREDITED_POST, SOURCE))
        for credit in ("via Space.com", "via Not a Tesla App", "via Dirty Tesla on YouTube", "via r/teslamotors"):
            with self.subTest(credit=credit):
                self.assertIsNone(check_post(f"Headline. {credit} {SOURCE}", SOURCE))

    def test_credit_without_any_link_is_blocked(self):
        self.assertEqual(check_post("Headline via Space.com", SOURCE), "source link is missing")

    def test_swapped_link_is_still_blocked(self):
        self.assertIn("original source link", check_post("Headline via Space.com https://example.org/other", SOURCE))

    def test_replies_are_exempt(self):
        reply = (
            "Per SpaceX, this Super Heavy is shipping without its 33 Raptor 3 engines. "
            "Propellant loading at LC-39A comes first."
        )
        self.assertIsNone(check_reply(reply))


class ApproveBlocksMissingCredit(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.store = StateStore(Path(self.directory.name))
        self.poster = FakePoster()

    def tearDown(self):
        self.directory.cleanup()

    def queue(self, text: str, kind: str = "story", **extra) -> QueueItem:
        item = QueueItem(
            id="abc123",
            status="pending",
            text=text,
            url=SOURCE if kind == "story" else "",
            credit="",
            headline="Livestream partners",
            region="global",
            created_at="2026-12-08T09:00:00Z",
            kind=kind,
            **extra,
        )
        self.store.save_queue([item])
        return item

    def approve(self, edited: str) -> str:
        return approve_item(
            self.store,
            "abc123",
            lambda current: edited,
            self.poster,
            PostingConfig(),
            confirm=lambda text: True,
        )

    def test_text_edit_that_drops_the_credit_does_not_post(self):
        self.queue(CREDITED_POST)
        result = self.approve(NO_CREDIT_POST + f" {SOURCE}")
        self.assertEqual(result, f"not posted: {MISSING}")
        self.assertEqual(self.poster.calls, [])
        self.assertEqual(self.store.load_queue()[0].status, "pending")
        self.assertEqual(self.store.load_posted(), [])

    def test_credited_edit_posts(self):
        self.queue(CREDITED_POST)
        result = self.approve(CREDITED_POST)
        self.assertTrue(result.startswith("posted"), result)
        self.assertEqual(self.poster.calls, [CREDITED_POST])

    def test_reply_without_credit_still_posts(self):
        reply = "Propellant loading at LC-39A comes first; engines are installed in Florida before the static fire."
        self.queue(reply, kind="reply", in_reply_to="123", api_replyable=True)
        result = self.approve(reply)
        self.assertTrue(result.startswith("posted"), result)


class ManualPost(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.store = StateStore(Path(self.directory.name))
        self.poster = FakePoster()
        self.when = datetime(2026, 12, 8, 9, 33, tzinfo=timezone.utc)

    def tearDown(self):
        self.directory.cleanup()

    def run_manual(self, text: str, yes: bool) -> str:
        return post_manual(text, SOURCE, self.poster, self.store, PostingConfig(), yes=yes, when=self.when)

    def test_without_yes_nothing_is_sent(self):
        result = self.run_manual(CREDITED_POST, yes=False)
        self.assertTrue(result.startswith("not posted"), result)
        self.assertEqual(self.poster.calls, [])
        self.assertEqual(self.store.load_posted(), [])

    def test_missing_credit_blocks_even_with_yes(self):
        result = self.run_manual(NO_CREDIT_POST + f" {SOURCE}", yes=True)
        self.assertEqual(result, f"not posted: {MISSING}")
        self.assertEqual(self.poster.calls, [])

    def test_over_280_blocks(self):
        long_text = ("word " * 70) + f"via @teslaownersSV {SOURCE}"
        self.assertGreater(weighted_length(long_text), 280)
        self.assertIn("280-character limit", self.run_manual(long_text, yes=True))
        self.assertEqual(self.poster.calls, [])

    def test_yes_posts_and_records_manual_identity(self):
        result = self.run_manual(CREDITED_POST, yes=True)
        self.assertTrue(result.startswith("posted"), result)
        posted = self.store.load_posted()
        self.assertEqual(len(posted), 1)
        self.assertTrue(posted[0]["identity"].startswith("manual:x-names-7-official"), posted[0]["identity"])
        self.assertTrue(posted[0]["identity"].endswith("-20261208T093300Z"))
        self.assertEqual(posted[0]["url"], SOURCE)
        self.assertEqual(posted[0]["text"], CREDITED_POST)

    def test_identity_falls_back_to_timestamp(self):
        self.assertEqual(manual_identity("...", self.when), "manual:20261208T093300Z")


class ManualCli(unittest.TestCase):
    def run_cli(self, argv):
        from grokwire.cli import main

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue() + err.getvalue()

    def test_cli_without_yes_prints_text_and_refuses(self):
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch("grokwire.cli.make_poster", side_effect=AssertionError("must not build a poster")):
                code, output = self.run_cli(
                    ["--state-dir", directory, "post", "manual", "--text", CREDITED_POST, "--source-url", SOURCE]
                )
            self.assertEqual(code, 1)
            self.assertIn("via @teslaownersSV", output)
            self.assertIn("not posted: pass --yes", output)
            self.assertFalse((Path(directory) / "posted.json").exists())

    def test_cli_blocks_missing_credit_with_yes(self):
        with tempfile.TemporaryDirectory() as directory:
            poster = FakePoster()
            with mock.patch("grokwire.cli.make_poster", return_value=poster):
                code, output = self.run_cli(
                    [
                        "--state-dir",
                        directory,
                        "post",
                        "manual",
                        "--text",
                        NO_CREDIT_POST + f" {SOURCE}",
                        "--source-url",
                        SOURCE,
                        "--yes",
                    ]
                )
            self.assertEqual(code, 1)
            self.assertIn(MISSING, output)
            self.assertEqual(poster.calls, [])

    def test_cli_with_yes_posts_through_make_poster(self):
        with tempfile.TemporaryDirectory() as directory:
            poster = FakePoster()
            with mock.patch("grokwire.cli.make_poster", return_value=poster):
                code, output = self.run_cli(
                    ["--state-dir", directory, "post", "manual", "--text", CREDITED_POST, "--source-url", SOURCE, "--yes"]
                )
            self.assertEqual(code, 0, output)
            self.assertEqual(poster.calls, [CREDITED_POST])
            posted = json.loads((Path(directory) / "posted.json").read_text(encoding="utf-8"))
            records = posted if isinstance(posted, list) else posted.get("posts")
            self.assertTrue(records[0]["identity"].startswith("manual:"))


if __name__ == "__main__":
    unittest.main()
