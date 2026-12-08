"""Replies, analytics, and the read-only profile view. No network."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from grokwire.config import PostingConfig
from grokwire.errors import XApiError
from grokwire.store import QueueItem, StateStore
from grokwire.textutil import weighted_length
from grokwire.xpost import analytics, profile, replies
from grokwire.xpost.client import post_tweet_oauth2
from grokwire.xpost.workflow import approve_item, format_queue
from grokwire.xpost.xapi import XReader

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


def stamp(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def post(tweet_id, text, minutes_ago=30, likes=100, reposts=20, refs=None, mentions=None):
    data = {
        "id": tweet_id,
        "text": text,
        "created_at": stamp(minutes_ago),
        "public_metrics": {"like_count": likes, "retweet_count": reposts, "reply_count": 5, "impression_count": 5000},
    }
    if refs:
        data["referenced_tweets"] = refs
    if mentions:
        data["entities"] = {"mentions": [{"username": m} for m in mentions]}
    return data


LONG = "Tesla is expanding Cybercab rides to a new city with more details on how pricing and service areas will work"


class FakeStoreTokens:
    scope = "tweet.write users.read tweet.read offline.access"

    def access_token(self):
        return "tok"

    def force_refresh(self):
        return "tok2"

    def load(self):
        return self


class FakeReader:
    """Stands in for XReader. Records every call; has no write method at all."""

    def __init__(self, timelines=None, own_posts=None, fail_non_public=False):
        self.timelines = timelines or {}
        self.own_posts = own_posts or []
        self.fail_non_public = fail_non_public
        self.scopes = ["tweet.write", "users.read", "tweet.read", "offline.access"]
        self.calls = []

    def me(self, expansions_pinned=True):
        self.calls.append("me")
        return {
            "data": {
                "id": "1",
                "username": "GrokWire",
                "name": "GrokWire News",
                "description": "bio &amp; stuff",
                "public_metrics": {"followers_count": 12, "following_count": 38, "listed_count": 0, "tweet_count": 20},
            }
        }

    def users_by_username(self, names):
        self.calls.append("users")
        return [{"id": f"id-{n}", "username": n} for n in names if n in self.timelines]

    def user_posts(self, user_id, *, start_time=None, max_results=10, exclude="", own=False, pages=1):
        self.calls.append(("posts", user_id, own, exclude))
        if user_id == "1":
            if own and self.fail_non_public:
                raise XApiError("x", status=403, detail="Forbidden")
            return list(self.own_posts), {}
        return list(self.timelines.get(user_id[3:], [])), {}


class FakeClient:
    def __init__(self, replies_by_call):
        self.answers = list(replies_by_call)
        self.seen = []

    def complete(self, system, user, schema, name, tools):
        self.seen.append((user, tools))
        return self.answers.pop(0), []


GOOD = "Per Tesla's own release notes, the rollout starts with a limited group before wider access. What is the service area cap?"


class CheckReply(unittest.TestCase):
    def test_rules(self):
        self.assertIsNone(replies.check_reply(GOOD))
        self.assertIn("empty", replies.check_reply(" "))
        self.assertIn("280", replies.check_reply("word " * 80))
        self.assertIn("hashtag", replies.check_reply("Solid numbers on deliveries this quarter #TSLA for sure"))
        self.assertIn("flattery", replies.check_reply("This is amazing, deliveries are up again this quarter"))
        self.assertIn("bot", replies.check_reply("I drove my Tesla last week and FSD was smooth in the rain"))
        self.assertIn("@", replies.check_reply("@elonmusk what is the status of the Cybercab line right now"))
        self.assertIn("markup", replies.check_reply('Rollout starts Dec 10 <grok type="x" /> in Miami and Austin only'))
        self.assertIn("one link", replies.check_reply("See https://a.com/x and https://b.com/y for the full rollout details"))


class Candidates(unittest.TestCase):
    def build(self, posts, **kw):
        base = dict(now=NOW, max_age_hours=3, blocked_ids=set(), blocked_authors=set())
        base.update(kw)
        return replies.build_candidates(posts, **base)

    def test_filters(self):
        posts = {
            "Tesla": [
                post("1", LONG),
                post("2", "RT @x: " + LONG),
                post("3", LONG, minutes_ago=400),
                post("4", "Just vibes and good weather today in the park with friends and family"),
                post("5", LONG, refs=[{"type": "replied_to", "id": "9"}]),
                post("6", "short Tesla"),
                post("7", LONG, refs=[{"type": "quoted", "id": "9"}]),
            ]
        }
        ids = [c.tweet_id for c in self.build(posts)]
        self.assertEqual(sorted(ids), ["1", "7"])

    def test_blocked_ids_and_authors(self):
        posts = {"Tesla": [post("1", LONG)], "SpaceX": [post("2", "Starship flight test details " + LONG)]}
        self.assertEqual([c.tweet_id for c in self.build(posts, blocked_ids={"1"})], ["2"])
        self.assertEqual([c.tweet_id for c in self.build(posts, blocked_authors={"spacex"})], ["1"])

    def test_summoned_posts_are_flagged_and_sorted_first(self):
        posts = {"Tesla": [post("1", LONG, likes=9000)], "aelluswamy": [post("2", LONG, likes=3, mentions=["GrokWire"])]}
        found = self.build(posts)
        self.assertEqual(found[0].tweet_id, "2")
        self.assertTrue(found[0].api_replyable)
        self.assertFalse(found[1].api_replyable)


class DraftReplies(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = StateStore(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def run_draft(self, answers, timelines, **kw):
        reader = FakeReader(timelines=timelines)
        client = FakeClient(answers)
        result = replies.draft_replies(reader=reader, client=client, store=self.store, targets=list(timelines), now=NOW, **kw)
        return result, reader, client

    def test_queues_at_most_limit_with_reply_metadata(self):
        timelines = {n: [post(str(i), f"{n} update: " + LONG)] for i, n in enumerate(["Tesla", "SpaceX", "xai", "neuralink"], start=10)}
        answers = [{"skip": False, "reason": "adds fact", "text": GOOD}] * 4
        result, reader, client = self.run_draft(answers, timelines, limit=3)
        self.assertEqual(len(result.queued), 3)
        item = self.store.load_queue()[0]
        self.assertEqual(item.kind, "reply")
        self.assertEqual(item.status, "pending")
        self.assertTrue(item.in_reply_to)
        self.assertIn("/status/" + item.in_reply_to, item.target_url)
        self.assertTrue(item.target_author)
        self.assertEqual(item.identity, "reply:" + item.in_reply_to)
        self.assertLessEqual(weighted_length(item.text), 280)
        self.assertTrue(all(tools for _, tools in client.seen))  # search tools are given so facts can be checked
        self.assertNotIn("POST", [c for c in reader.calls if isinstance(c, str)])

    def test_dry_run_queues_nothing_and_model_skip_and_bad_text_are_dropped(self):
        timelines = {"Tesla": [post("1", LONG)], "SpaceX": [post("2", "Starship " + LONG)], "xai": [post("3", "Grok " + LONG)]}
        answers = [
            {"skip": True, "reason": "meme", "text": ""},
            {"skip": False, "reason": "x", "text": "Great post, love this so much indeed!"},
            {"skip": False, "reason": "ok", "text": GOOD},
        ]
        result, _, _ = self.run_draft(answers, timelines, dry_run=True)
        self.assertEqual(len(result.queued), 1)
        self.assertEqual(self.store.load_queue(), [])
        self.assertTrue(any("skipped by model" in n for n in result.notes))
        self.assertTrue(any("rejected draft" in n for n in result.notes))

    def test_skips_posts_already_replied_to_or_queued(self):
        existing = QueueItem(
            id="aa", status="pending", text=GOOD, url="u", credit="", headline="h", region="",
            created_at="2026-12-08T11:00:00Z", kind="reply", identity="reply:1", in_reply_to="1", target_author="Tesla",
        )
        self.store.save_queue([existing])
        self.store.record_post("reply:2", "u", "t", "99", NOW)
        timelines = {"Tesla": [post("1", LONG)], "SpaceX": [post("2", "Starship " + LONG)], "xai": [post("3", "Grok " + LONG)]}
        result, _, _ = self.run_draft([{"skip": False, "reason": "ok", "text": GOOD}] * 3, timelines)
        self.assertEqual([q.in_reply_to for q in result.queued], ["3"])

    def test_pending_cap(self):
        items = [
            QueueItem(id=str(i), status="pending", text=GOOD, url="u", credit="", headline="h", region="",
                      created_at="x", kind="reply", in_reply_to=str(i), identity=f"reply:{i}")
            for i in range(replies.PENDING_REPLY_CAP)
        ]
        self.store.save_queue(items)
        result, reader, _ = self.run_draft([], {"Tesla": [post("1", LONG)]})
        self.assertEqual(result.queued, [])
        self.assertEqual(reader.calls, [])

    def test_queue_roundtrip_and_listing(self):
        item = QueueItem(
            id="r1", status="pending", text=GOOD, url="https://x.com/Tesla/status/5", credit="", headline="Reply",
            region="", created_at="x", kind="reply", identity="reply:5", in_reply_to="5",
            target_url="https://x.com/Tesla/status/5", target_author="Tesla", target_text="hi", api_replyable=False,
        )
        self.store.save_queue([item])
        loaded = self.store.load_queue()[0]
        self.assertEqual((loaded.in_reply_to, loaded.target_author, loaded.api_replyable), ("5", "Tesla", False))
        listing = format_queue([loaded])
        self.assertIn("reply -> @Tesla", listing)
        self.assertIn("browser", listing)


class ApproveReply(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = StateStore(Path(self.tmp.name))
        self.item = QueueItem(
            id="r1", status="pending", text=GOOD, url="https://x.com/Tesla/status/5", credit="", headline="Reply",
            region="", created_at="x", kind="reply", identity="reply:5", in_reply_to="5",
            target_url="https://x.com/Tesla/status/5", target_author="Tesla", api_replyable=True,
        )
        self.store.save_queue([self.item])

    def tearDown(self):
        self.tmp.cleanup()

    def test_posts_as_a_reply_and_records_it(self):
        calls = []

        def poster(text, in_reply_to=None):
            calls.append((text, in_reply_to))
            return "777"

        result = approve_item(self.store, "r1", lambda t: t, poster, PostingConfig(), confirm=lambda t: True, when=NOW)
        self.assertEqual(result, "posted 777")
        self.assertEqual(calls, [(GOOD, "5")])
        self.assertEqual(self.store.load_queue()[0].status, "posted")
        self.assertIn("reply:5", self.store.posted_identities())

    def test_declined_confirm_posts_nothing(self):
        def poster(text, in_reply_to=None):
            raise AssertionError("must not post")

        result = approve_item(self.store, "r1", lambda t: t, poster, PostingConfig(), confirm=lambda t: False, when=NOW)
        self.assertTrue(result.startswith("not posted"))
        self.assertEqual(self.store.load_queue()[0].status, "pending")

    def test_edit_that_breaks_the_rules_is_not_posted(self):
        def poster(text, in_reply_to=None):
            raise AssertionError("must not post")

        result = approve_item(self.store, "r1", lambda t: "Nice #TSLA run today, buying more shares", poster, PostingConfig(), confirm=lambda t: True, when=NOW)
        self.assertIn("hashtag", result)
        self.assertEqual(self.store.load_queue()[0].status, "pending")

    def test_summon_403_keeps_it_pending_with_a_clear_message(self):
        def poster(text, in_reply_to=None):
            raise XApiError("403", status=403, detail="You can only reply to or quote posts where you are mentioned or are the author.")

        result = approve_item(self.store, "r1", lambda t: t, poster, PostingConfig(), confirm=lambda t: True, when=NOW)
        self.assertIn("by hand", result)
        saved = self.store.load_queue()[0]
        self.assertEqual(saved.status, "pending")
        self.assertIn("mark-posted", saved.error)

    def test_mark_posted_by_hand(self):
        self.assertIn("marked", replies.mark_replied(self.store, "r1", "888", NOW))
        self.assertEqual(self.store.load_queue()[0].status, "posted")
        self.assertIn("reply:5", self.store.posted_identities())

    def test_reply_cap_is_separate_from_story_cap(self):
        for i in range(12):
            self.store.record_post(f"https://s/{i}", "u", "t", str(i), NOW)
        result = approve_item(self.store, "r1", lambda t: t, lambda text, in_reply_to=None: "1", PostingConfig(), confirm=lambda t: True, when=NOW)
        self.assertEqual(result, "posted 1")


class ClientPayload(unittest.TestCase):
    def test_reply_field_is_sent_only_for_replies(self):
        bodies = []

        def transport(method, url, headers, body, timeout):
            bodies.append(json.loads(body))
            return 201, b'{"data": {"id": "1"}}'

        store = FakeStoreTokens()
        post_tweet_oauth2("hello", store, transport=transport)
        post_tweet_oauth2("hello", store, transport=transport, in_reply_to="42")
        self.assertEqual(bodies[0], {"text": "hello"})
        self.assertEqual(bodies[1], {"text": "hello", "reply": {"in_reply_to_tweet_id": "42"}})


class Analytics(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def own(self, tweet_id, hours_ago, imp, likes=0, text="Tesla news via Reuters https://t.co/a", **extra):
        data = {
            "id": tweet_id,
            "text": text,
            "created_at": (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "public_metrics": {"impression_count": imp, "like_count": likes, "reply_count": 0, "retweet_count": 0, "quote_count": 0, "bookmark_count": 0},
            "non_public_metrics": {"impression_count": imp, "user_profile_clicks": 1, "url_link_clicks": 2},
            "entities": {"urls": [{"expanded_url": "https://reuters.com/x"}]},
        }
        data.update(extra)
        return data

    def test_follower_change_and_windows(self):
        analytics.save_snapshot(self.root, {"at": stamp(24 * 60), "followers": 5})
        reader = FakeReader(own_posts=[self.own("1", 3, 40, 2), self.own("2", 30, 10), self.own("3", 100, 4)])
        report = analytics.collect(reader, self.root, now=NOW)
        text = analytics.render(report)
        self.assertIn("Followers: 12  (+7 since last run", text)
        self.assertEqual(analytics.totals(analytics.window(report.posts, NOW, 24))["posts"], 1)
        self.assertEqual(analytics.totals(analytics.window(report.posts, NOW, 24 * 7))["posts"], 3)
        self.assertEqual(len(analytics.load_snapshots(self.root)), 2)
        self.assertIn("Top posts", text)
        self.assertIn("Suggestions:", text)

    def test_no_save_and_first_run(self):
        report = analytics.collect(FakeReader(), self.root, now=NOW, save=False)
        self.assertEqual(analytics.load_snapshots(self.root), [])
        self.assertIn("first snapshot", analytics.render(report))

    def test_reposts_are_excluded_from_metrics(self):
        rt = self.own("9", 5, 0, text="RT @elonmusk: x", referenced_tweets=[{"type": "retweeted", "id": "1"}])
        rt["public_metrics"]["retweet_count"] = 3000
        report = analytics.collect(FakeReader(own_posts=[rt, self.own("1", 5, 10)]), self.root, now=NOW, save=False)
        self.assertEqual(len(report.posts), 1)
        self.assertTrue(any("reposts" in n or "RT" in n for n in report.notes))

    def test_missing_non_public_scope_falls_back_and_says_so(self):
        reader = FakeReader(own_posts=[self.own("1", 5, 10)], fail_non_public=True)
        # fallback call (own=False) must succeed
        original = reader.user_posts

        def user_posts(user_id, **kw):
            if user_id == "1" and kw.get("own") is False:
                return [self.own("1", 5, 10)], {}
            return original(user_id, **kw)

        reader.user_posts = user_posts
        report = analytics.collect(reader, self.root, now=NOW, save=False)
        self.assertFalse(report.non_public)
        self.assertTrue(any("non-public metrics" in n for n in report.notes))
        self.assertEqual(len(report.posts), 1)

    def test_suggestions_need_data_and_find_a_real_gap(self):
        few = analytics.Report(now=NOW, posts=[])
        self.assertTrue(any("too few" in s or "No replies" in s for s in analytics.suggestions(few)))
        posts = []
        for i in range(4):
            posts.append(analytics.PostStat(str(i), NOW - timedelta(hours=5 + i), "t", "post", True, False, impressions=100))
        for i in range(4):
            posts.append(analytics.PostStat(str(10 + i), NOW - timedelta(hours=10 + i), "t", "post", False, False, impressions=10))
        tips = analytics.suggestions(analytics.Report(now=NOW, posts=posts))
        self.assertTrue(any("with media" in t for t in tips), tips)
        self.assertLessEqual(len(tips), 3)

    def test_json_summary(self):
        report = analytics.collect(FakeReader(own_posts=[self.own("1", 5, 10)]), self.root, now=NOW, save=False)
        data = analytics.to_json(report)
        self.assertEqual(data["followers"], 12)
        self.assertEqual(data["posts_24h"]["posts"], 1)


class ReadOnlyProfile(unittest.TestCase):
    def test_bio_options_fit(self):
        self.assertEqual(len(profile.BIO_OPTIONS), 3)
        for option in profile.BIO_OPTIONS:
            self.assertLess(weighted_length(option), 160, option)
            self.assertIn("human", option.lower())
        self.assertEqual(profile.PIN_RECOMMENDATION, "https://x.com/GrokWire/status/2130193912895545533")

    def test_fetch_and_render_never_write(self):
        methods = []

        def transport(method, url, headers, body, timeout):
            methods.append(method)
            payload = {
                "data": {"id": "1", "username": "GrokWire", "name": "GrokWire News", "description": "Tom &amp; Jerry", "pinned_tweet_id": "7",
                         "public_metrics": {"followers_count": 3}},
                "includes": {"tweets": [{"id": "7", "text": "pinned text"}]},
            }
            return 200, json.dumps(payload).encode()

        reader = XReader(FakeStoreTokens(), transport=transport)
        view = profile.fetch_profile(reader)
        text = profile.render(view)
        self.assertEqual(set(methods), {"GET"})
        self.assertEqual(view.bio, "Tom & Jerry")
        self.assertEqual(view.pinned_id, "7")
        self.assertIn("NOT possible", text)
        self.assertIn("browser", text)

    def test_reader_error_is_explained(self):
        def transport(method, url, headers, body, timeout):
            return 403, b'{"detail": "Forbidden", "title": "Forbidden"}'

        view = profile.fetch_profile(XReader(FakeStoreTokens(), transport=transport))
        self.assertIn("403", view.error)


if __name__ == "__main__":
    unittest.main()
