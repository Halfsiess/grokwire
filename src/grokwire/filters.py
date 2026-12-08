"""The learning edge's filters: durable block rules and content-level dedupe.

Rules live in ``evals/rules.json`` (or ``GROKWIRE_EVALS_DIR``). The drafting step
reads them, so a kind of story Christopher rejected once is not drafted again.
Dedupe compares a candidate with what was already posted, by link and by content,
because the same story often arrives from a different outlet under a new link.
A post that is a correction ("Correction: ...") is never treated as a duplicate.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from grokwire.errors import ConfigError
from grokwire.urls import hostname, normalize_url, tokens

RULE_KINDS = ("phrase", "regex", "domain")
RULE_APPLIES = ("story", "reply", "any")
DEFAULT_EVALS_DIR = "evals"

_CORRECTION_RE = re.compile(r"\bcorrection\b", re.IGNORECASE)
_CREDIT_TAIL_RE = re.compile(r"\bvia\b.*$", re.IGNORECASE | re.DOTALL)
_URL_RE = re.compile(r"https?://\S+")


def evals_dir_from_env(explicit: str | None = None) -> Path:
    return Path(explicit or os.environ.get("GROKWIRE_EVALS_DIR") or DEFAULT_EVALS_DIR)


@dataclass
class Rule:
    id: str
    kind: str
    value: str
    reason: str
    added: str = ""
    applies_to: str = "story"
    origin: str = "manual"
    note: str = ""

    def to_dict(self) -> dict:
        data = {
            "id": self.id,
            "kind": self.kind,
            "value": self.value,
            "reason": self.reason,
            "added": self.added,
            "applies_to": self.applies_to,
            "origin": self.origin,
        }
        if self.note:
            data["note"] = self.note
        return data

    @classmethod
    def from_dict(cls, raw: dict) -> Rule:
        return cls(
            id=str(raw.get("id") or ""),
            kind=str(raw.get("kind") or ""),
            value=str(raw.get("value") or ""),
            reason=str(raw.get("reason") or ""),
            added=str(raw.get("added") or ""),
            applies_to=str(raw.get("applies_to") or "story"),
            origin=str(raw.get("origin") or "manual"),
            note=str(raw.get("note") or ""),
        )

    def matches(self, headline: str, text: str, url: str) -> bool:
        body = f"{headline}\n{_URL_RE.sub(' ', text or '')}"
        if self.kind == "phrase":
            return bool(re.search(r"(?<!\w)" + re.escape(self.value) + r"(?!\w)", body, re.IGNORECASE))
        if self.kind == "regex":
            return bool(re.search(self.value, body, re.IGNORECASE))
        if self.kind == "domain":
            wanted = self.value.lower().removeprefix("www.")
            host = hostname(url or "")
            return bool(host) and (host == wanted or host.endswith("." + wanted))
        return False


def validate_rule(kind: str, value: str, reason: str, applies_to: str = "story") -> str | None:
    if kind not in RULE_KINDS:
        return f"rule kind must be one of {', '.join(RULE_KINDS)}"
    if applies_to not in RULE_APPLIES:
        return f"applies_to must be one of {', '.join(RULE_APPLIES)}"
    if not (value or "").strip():
        return "the rule needs a value"
    if not (reason or "").strip():
        return "every rule needs a reason"
    if kind == "regex":
        try:
            re.compile(value)
        except re.error as exc:
            return f"invalid regex: {exc}"
    return None


class RuleSet:
    def __init__(self, rules: list[Rule] | None = None, path: Path | None = None) -> None:
        self.rules = list(rules or [])
        self.path = path

    @classmethod
    def load(cls, evals_dir: Path | str | None = None) -> RuleSet:
        path = evals_dir_from_env(str(evals_dir) if evals_dir else None) / "rules.json"
        if not path.exists():
            return cls([], path)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ConfigError(f"{path} is not valid JSON: {exc}") from exc
        items = raw.get("rules") if isinstance(raw, dict) else []
        return cls([Rule.from_dict(item) for item in items or [] if isinstance(item, dict)], path)

    def save(self) -> None:
        if self.path is None:
            raise ConfigError("this rule set has no file")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"rules": [rule.to_dict() for rule in self.rules]}
        temporary = self.path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        temporary.replace(self.path)

    def add(
        self,
        kind: str,
        value: str,
        reason: str,
        *,
        applies_to: str = "story",
        origin: str = "manual",
        note: str = "",
        when: datetime | None = None,
    ) -> Rule:
        problem = validate_rule(kind, value, reason, applies_to)
        if problem:
            raise ConfigError(problem)
        value = value.strip()
        for rule in self.rules:
            if rule.kind == kind and rule.value.lower() == value.lower() and rule.applies_to == applies_to:
                raise ConfigError(f"rule {rule.id} already blocks that ({rule.reason})")
        stamp = (when or datetime.now(timezone.utc)).strftime("%Y-%m-%d")
        taken = {rule.id for rule in self.rules}
        number = len(self.rules) + 1
        while f"r{number}" in taken:
            number += 1
        rule = Rule(f"r{number}", kind, value, reason.strip(), stamp, applies_to, origin, note)
        self.rules.append(rule)
        return rule

    def remove(self, rule_id: str) -> Rule:
        for rule in self.rules:
            if rule.id == rule_id:
                self.rules.remove(rule)
                return rule
        raise ConfigError(f"no rule with id {rule_id}")

    def blocked_by(self, headline: str, text: str, url: str, kind: str = "story") -> Rule | None:
        for rule in self.rules:
            if rule.applies_to not in ("any", kind):
                continue
            if rule.matches(headline, text, url):
                return rule
        return None


def is_correction(*texts: str) -> bool:
    return any(_CORRECTION_RE.search(text or "") for text in texts)


def _plain(text: str) -> str:
    return _CREDIT_TAIL_RE.sub("", _URL_RE.sub(" ", text or ""))


def _stem(token: str) -> str:
    return token[:-1] if len(token) > 4 and token.endswith("s") else token


def _key_terms(text: str) -> set[str]:
    return {_stem(token) for token in tokens(_plain(text))}


# A candidate counts as the same story when most of its own key words already
# appear in one posted item, and enough of them do to be more than coincidence.
MIN_SHARED = 4
MIN_CONTAINMENT = 0.6


def duplicate_of_posted(
    posted: list[dict],
    *,
    url: str = "",
    identity: str = "",
    headline: str = "",
    text: str = "",
    before: str = "",
    ignore_tweet_ids: set[str] | None = None,
) -> dict | None:
    """The posted entry this candidate repeats, or None.

    ``before`` limits the comparison to posts made earlier than that timestamp
    (used when replaying history). Corrections are never duplicates.
    """
    if is_correction(headline, text):
        return None
    wanted_url = normalize_url(url)
    candidate = _key_terms(headline or text)
    ignore = ignore_tweet_ids or set()
    for entry in posted:
        if str(entry.get("tweet_id") or "") in ignore:
            continue
        if before and str(entry.get("at") or "") >= before:
            continue
        entry_identity = str(entry.get("identity") or "")
        entry_url = normalize_url(str(entry.get("url") or ""))
        if identity and identity == entry_identity:
            return entry
        if wanted_url and wanted_url in {entry_url, normalize_url(entry_identity)}:
            return entry
        if entry_identity.startswith("reply:"):
            continue
        if len(candidate) >= MIN_SHARED:
            shared = candidate & _key_terms(str(entry.get("text") or ""))
            if len(shared) >= MIN_SHARED and len(shared) / len(candidate) >= MIN_CONTAINMENT:
                return entry
    return None
