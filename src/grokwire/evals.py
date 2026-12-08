"""Eval set and learning edge for GrokWire.

``evals/stories.jsonl`` holds one case per line: a story GrokWire posted (GOOD)
or one that was rejected, skipped, dropped or deleted (JUNK), with a label, a
reason and a date. ``run_eval`` replays every case through the real checks:

* ``check_post`` for news posts, ``check_reply`` for replies,
* the block rules in ``evals/rules.json`` (the same ones drafting reads),
* content dedupe against what was already posted.

A GOOD case passes when no filter fires. A JUNK case passes when a filter fires
(the expected one, if the case names it). Everything is deterministic and offline.
``--live`` adds an optional pass that asks the xAI model to draft each good story.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from grokwire.errors import ConfigError
from grokwire.filters import RuleSet, duplicate_of_posted, evals_dir_from_env
from grokwire.store import QueueItem, StateStore, load_json
from grokwire.textutil import check_post

LABELS = ("good", "junk")
FILTERS = ("check_post", "rules", "dedupe")
NO_REASON = "no reason recorded"
_VIA_RE = re.compile(r"(?<!\w)via\s+(?P<name>.+?)(?:\s+https?://|\s*$)", re.IGNORECASE | re.DOTALL)
_URL_RE = re.compile(r"https?://\S+")

# Decisions made on Dec 8, 2026 that never reached the queue file.
# The Miami Beach item was dropped before queueing, so its original wording and
# link were not recorded; the headline below is a paraphrase of the story.
KNOWN_DECISIONS = [
    {
        "id": "known-miami-beach-duplicate-20261208",
        "label": "junk",
        "kind": "story",
        "date": "2026-12-08",
        "at": "2026-12-08T16:00:00Z",
        "headline": "Tesla Robotaxi expansion reaches Miami Beach",
        "text": "",
        "url": "",
        "source": "",
        "reason": "Dropped as a duplicate: the Miami robotaxi expansion to Miami Beach was already posted",
        "origin": "known-decision",
        "tweet_id": "",
        "duplicate_of": "2130183269719146768",
        "expect": "dedupe",
        "engagement": None,
    },
    {
        "id": "known-livestream-no-source-20261208",
        "label": "junk",
        "kind": "story",
        "date": "2026-12-08",
        "at": "2026-12-08T09:33:00Z",
        "headline": "X names 7 official livestream partners",
        "text": (
            "X names 7 official livestream partners: Streamlabs, StreamElements, Restream, "
            "Riverside, Meld Studio, XSplit and Fossabot.\n\n"
            "Creators can go live on X straight from those apps, with X chat and moderation built in."
        ),
        "url": "https://x.com/teslaownersSV/status/2130221231169540222",
        "source": "",
        "reason": "Post 2130233757474992183 was deleted for missing its source credit (via <source> <url>)",
        "origin": "known-decision",
        "tweet_id": "2130233757474992183",
        "duplicate_of": "",
        "expect": "check_post",
        "engagement": None,
    },
]


def first_sentence(text: str) -> str:
    plain = _URL_RE.sub(" ", text or "")
    plain = re.split(r"\bvia\b", plain, maxsplit=1, flags=re.IGNORECASE)[0]
    plain = " ".join(plain.split())
    match = re.match(r"(.+?[.!?])(\s|$)", plain)
    return (match.group(1) if match else plain)[:200]


def credit_name(text: str) -> str:
    match = _VIA_RE.search(text or "")
    return " ".join(match.group("name").split()) if match else ""


@dataclass
class Case:
    id: str
    label: str
    kind: str = "story"
    date: str = ""
    at: str = ""
    headline: str = ""
    text: str = ""
    url: str = ""
    source: str = ""
    reason: str = ""
    origin: str = ""
    tweet_id: str = ""
    duplicate_of: str = ""
    expect: str = ""
    engagement: dict | int | None = None
    queue_id: str = ""

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "kind": self.kind,
            "date": self.date,
            "at": self.at,
            "headline": self.headline,
            "text": self.text,
            "url": self.url,
            "source": self.source,
            "reason": self.reason,
            "origin": self.origin,
            "tweet_id": self.tweet_id,
            "duplicate_of": self.duplicate_of,
            "expect": self.expect,
            "engagement": self.engagement,
            "queue_id": self.queue_id,
        }

    @classmethod
    def from_dict(cls, raw: dict) -> Case:
        known = {key: raw.get(key) for key in cls.__dataclass_fields__ if key in raw}
        for key in ("id", "label", "kind", "date", "at", "headline", "text", "url", "source", "reason", "origin",
                    "tweet_id", "duplicate_of", "expect", "queue_id"):
            if key in known:
                known[key] = str(known[key] or "")
        return cls(**known)


def validate_case(case: Case) -> str | None:
    if not case.id:
        return "a case needs an id"
    if case.label not in LABELS:
        return f"label must be one of {', '.join(LABELS)}"
    if not case.reason.strip():
        return "every case needs a reason"
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", case.date or ""):
        return "every case needs a date (YYYY-MM-DD)"
    if not (case.headline or case.text):
        return "a case needs a headline or text"
    if case.expect and case.expect not in FILTERS:
        return f"expect must be one of {', '.join(FILTERS)}"
    return None


def stories_path(evals_dir: Path) -> Path:
    return evals_dir / "stories.jsonl"


def load_cases(evals_dir: Path | str | None = None) -> list[Case]:
    path = stories_path(evals_dir_from_env(str(evals_dir) if evals_dir else None))
    if not path.exists():
        return []
    cases = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            cases.append(Case.from_dict(json.loads(line)))
        except (json.JSONDecodeError, TypeError) as exc:
            raise ConfigError(f"{path}:{number} is not a valid case: {exc}") from exc
    return cases


def save_cases(cases: list[Case], evals_dir: Path | str | None = None) -> Path:
    path = stories_path(evals_dir_from_env(str(evals_dir) if evals_dir else None))
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(json.dumps(case.to_dict(), ensure_ascii=False) + "\n" for case in cases)
    temporary = path.with_suffix(".jsonl.tmp")
    temporary.write_text(body, encoding="utf-8")
    temporary.replace(path)
    return path


def upsert_case(cases: list[Case], case: Case) -> bool:
    """Add the case or replace the one with the same id. True when it was new."""
    for index, existing in enumerate(cases):
        if existing.id == case.id:
            cases[index] = case
            return False
    cases.append(case)
    return True


# --- seeding from real history -------------------------------------------------


def _engagement_lookup(state_root: Path) -> dict[str, object]:
    raw = load_json(state_root / "analytics.json", {})
    found: dict[str, object] = {}
    posts = raw.get("posts") if isinstance(raw, dict) else None
    if isinstance(posts, dict):
        for key, value in posts.items():
            found[str(key)] = value
    elif isinstance(posts, list):
        for value in posts:
            if isinstance(value, dict):
                key = value.get("tweet_id") or value.get("id")
                if key:
                    found[str(key)] = value.get("public_metrics") or value.get("metrics") or value
    return found


def case_from_posted(entry: dict, engagement: dict[str, object]) -> Case | None:
    text = str(entry.get("text") or "")
    tweet_id = str(entry.get("tweet_id") or "")
    if not text.strip() or not tweet_id:
        return None
    at = str(entry.get("at") or "")
    identity = str(entry.get("identity") or "")
    is_reply = identity.startswith("reply:")
    return Case(
        id=f"posted-{tweet_id}",
        label="good",
        kind="reply" if is_reply else "story",
        date=at[:10],
        at=at,
        headline="" if is_reply else first_sentence(text),
        text=text,
        url=str(entry.get("url") or ""),
        source=credit_name(text),
        reason="Posted to @GrokWire with Christopher's approval",
        origin="posted.json",
        tweet_id=tweet_id,
        engagement=engagement.get(tweet_id),
    )


def case_from_queue_item(item: QueueItem, reason: str = "", duplicate_of: str = "", when: datetime | None = None) -> Case:
    stamp = (when or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return Case(
        id=f"queue-{item.id}",
        label="junk",
        kind="reply" if item.kind == "reply" else "story",
        date=stamp[:10],
        at=stamp,
        headline=item.headline if item.kind != "reply" else "",
        text=item.text,
        url=item.target_url if item.kind == "reply" else item.url,
        source=credit_name(item.text) or item.credit.removeprefix("via ").strip(),
        reason=(reason or item.reason or NO_REASON).strip(),
        origin=f"queue:{item.status}",
        duplicate_of=duplicate_of,
        queue_id=item.id,
    )


def build_cases(store: StateStore, evals_dir: Path | str | None = None, *, known: bool = True) -> tuple[list[Case], dict]:
    """Seed (or refresh) the eval set from posted.json, queue.json and today's known decisions.

    Existing cases keep their hand-edited fields (reason, expect, duplicate_of);
    only cases that are not there yet are added. Returns (cases, counts of added).
    """
    cases = load_cases(evals_dir)
    existing = {case.id for case in cases}
    engagement = _engagement_lookup(store.root)
    added = {"good": 0, "junk": 0}
    for entry in store.load_posted():
        case = case_from_posted(entry, engagement)
        if case and case.id not in existing:
            cases.append(case)
            existing.add(case.id)
            added["good"] += 1
        elif case:
            for index, old in enumerate(cases):
                if old.id == case.id and old.engagement is None and case.engagement is not None:
                    cases[index].engagement = case.engagement
    for item in store.load_queue():
        if item.status not in {"rejected", "skipped", "denied", "dropped"}:
            continue
        case = case_from_queue_item(item, when=_item_time(item))
        if case.id not in existing:
            cases.append(case)
            existing.add(case.id)
            added["junk"] += 1
    if known:
        for raw in KNOWN_DECISIONS:
            case = Case.from_dict(raw)
            if case.id not in existing:
                cases.append(case)
                existing.add(case.id)
                added["junk"] += 1
    return cases, added


def _item_time(item: QueueItem) -> datetime | None:
    try:
        return datetime.strptime(item.created_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


# --- the learning edge ---------------------------------------------------------


def record_feedback(
    evals_dir: Path | str,
    item: QueueItem,
    reason: str = "",
    duplicate_of: str = "",
    when: datetime | None = None,
) -> Case:
    """A draft was rejected, denied, skipped or dropped: append it to the eval set as junk."""
    cases = load_cases(evals_dir)
    case = case_from_queue_item(item, reason=reason, duplicate_of=duplicate_of, when=when)
    if duplicate_of:
        case.expect = "dedupe"
    problem = validate_case(case)
    if problem:
        raise ConfigError(problem)
    upsert_case(cases, case)
    save_cases(cases, evals_dir)
    return case


def forget_feedback(evals_dir: Path | str, queue_id: str) -> bool:
    """A skipped draft was restored: take its junk case back out."""
    cases = load_cases(evals_dir)
    kept = [case for case in cases if not (case.queue_id == queue_id and case.id == f"queue-{queue_id}")]
    if len(kept) == len(cases):
        return False
    save_cases(kept, evals_dir)
    return True


# --- running the eval ----------------------------------------------------------


@dataclass
class Result:
    case: Case
    fired: list[str] = field(default_factory=list)
    details: dict[str, str] = field(default_factory=dict)
    passed: bool = True
    verdict: str = ""


def run_filters(case: Case, posted: list[dict], rules: RuleSet) -> tuple[list[str], dict[str, str]]:
    fired: list[str] = []
    details: dict[str, str] = {}
    headline = case.headline or first_sentence(case.text)
    if case.text.strip():
        if case.kind == "reply":
            from grokwire.xpost.replies import check_reply

            problem = check_reply(case.text)
        else:
            problem = check_post(case.text, case.url)
        if problem:
            fired.append("check_post")
            details["check_post"] = problem
    rule = rules.blocked_by(headline, case.text, case.url, case.kind)
    if rule:
        fired.append("rules")
        details["rules"] = f"{rule.id}: {rule.value} ({rule.reason})"
    if case.kind != "reply":
        # Good cases are compared with earlier posts only, and never with themselves.
        before = case.at if case.label == "good" else ""
        ignore = {case.tweet_id} if case.label == "good" and case.tweet_id else set()
        hit = duplicate_of_posted(
            posted,
            url=case.url,
            headline=headline,
            text=case.text,
            before=before,
            ignore_tweet_ids=ignore,
        )
        if hit:
            fired.append("dedupe")
            details["dedupe"] = f"repeats tweet {hit.get('tweet_id')}"
            details["dedupe_tweet"] = str(hit.get("tweet_id") or "")
    return fired, details


def judge(case: Case, fired: list[str], details: dict[str, str]) -> tuple[bool, str]:
    if case.label == "good":
        if fired:
            return False, "false positive: blocked by " + ", ".join(fired)
        return True, "kept"
    if not fired:
        return False, "gap: nothing blocks it"
    if case.expect and case.expect not in fired:
        return False, f"gap: blocked by {', '.join(fired)}, expected {case.expect}"
    if case.duplicate_of and "dedupe" in fired and details.get("dedupe_tweet") != case.duplicate_of:
        return False, f"gap: duplicate of {details.get('dedupe_tweet')}, expected {case.duplicate_of}"
    return True, "blocked by " + ", ".join(fired)


def run_eval(cases: list[Case], posted: list[dict], rules: RuleSet) -> list[Result]:
    results = []
    for case in cases:
        fired, details = run_filters(case, posted, rules)
        passed, verdict = judge(case, fired, details)
        results.append(Result(case, fired, details, passed, verdict))
    return results


def load_baseline(evals_dir: Path | str | None = None) -> set[str]:
    path = evals_dir_from_env(str(evals_dir) if evals_dir else None) / "baseline.json"
    raw = load_json(path, {"known_failures": []})
    return {str(item) for item in (raw.get("known_failures") if isinstance(raw, dict) else []) or []}


def save_baseline(ids: set[str], evals_dir: Path | str | None = None) -> Path:
    path = evals_dir_from_env(str(evals_dir) if evals_dir else None) / "baseline.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"known_failures": sorted(ids)}, indent=2) + "\n", encoding="utf-8")
    return path


@dataclass
class Summary:
    total: int
    passed: int
    good_total: int
    good_passed: int
    junk_total: int
    junk_passed: int
    failures: list[str]
    regressions: list[str]
    fixed: list[str]

    @property
    def score(self) -> float:
        return self.passed / self.total if self.total else 1.0


def summarize(results: list[Result], baseline: set[str]) -> Summary:
    good = [r for r in results if r.case.label == "good"]
    junk = [r for r in results if r.case.label == "junk"]
    failures = [r.case.id for r in results if not r.passed]
    return Summary(
        total=len(results),
        passed=sum(1 for r in results if r.passed),
        good_total=len(good),
        good_passed=sum(1 for r in good if r.passed),
        junk_total=len(junk),
        junk_passed=sum(1 for r in junk if r.passed),
        failures=failures,
        regressions=[case_id for case_id in failures if case_id not in baseline],
        fixed=sorted(baseline - set(failures)),
    )


def format_table(results: list[Result]) -> str:
    rows = [("RESULT", "LABEL", "DATE", "CASE ID", "WHY")]
    for r in results:
        rows.append(("PASS" if r.passed else "FAIL", r.case.label.upper(), r.case.date, r.case.id, r.verdict))
    widths = [max(len(row[i]) for row in rows) for i in range(4)]
    lines = []
    for index, row in enumerate(rows):
        line = "  ".join(row[i].ljust(widths[i]) for i in range(4)) + "  " + row[4]
        if index:
            title = " ".join((results[index - 1].case.headline or first_sentence(results[index - 1].case.text)).split())
            line += f"   | {title[:50]}"
        lines.append(line)
    return "\n".join(lines)


def format_summary(summary: Summary) -> str:
    lines = [
        f"score: {summary.passed}/{summary.total} ({summary.score:.0%})",
        f"good kept: {summary.good_passed}/{summary.good_total}   junk blocked: {summary.junk_passed}/{summary.junk_total}",
    ]
    if summary.fixed:
        lines.append(f"fixed since baseline: {len(summary.fixed)} ({', '.join(summary.fixed)})")
    if summary.regressions:
        lines.append(f"REGRESSIONS (failing and not in baseline): {len(summary.regressions)}")
        lines.extend(f"  {case_id}" for case_id in summary.regressions)
    else:
        known = len(summary.failures)
        lines.append(f"no regressions ({known} known gap{'s' if known != 1 else ''} in evals/baseline.json)")
    return "\n".join(lines)


def live_check(cases: list[Case], client, posted: list[dict], rules: RuleSet) -> list[tuple[str, str]]:
    """Optional: ask the model to draft each good story and run the same checks on its text.

    Calls the xAI API (paid). Returns (case id, problem) for drafts that fail.
    """
    from grokwire.models import Story
    from grokwire.xpost.compose import compose_story

    problems: list[tuple[str, str]] = []
    for case in cases:
        if case.label != "good" or case.kind != "story" or not case.url:
            continue
        headline = case.headline or first_sentence(case.text)
        story = Story(headline=headline, summary=headline, url=case.url, source=case.source or "source", region="", confidence="confirmed")
        text = compose_story(story, client)
        problem = check_post(text, case.url)
        if not problem:
            rule = rules.blocked_by(headline, text, case.url)
            problem = f"blocked by rule {rule.id}" if rule else None
        if problem:
            problems.append((case.id, problem))
    return problems

