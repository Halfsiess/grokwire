"""AI pre-check tests. Everything is offline: the xAI SDK client is a fake."""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))

from test_growth import GOOD, LONG, NOW, FakeClient, FakeReader, post  # noqa: E402

from grokwire import ai  # noqa: E402
from grokwire.cli import main  # noqa: E402
from grokwire.config import AiReviewConfig, AppConfig, PostingConfig, default_config, load_config  # noqa: E402
from grokwire.models import Story  # noqa: E402
from grokwire.store import QueueItem, StateStore  # noqa: E402
from grokwire.xpost import replies  # noqa: E402
from grokwire.xpost.workflow import draft_stories, format_queue  # noqa: E402

SECRET = "xai-test-secret-1234567890"
WHEN = datetime(2026, 12, 9, 3, 0, tzinfo=timezone.utc)


def verdict(**overrides):
    base = dict(
        verdict="ok",
        duplicate=False,
        duplicate_of="",
        blocked_brand=False,
        off_topic=False,
        unsupported_claims=[],
        reason="Fine.",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


class FakeChat:
    def __init__(self, owner):
        self.owner = owner

    def append(self, message):
        self.owner.messages.append(message)

    def parse(self, shape):
        if self.owner.error:
            raise self.owner.error
        return object(), self.owner.parsed


class FakeSDK:
    """Stands in for xai_sdk.Client: client.chat.create(...).append(...).parse(Model)."""

    def __init__(self, parsed=None, error=None):
        self.parsed = parsed
        self.error = error
        self.messages = []
        self.create_kwargs = []
        self.chat = self

    def create(self, **kwargs):
        self.create_kwargs.append(kwargs)
        return FakeChat(self)


def item(id="aaa11111", status="pending", kind="story", text=None, **extra):
    fields = dict(
        id=id,
        status=status,
        text=text or "Tesla opens a new Supercharger in Austin. via Example https://example.com/a",
        url="https://example.com/a",
        credit="via Example",
        headline="Tesla opens a new Supercharger in Austin",
        region="north_america",
        created_at="2026-12-09T01:00:00Z",
        kind=kind,
    )
    fields.update(extra)
    return QueueItem(**fields)


class PatchedSdkMixin:
    def setUp(self):
        patcher = mock.patch.object(ai, "_sdk_messages", return_value=(lambda t: ("system", t), lambda t: ("user", t)))
        patcher.start()
        self.addCleanup(patcher.stop)
        env = mock.patch.dict(os.environ, {"XAI_API_KEY": SECRET}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.store = StateStore(Path(self.folder.name))


class ReviewFlags(PatchedSdkMixin, unittest.TestCase):
    def run_review(self, parsed, history=None, **kw):
        sdk = FakeSDK(parsed)
        review, note = ai.review_item(item(), history=history or [], source="Source text", basis="summary", client=sdk, now=WHEN, **kw)
        return review, note, sdk

    def test_clean_draft_is_ok(self):
        review, note, sdk = self.run_review(verdict())
        self.assertEqual(review["verdict"], "ok")
        self.assertEqual(review["flags"], [])
        self.assertEqual(review["reviewed_at"], "2026-12-09T03:00:00Z")
        self.assertEqual(review["source_basis"], "summary")
        # same model name GrokWire's grok.py uses, low effort
        self.assertEqual(sdk.create_kwargs[0]["model"], "grok-4.7")
        self.assertEqual(sdk.create_kwargs[0]["reasoning_effort"], "low")

    def test_model_env_override(self):
        with mock.patch.dict(os.environ, {"XAI_MODEL": "grok-test"}):
            review, _note, sdk = self.run_review(verdict())
        self.assertEqual(sdk.create_kwargs[0]["model"], "grok-test")
        self.assertEqual(review["model"], "grok-test")

    def test_duplicate_flag_keeps_known_history_id(self):
        history = [("posted tweet 99", "Tesla opens a Supercharger in Austin")]
        review, _n, _s = self.run_review(verdict(duplicate=True, duplicate_of="posted tweet 99"), history=history)
        self.assertEqual(review["verdict"], "warn")
        self.assertEqual(review["flags"], ["duplicate"])
        self.assertEqual(review["duplicate_of"], "posted tweet 99")

    def test_duplicate_of_invented_id_is_dropped(self):
        review, _n, _s = self.run_review(verdict(duplicate=True, duplicate_of="tweet 12345"), history=[("posted tweet 99", "x")])
        self.assertEqual(review["flags"], ["duplicate"])
        self.assertEqual(review["duplicate_of"], "")

    def test_blocked_brand_flag(self):
        review, _n, _s = self.run_review(verdict(blocked_brand=True, reason="Mentions Rivian."))
        self.assertEqual(review["flags"], ["blocked_brand"])
        self.assertEqual(review["verdict"], "warn")

    def test_off_topic_flag(self):
        review, _n, _s = self.run_review(verdict(off_topic=True))
        self.assertEqual(review["flags"], ["off_topic"])

    def test_unsupported_claims_flag(self):
        review, _n, _s = self.run_review(verdict(unsupported_claims=["48 posts", " "]))
        self.assertEqual(review["flags"], ["unsupported_claims"])
        self.assertEqual(review["unsupported_claims"], ["48 posts"])

    def test_verdict_follows_flags_not_the_model_label(self):
        review, _n, _s = self.run_review(verdict(verdict="ok", off_topic=True, blocked_brand=True))
        self.assertEqual(review["verdict"], "warn")
        self.assertEqual(review["flags"], ["blocked_brand", "off_topic"])

    def test_prompt_marks_draft_source_and_history_as_data(self):
        sdk = FakeSDK(verdict())
        ai.review_item(item(), history=[("skipped queue zz", "old story")], source="the source", basis="headline", client=sdk, now=WHEN)
        text = sdk.messages[0][1]
        self.assertIn("<draft>", text)
        self.assertIn("the source", text)
        self.assertIn("[skipped queue zz] old story", text)
        self.assertIn("SOURCE_BASIS: headline", text)

    def test_threads_are_not_reviewed(self):
        sdk = FakeSDK(verdict())
        review, note = ai.review_item(item(kind="thread"), history=[], client=sdk)
        self.assertIsNone(review)
        self.assertEqual(sdk.messages, [])


class Degrades(PatchedSdkMixin, unittest.TestCase):
    def test_missing_key_returns_no_review(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("XAI_API_KEY", None)
            review, note = ai.review_item(item(), history=[])
            self.assertIsNone(review)
            self.assertIn("XAI_API_KEY", note)
            self.assertIsNone(ai.make_client())
            self.assertIsNone(ai.make_reviewer(self.store))

    def test_api_error_returns_no_review_and_hides_the_key(self):
        sdk = FakeSDK(error=RuntimeError(f"401 bad key {SECRET}"))
        review, note = ai.review_item(item(), history=[], client=sdk)
        self.assertIsNone(review)
        self.assertIn("RuntimeError", note)
        self.assertNotIn(SECRET, note)

    def test_bad_model_output_returns_no_review(self):
        sdk = FakeSDK(error=ValueError("response did not match the schema"))
        review, note = ai.review_item(item(), history=[], client=sdk)
        self.assertIsNone(review)
        self.assertIn("ValueError", note)

    def test_reviewer_failure_does_not_lose_the_draft(self):
        def boom(_item, _summary):
            raise RuntimeError("reviewer bug")

        story = Story(headline="Tesla opens a Supercharger in Texas", summary="s", url="https://example.com/s1", source="Example", region="north_america", confidence="confirmed")
        messages = draft_stories([story], mode="approve", store=self.store, posting=PostingConfig(), when=WHEN, reviewer=boom)
        items = self.store.load_queue()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].status, "pending")
        self.assertEqual(items[0].ai_review, {})
        self.assertTrue(any("AI review failed" in m for m in messages))


class RoundTrip(PatchedSdkMixin, unittest.TestCase):
    REVIEW = {"verdict": "warn", "flags": ["off_topic"], "duplicate_of": "", "unsupported_claims": [], "reason": "Not Elon.", "model": "grok-4.7", "source_basis": "headline", "reviewed_at": "2026-12-09T03:00:00Z"}

    def test_ai_review_survives_save_and_load(self):
        self.store.save_queue([item(ai_review=dict(self.REVIEW)), item(id="bbb22222")])
        loaded = {i.id: i for i in self.store.load_queue()}
        self.assertEqual(loaded["aaa11111"].ai_review, self.REVIEW)
        self.assertEqual(loaded["bbb22222"].ai_review, {})
        raw = json.loads(self.store.queue_path.read_text())
        self.assertNotIn("ai_review", raw["items"][1])
        self.assertEqual(loaded["aaa11111"].status, "pending")

    def test_old_queue_files_without_the_field_still_load(self):
        self.store.queue_path.write_text(json.dumps({"items": [{"id": "x", "status": "pending", "text": "t", "url": "u"}]}))
        self.assertEqual(self.store.load_queue()[0].ai_review, {})

    def test_set_ai_review_keeps_other_changes(self):
        self.store.save_queue([item(), item(id="bbb22222")])
        # another process changes the queue between the review starting and finishing
        items = self.store.load_queue()
        items[1].status = "skipped"
        self.store.save_queue(items)
        self.assertTrue(self.store.set_ai_review("aaa11111", self.REVIEW))
        loaded = {i.id: i for i in self.store.load_queue()}
        self.assertEqual(loaded["bbb22222"].status, "skipped")
        self.assertEqual(loaded["aaa11111"].ai_review["verdict"], "warn")
        self.assertFalse(self.store.set_ai_review("nope", self.REVIEW))


class History(PatchedSdkMixin, unittest.TestCase):
    def test_history_has_posted_and_dropped_but_not_pending_or_self(self):
        self.store.save_posted([{"identity": "a", "url": "u", "text": "Posted story text", "tweet_id": "111", "at": "2026-12-08T10:00:00Z"}])
        self.store.save_queue(
            [
                item(id="skip1", status="skipped", headline="Skipped story"),
                item(id="rej1", status="rejected", headline="Rejected story"),
                item(id="pend1", status="pending", headline="Pending story"),
                item(id="me", status="skipped", headline="Me"),
            ]
        )
        history = dict(ai.build_history(self.store, exclude_id="me"))
        self.assertEqual(history["posted tweet 111"], "Posted story text")
        self.assertEqual(history["skipped queue skip1"], "Skipped story")
        self.assertEqual(history["rejected queue rej1"], "Rejected story")
        self.assertNotIn("pending queue pend1", history)
        self.assertNotIn("skipped queue me", history)

    def test_history_is_capped(self):
        self.store.save_posted([{"identity": str(n), "url": "u", "text": f"post {n}", "tweet_id": str(n), "at": f"2026-12-08T10:{n % 60:02d}:00Z"} for n in range(100)])
        self.assertEqual(len(ai.build_history(self.store, limit=10)), 10)

    def test_reply_source_is_the_post_being_answered(self):
        reply = item(kind="reply", target_text="Optimus update from Tesla")
        self.assertEqual(ai.source_for(reply), ("Optimus update from Tesla", "post"))
        self.assertEqual(ai.source_for(item(), "summary text")[1], "summary")
        self.assertEqual(ai.source_for(item())[1], "headline")


class DraftingHook(PatchedSdkMixin, unittest.TestCase):
    def story(self, n=1):
        return Story(headline=f"Tesla opens Supercharger number {n} in Texas", summary="A sourced summary.", url=f"https://example.com/s{n}", source="Example", region="north_america", confidence="confirmed")

    def test_reviewer_runs_on_new_drafts_and_attaches_the_review(self):
        seen = []

        def reviewer(queued, summary):
            seen.append((queued.id, summary))
            return {"verdict": "warn", "flags": ["duplicate"], "duplicate_of": "posted tweet 1", "unsupported_claims": [], "reason": "Repeats it."}, "reviewed"

        messages = draft_stories([self.story()], mode="approve", store=self.store, posting=PostingConfig(), when=WHEN, reviewer=reviewer)
        queued = self.store.load_queue()[0]
        self.assertEqual(queued.status, "pending")  # advisory only
        self.assertEqual(queued.ai_review["flags"], ["duplicate"])
        self.assertEqual(seen[0][1], "A sourced summary.")
        self.assertTrue(any("AI review: WARN" in m for m in messages))
        self.assertEqual(self.store.load_posted(), [])  # nothing posted

    def test_no_reviewer_leaves_drafting_unchanged(self):
        draft_stories([self.story()], mode="approve", store=self.store, posting=PostingConfig(), when=WHEN)
        queued = self.store.load_queue()[0]
        self.assertEqual(queued.ai_review, {})
        self.assertEqual(queued.status, "pending")

    def test_reviewer_returning_none_saves_no_review(self):
        draft_stories([self.story()], mode="approve", store=self.store, posting=PostingConfig(), when=WHEN, reviewer=lambda i, s: (None, "AI review skipped: no key"))
        self.assertEqual(self.store.load_queue()[0].ai_review, {})

    def test_dry_run_and_auto_never_call_the_reviewer(self):
        calls = []
        draft_stories([self.story()], mode="dry-run", store=self.store, posting=PostingConfig(), when=WHEN, reviewer=lambda i, s: calls.append(i) or (None, ""))
        self.assertEqual(calls, [])


class ReplyHook(PatchedSdkMixin, unittest.TestCase):
    def draft(self, reviewer, **kw):
        timelines = {"Tesla": [post("10", "Tesla update: " + LONG)]}
        return replies.draft_replies(
            reader=FakeReader(timelines=timelines),
            client=FakeClient([{"skip": False, "reason": "adds fact", "text": GOOD}]),
            store=self.store,
            targets=["Tesla"],
            now=NOW,
            reviewer=reviewer,
            **kw,
        )

    def test_new_reply_drafts_get_a_review_using_the_post_as_source(self):
        sdk = FakeSDK(verdict(reason="Fine."))
        reviewer = ai.make_reviewer(self.store, client=sdk)
        result = self.draft(reviewer)
        queued = self.store.load_queue()[0]
        self.assertEqual(len(result.queued), 1)
        self.assertEqual((queued.kind, queued.status), ("reply", "pending"))
        self.assertEqual(queued.ai_review["verdict"], "ok")
        self.assertEqual(queued.ai_review["source_basis"], "post")
        self.assertIn("Tesla update", sdk.messages[0][1])

    def test_dry_run_makes_no_review_calls(self):
        sdk = FakeSDK(verdict())
        self.draft(ai.make_reviewer(self.store, client=sdk), dry_run=True)
        self.assertEqual(sdk.messages, [])

    def test_reply_flow_is_unchanged_when_the_review_fails(self):
        reviewer = ai.make_reviewer(self.store, client=FakeSDK(error=RuntimeError("down")))
        result = self.draft(reviewer)
        self.assertEqual(len(result.queued), 1)
        self.assertEqual(self.store.load_queue()[0].ai_review, {})
        self.assertTrue(any("AI review failed" in n for n in result.notes))


class Listing(unittest.TestCase):
    def test_post_list_shows_the_review(self):
        reviewed = item(ai_review={"verdict": "warn", "flags": ["blocked_brand"], "reason": "Mentions Rivian.", "duplicate_of": ""})
        text = format_queue([reviewed, item(id="bbb22222")])
        self.assertIn("AI review: WARN [blocked_brand] Mentions Rivian.", text)
        self.assertEqual(text.count("AI review"), 1)

    def test_review_line_is_empty_without_a_review(self):
        self.assertEqual(ai.review_line({}), "")
        self.assertEqual(ai.review_line(None), "")


class ReviewExisting(PatchedSdkMixin, unittest.TestCase):
    def test_reviews_every_pending_item_and_saves(self):
        self.store.save_queue([item(), item(id="bbb22222", headline="Second"), item(id="ccc33333", status="skipped")])
        sdk = FakeSDK(verdict(off_topic=True, reason="Not Elon."))
        report = ai.review_existing(self.store, client=sdk)
        self.assertEqual(len(report), 2)
        loaded = {i.id: i for i in self.store.load_queue()}
        self.assertEqual(loaded["aaa11111"].ai_review["flags"], ["off_topic"])
        self.assertEqual(loaded["ccc33333"].ai_review, {})  # not pending
        self.assertEqual({i.status for i in loaded.values()}, {"pending", "skipped"})

    def test_skips_reviewed_unless_forced_and_reports_unknown_ids(self):
        self.store.save_queue([item(ai_review={"verdict": "ok", "flags": [], "reason": "fine"})])
        sdk = FakeSDK(verdict(blocked_brand=True))
        report = ai.review_existing(self.store, ["aaa11111", "nope"], client=sdk)
        self.assertTrue(any("already reviewed" in line for line in report))
        self.assertTrue(any("no queued item with id nope" in line for line in report))
        self.assertEqual(sdk.messages, [])
        ai.review_existing(self.store, ["aaa11111"], force=True, client=sdk)
        self.assertEqual(self.store.load_queue()[0].ai_review["flags"], ["blocked_brand"])

    def test_dry_run_saves_nothing(self):
        self.store.save_queue([item()])
        report = ai.review_existing(self.store, client=FakeSDK(verdict()), dry_run=True)
        self.assertIn("not saved", report[0])
        self.assertEqual(self.store.load_queue()[0].ai_review, {})

    def test_api_failure_leaves_queue_untouched(self):
        self.store.save_queue([item()])
        before = self.store.queue_path.read_text()
        report = ai.review_existing(self.store, client=FakeSDK(error=RuntimeError("down")))
        self.assertIn("AI review failed", report[0])
        self.assertEqual(self.store.queue_path.read_text(), before)

    def test_no_key_reports_and_changes_nothing(self):
        self.store.save_queue([item()])
        os.environ.pop("XAI_API_KEY")
        report = ai.review_existing(self.store)
        self.assertIn("skipped", report[0])
        self.assertEqual(self.store.load_queue()[0].ai_review, {})


class CliAndConfig(PatchedSdkMixin, unittest.TestCase):
    def run_cli(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["--state-dir", self.folder.name, *argv])
        return code, out.getvalue()

    def test_post_ai_review_command(self):
        self.store.save_queue([item()])
        with mock.patch.object(ai, "make_client", return_value=FakeSDK(verdict(unsupported_claims=["x"], reason="Unsupported."))):
            code, out = self.run_cli("post", "ai-review")
        self.assertEqual(code, 0)
        self.assertIn("AI review: WARN [unsupported_claims]", out)
        self.assertIn("nothing was edited, approved or posted", out)
        self.assertEqual(self.store.load_queue()[0].status, "pending")
        code, out = self.run_cli("post", "list")
        self.assertIn("AI review: WARN", out)

    def test_post_ai_review_without_key_is_not_an_error(self):
        os.environ.pop("XAI_API_KEY")
        self.store.save_queue([item()])
        code, out = self.run_cli("post", "ai-review", "aaa11111")
        self.assertEqual(code, 0)
        self.assertIn("skipped", out)

    def test_flag_defaults_on_and_can_be_turned_off(self):
        self.assertTrue(default_config().ai_review.enabled)
        path = Path(self.folder.name) / "c.json"
        path.write_text(json.dumps({"ai_review": {"enabled": False}}))
        self.assertFalse(load_config(path).ai_review.enabled)
        path.write_text(json.dumps({"posting": {"mode": "approve"}}))
        self.assertTrue(load_config(path).ai_review.enabled)

    def test_cli_helper_respects_flag_and_switch(self):
        from grokwire.cli import _reviewer

        fake = FakeSDK(verdict())
        with mock.patch.object(ai, "make_client", return_value=fake):
            on = AppConfig()
            self.assertIsNotNone(_reviewer(SimpleNamespace(no_ai_review=False), on, self.store))
            self.assertIsNone(_reviewer(SimpleNamespace(no_ai_review=True), on, self.store))
            off = AppConfig(ai_review=AiReviewConfig(enabled=False))
            self.assertIsNone(_reviewer(SimpleNamespace(no_ai_review=False), off, self.store))


if __name__ == "__main__":
    unittest.main()
