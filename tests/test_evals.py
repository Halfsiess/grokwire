"""Eval set, block rules, content dedupe, and the rejection feedback loop."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

from grokwire import evals
from grokwire.cli import main
from grokwire.config import PostingConfig
from grokwire.errors import ConfigError
from grokwire.filters import RuleSet, duplicate_of_posted
from grokwire.models import Story
from grokwire.store import QueueItem, StateStore
from grokwire.xpost.workflow import draft_stories, set_status

URL = "https://example-news.test/tesla-miami"
POSTED_TEXT = (
    "Tesla's Miami robotaxi zone roughly doubles to about 125 square miles, now reaching Miami Beach, "
    "Doral, and South Miami. via Not a Tesla App https://www.notateslaapp.com/news/5148/miami"
)
POSTED = {
    "identity": "https://notateslaapp.com/news/5148/miami",
    "url": "https://www.notateslaapp.com/news/5148/miami",
    "text": POSTED_TEXT,
    "tweet_id": "111",
    "at": "2026-12-08T06:10:42Z",
}
NOW = datetime(2026, 12, 8, 18, 0, tzinfo=timezone.utc)


def item(item_id="abc12345", status="pending", text=None, headline="Lucid Cosmos review"):
    return QueueItem(
        id=item_id,
        status=status,
        text=text or f"{headline}. via Out of Spec Dave on YouTube https://www.youtube.com/watch?v=zzz",
        url="https://www.youtube.com/watch?v=zzz",
        credit="via Out of Spec Dave on YouTube",
        headline=headline,
        region="us",
        created_at="2026-12-08T16:04:11Z",
    )


def story(headline, url=URL, summary="", source="Example News"):
    return Story(headline=headline, summary=summary or headline, url=url, source=source, region="us", confidence="confirmed")


class Env:
    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.store = StateStore(root / "state")
        self.evals = root / "evals"
        return self

    def __exit__(self, *exc):
        self.tmp.cleanup()

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--state-dir", str(self.store.root), "--evals-dir", str(self.evals), *argv])
        return code, out.getvalue(), err.getvalue()


class RuleTests(unittest.TestCase):
    def test_phrase_rule_matches_headline_and_ignores_url(self):
        rules = RuleSet()
        rules.add("phrase", "Lucid", "off beat")
        self.assertIsNotNone(rules.blocked_by("Lucid Cosmos is here", "", ""))
        self.assertIsNone(rules.blocked_by("Tesla news", "see https://lucid.test/x", ""))
        self.assertIsNone(rules.blocked_by("Translucidity", "", ""))

    def test_domain_and_regex_rules(self):
        rules = RuleSet()
        rules.add("domain", "spam.test", "junk site")
        rules.add("regex", r"\bgiveaway\b", "promo")
        self.assertIsNotNone(rules.blocked_by("x", "", "https://www.spam.test/a"))
        self.assertIsNotNone(rules.blocked_by("Huge Giveaway", "", ""))
        self.assertIsNone(rules.blocked_by("x", "", "https://notspam.test/a"))

    def test_reply_scope(self):
        rules = RuleSet()
        rules.add("phrase", "Cybercab", "x", applies_to="reply")
        self.assertIsNone(rules.blocked_by("Cybercab", "", "", "story"))
        self.assertIsNotNone(rules.blocked_by("", "Cybercab", "", "reply"))

    def test_a_rule_needs_a_reason_and_a_valid_kind(self):
        rules = RuleSet()
        with self.assertRaises(ConfigError):
            rules.add("phrase", "x", "")
        with self.assertRaises(ConfigError):
            rules.add("topic", "x", "why")
        with self.assertRaises(ConfigError):
            rules.add("regex", "(", "why")

    def test_duplicate_rule_is_refused_and_rules_round_trip(self):
        with Env() as env:
            rules = RuleSet.load(env.evals)
            rules.add("phrase", "Rivian", "off beat")
            rules.save()
            again = RuleSet.load(env.evals)
            self.assertEqual([rule.value for rule in again.rules], ["Rivian"])
            with self.assertRaises(ConfigError):
                again.add("phrase", "rivian", "again")


class DedupeTests(unittest.TestCase):
    def test_same_story_from_another_outlet_is_a_duplicate(self):
        hit = duplicate_of_posted([POSTED], headline="Tesla Robotaxi expansion reaches Miami Beach")
        self.assertEqual(hit["tweet_id"], "111")

    def test_same_link_is_a_duplicate(self):
        hit = duplicate_of_posted([POSTED], url="https://notateslaapp.com/news/5148/miami?utm_source=x", headline="Other words")
        self.assertIsNotNone(hit)

    def test_a_different_story_is_not(self):
        self.assertIsNone(duplicate_of_posted([POSTED], headline="Falcon 9 launches Starlink satellites from Florida"))
        self.assertIsNone(duplicate_of_posted([POSTED], headline="Tesla Model Y"))

    def test_a_correction_is_never_a_duplicate(self):
        self.assertIsNone(duplicate_of_posted([POSTED], headline="Correction: Tesla Robotaxi expansion reaches Miami Beach"))

    def test_only_earlier_posts_count_when_replaying_history(self):
        self.assertIsNone(
            duplicate_of_posted([POSTED], headline="Tesla Robotaxi expansion reaches Miami Beach", before="2026-12-08T00:00:00Z")
        )


class DraftStepReadsFilters(unittest.TestCase):
    def draft(self, env, stories, rules=None):
        return draft_stories(stories, mode="approve", store=env.store, posting=PostingConfig(), when=NOW, rules=rules)

    def test_rule_blocks_a_draft_and_nothing_is_queued(self):
        with Env() as env:
            rules = RuleSet()
            rules.add("phrase", "Lucid", "off beat")
            messages = self.draft(env, [story("Lucid Cosmos platform is four cars in one")], rules)
            self.assertIn("blocked by rule r1", messages[0])
            self.assertEqual(env.store.load_queue(), [])

    def test_unmatched_story_is_still_drafted(self):
        with Env() as env:
            rules = RuleSet()
            rules.add("phrase", "Lucid", "off beat")
            messages = self.draft(env, [story("Starship flight 12 clears the tower catch")], rules)
            self.assertTrue(messages[0].startswith("queued"))

    def test_content_dedupe_against_posted_even_with_a_new_link(self):
        with Env() as env:
            env.store.save_posted([POSTED])
            messages = self.draft(env, [story("Tesla Robotaxi expansion reaches Miami Beach")])
            self.assertIn("already posted (tweet 111)", messages[0])
            self.assertEqual(env.store.load_queue(), [])


class FeedbackLoop(unittest.TestCase):
    def test_reject_with_reason_appends_a_junk_case_and_stores_the_reason(self):
        with Env() as env:
            env.store.save_queue([item()])
            message = set_status(env.store, "abc12345", "rejected", reason="competitor EV", evals_dir=env.evals)
            self.assertIn("added to the eval set as queue-abc12345", message)
            cases = evals.load_cases(env.evals)
            self.assertEqual(len(cases), 1)
            self.assertEqual((cases[0].label, cases[0].reason, cases[0].origin), ("junk", "competitor EV", "queue:rejected"))
            self.assertEqual(env.store.load_queue()[0].reason, "competitor EV")

    def test_skip_without_a_reason_records_that_none_was_given(self):
        with Env() as env:
            env.store.save_queue([item()])
            set_status(env.store, "abc12345", "skipped", evals_dir=env.evals)
            self.assertEqual(evals.load_cases(env.evals)[0].reason, evals.NO_REASON)

    def test_rejecting_twice_does_not_duplicate_the_case(self):
        with Env() as env:
            env.store.save_queue([item()])
            set_status(env.store, "abc12345", "skipped", evals_dir=env.evals)
            set_status(env.store, "abc12345", "rejected", reason="later reason", evals_dir=env.evals)
            cases = evals.load_cases(env.evals)
            self.assertEqual(len(cases), 1)
            self.assertEqual(cases[0].reason, "later reason")

    def test_restore_takes_the_case_back_out(self):
        with Env() as env:
            env.store.save_queue([item()])
            set_status(env.store, "abc12345", "skipped", evals_dir=env.evals)
            message = set_status(env.store, "abc12345", "pending", evals_dir=env.evals)
            self.assertIn("removed from the eval set", message)
            self.assertEqual(evals.load_cases(env.evals), [])

    def test_block_option_adds_a_rule_the_draft_step_then_obeys(self):
        with Env() as env:
            env.store.save_queue([item()])
            set_status(env.store, "abc12345", "rejected", reason="competitor EV", evals_dir=env.evals, block="Lucid")
            rules = RuleSet.load(env.evals)
            self.assertEqual(rules.rules[0].origin, "feedback")
            messages = draft_stories(
                [story("Lucid unveils a new SUV")], mode="approve", store=env.store, posting=PostingConfig(), when=NOW, rules=rules
            )
            self.assertIn("blocked by rule", messages[0])
            # and the replayed eval now passes for the rejected case
            results = evals.run_eval(evals.load_cases(env.evals), [], rules)
            self.assertTrue(all(r.passed for r in results))

    def test_without_an_evals_dir_nothing_is_written(self):
        with Env() as env:
            env.store.save_queue([item()])
            set_status(env.store, "abc12345", "skipped")
            self.assertFalse(env.evals.exists())

    def test_cli_reject_feeds_the_eval_set(self):
        with Env() as env:
            env.store.save_queue([item()])
            code, out, _ = env.cli("post", "reject", "abc12345", "--reason", "off topic", "--block", "Lucid")
            self.assertEqual(code, 0)
            self.assertIn("rule r1", out)
            self.assertEqual(evals.load_cases(env.evals)[0].reason, "off topic")


class BuildAndRun(unittest.TestCase):
    def seed(self, env):
        env.store.save_posted([POSTED])
        env.store.save_queue([item(status="skipped"), item("keep0001", status="pending", headline="Pending one")])

    def test_build_seeds_good_junk_and_known_decisions(self):
        with Env() as env:
            self.seed(env)
            code, out, _ = env.cli("eval", "build")
            self.assertEqual(code, 0)
            cases = evals.load_cases(env.evals)
            by_id = {case.id: case for case in cases}
            self.assertEqual(by_id["posted-111"].label, "good")
            self.assertEqual(by_id["posted-111"].source, "Not a Tesla App")
            self.assertEqual(by_id["queue-abc12345"].label, "junk")
            self.assertNotIn("queue-keep0001", by_id)  # pending drafts are not decisions
            self.assertEqual(by_id["known-miami-beach-duplicate-20261208"].duplicate_of, "2130183269719146768")
            self.assertEqual(by_id["known-livestream-no-source-20261208"].tweet_id, "2130233757474992183")
            for case in cases:
                self.assertIsNone(evals.validate_case(case), case.id)

    def test_build_is_idempotent_and_keeps_hand_edits(self):
        with Env() as env:
            self.seed(env)
            env.cli("eval", "build")
            cases = evals.load_cases(env.evals)
            for case in cases:
                if case.id == "queue-abc12345":
                    case.reason = "edited by hand"
            evals.save_cases(cases, env.evals)
            _, out, _ = env.cli("eval", "build")
            self.assertIn("added this run: 0 good, 0 junk", out)
            self.assertEqual({c.id: c for c in evals.load_cases(env.evals)}["queue-abc12345"].reason, "edited by hand")

    def test_engagement_comes_from_analytics_when_present(self):
        with Env() as env:
            env.store.save_posted([POSTED])
            (env.store.root / "analytics.json").write_text(
                json.dumps({"posts": {"111": {"likes": 4, "reposts": 1}}, "snapshots": []}), encoding="utf-8"
            )
            cases, _ = evals.build_cases(env.store, env.evals, known=False)
            self.assertEqual(cases[0].engagement, {"likes": 4, "reposts": 1})

    def test_build_does_not_touch_state_files(self):
        with Env() as env:
            self.seed(env)
            before = {p.name: p.read_bytes() for p in env.store.root.glob("*.json")}
            env.cli("eval", "build")
            env.cli("eval")
            self.assertEqual(before, {p.name: p.read_bytes() for p in env.store.root.glob("*.json")})

    def test_run_scores_good_and_junk_with_the_real_checks(self):
        with Env() as env:
            self.seed(env)
            env.cli("eval", "build")
            real = dict(POSTED, tweet_id="2130183269719146768")  # the tweet the Miami decision names
            results = {r.case.id: r for r in evals.run_eval(evals.load_cases(env.evals), [real], RuleSet())}
            self.assertTrue(results["posted-111"].passed)  # earlier posts only, never itself
            self.assertFalse(results["queue-abc12345"].passed)  # a gap: nothing blocks it yet
            self.assertTrue(results["known-miami-beach-duplicate-20261208"].passed)
            livestream = results["known-livestream-no-source-20261208"]
            self.assertTrue(livestream.passed)
            self.assertIn("check_post", livestream.fired)
            self.assertIn("missing source credit", livestream.details["check_post"])

    def test_good_case_blocked_by_a_rule_is_a_false_positive(self):
        case = evals.Case.from_dict(
            {"id": "g", "label": "good", "date": "2026-12-08", "at": "2026-12-08T10:00:00Z", "reason": "ok",
             "text": "Lucid beats expectations. via Reuters https://reuters.com/a", "url": "https://reuters.com/a"}
        )
        rules = RuleSet()
        rules.add("phrase", "Lucid", "off beat")
        result = evals.run_eval([case], [], rules)[0]
        self.assertFalse(result.passed)
        self.assertIn("false positive", result.verdict)

    def test_over_length_and_reply_exemption(self):
        long_text = "word " * 70 + "via Reuters https://reuters.com/a"
        junk = evals.Case.from_dict({"id": "j", "label": "junk", "date": "2026-12-08", "reason": "too long", "text": long_text, "url": "https://reuters.com/a"})
        self.assertIn("check_post", evals.run_filters(junk, [], RuleSet())[0])
        reply = evals.Case.from_dict(
            {"id": "r", "label": "good", "kind": "reply", "date": "2026-12-08", "reason": "ok",
             "text": "Per SpaceX, the booster ships without engines; they are installed in Florida first."}
        )
        self.assertEqual(evals.run_filters(reply, [], RuleSet())[0], [])  # no source credit needed

    def test_expected_filter_must_be_the_one_that_fires(self):
        case = evals.Case.from_dict(
            {"id": "j", "label": "junk", "date": "2026-12-08", "reason": "r", "expect": "dedupe", "headline": "Odd one",
             "text": "no credit here"}
        )
        result = evals.run_eval([case], [], RuleSet())[0]
        self.assertFalse(result.passed)
        self.assertIn("expected dedupe", result.verdict)

    def test_duplicate_of_must_match_the_named_tweet(self):
        other = dict(POSTED, tweet_id="222")
        case = evals.Case.from_dict(
            {"id": "j", "label": "junk", "date": "2026-12-08", "reason": "r", "expect": "dedupe",
             "duplicate_of": "999", "headline": "Tesla Robotaxi expansion reaches Miami Beach"}
        )
        result = evals.run_eval([case], [other], RuleSet())[0]
        self.assertFalse(result.passed)


class CliRun(unittest.TestCase):
    def prepare(self, env):
        env.store.save_posted([POSTED])
        env.store.save_queue([item(status="skipped")])
        env.cli("eval", "build", "--no-known")

    def test_regression_exits_nonzero_and_baseline_makes_it_pass(self):
        with Env() as env:
            self.prepare(env)
            code, out, _ = env.cli("eval")
            self.assertEqual(code, 1)
            self.assertIn("REGRESSIONS", out)
            self.assertIn("FAIL", out)
            code, out, _ = env.cli("eval", "--update-baseline")
            self.assertEqual(code, 0)
            code, out, _ = env.cli("eval")
            self.assertEqual(code, 0)
            self.assertIn("no regressions (1 known gap", out)
            code, _, _ = env.cli("eval", "--strict")
            self.assertEqual(code, 1)

    def test_add_rule_fixes_the_gap_and_is_reported_as_fixed(self):
        with Env() as env:
            self.prepare(env)
            env.cli("eval", "--update-baseline")
            code, out, _ = env.cli("eval", "add-rule", "Lucid", "--reason", "competitor EV")
            self.assertEqual(code, 0)
            code, out, _ = env.cli("eval", "--strict")
            self.assertEqual(code, 0)
            self.assertIn("fixed since baseline: 1", out)
            self.assertIn("score: 2/2", out)

    def test_add_rule_requires_a_reason(self):
        with Env() as env:
            with self.assertRaises(SystemExit):
                with redirect_stderr(io.StringIO()):
                    env.cli("eval", "add-rule", "Lucid")

    def test_rules_listing_and_removal(self):
        with Env() as env:
            env.cli("eval", "add-rule", "Lucid", "--reason", "competitor EV")
            _, out, _ = env.cli("eval", "rules")
            self.assertIn("Lucid", out)
            env.cli("eval", "remove-rule", "r1")
            _, out, _ = env.cli("eval", "rules")
            self.assertIn("no rules yet", out)

    def test_record_adds_a_decision_made_outside_the_queue(self):
        with Env() as env:
            code, out, _ = env.cli(
                "eval", "record", "--headline", "Tesla Robotaxi expansion reaches Miami Beach", "--reason", "duplicate",
                "--duplicate-of", "111", "--date", "2026-12-08", "--id", "dup-1",
            )
            self.assertEqual(code, 0)
            case = evals.load_cases(env.evals)[0]
            self.assertEqual((case.id, case.expect, case.date), ("dup-1", "dedupe", "2026-12-08"))

    def test_live_needs_a_key_and_makes_no_call_without_one(self):
        with Env() as env:
            self.prepare(env)
            env.cli("eval", "--update-baseline")
            import os
            old = os.environ.pop("XAI_API_KEY", None)
            try:
                code, _, err = env.cli("eval", "--live")
            finally:
                if old is not None:
                    os.environ["XAI_API_KEY"] = old
            self.assertEqual(code, 2)
            self.assertIn("XAI_API_KEY", err)

    def test_empty_eval_set_is_a_clear_error(self):
        with Env() as env:
            code, _, err = env.cli("eval")
            self.assertEqual(code, 2)
            self.assertIn("grokwire eval build", err)

    def test_live_check_uses_the_model_draft_and_the_same_checks(self):
        case = evals.Case.from_dict(
            {"id": "g", "label": "good", "date": "2026-12-08", "reason": "ok", "headline": "Starship flies",
             "text": "Starship flies. via Reuters https://reuters.com/a", "url": "https://reuters.com/a", "source": "Reuters"}
        )

        class Bad:
            def complete(self, *args, **kwargs):
                return {"text": "No credit and no link"}, []

        class Good:
            def complete(self, *args, **kwargs):
                return {"text": "Starship flies. via @Reuters https://reuters.com/a"}, []

        # a bad model draft falls back to the template, which passes; a good one passes
        self.assertEqual(evals.live_check([case], Bad(), [], RuleSet()), [])
        self.assertEqual(evals.live_check([case], Good(), [], RuleSet()), [])
        rules = RuleSet()
        rules.add("phrase", "Starship", "test")
        self.assertEqual(len(evals.live_check([case], Good(), [], rules)), 1)


if __name__ == "__main__":
    unittest.main()
