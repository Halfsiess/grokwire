---
name: Agent eval set and learning edge
description: >-
  Use when an agent or bot that drafts content (posts, replies, reports) needs
  an eval set of past good and junk outputs, a deterministic pass/fail check,
  and a way for every rejection to become a permanent rule so the same mistake
  isn't repeated.
---
# Agent eval set and learning edge

Goal: a check that can actually fail without a human watching (not "the output looks good"), plus a feedback path where every rejected or dropped output becomes a permanent constraint.

## 1. Seed the eval set from real history
- GOOD cases: outputs that were approved and published. Include id, text, source, and engagement if stored.
- JUNK cases: drafts that were rejected, skipped, denied, deleted, or dropped as duplicates. Record the reason when known, otherwise write "no reason recorded".
- Add decisions made outside the system (e.g. "dropped as duplicate of X", "deleted for missing source") by hand.
- Store as JSONL, one case per line, with label, reason, and date. Keep it in the repo, not in runtime state.

## 2. Build a deterministic eval command
- Run the system's real filters and checks against every case: format/length rules, required fields (e.g. source credit), dedupe against published and dropped items, and blocklist rules.
- No paid model calls by default. Put any model-based check behind an explicit `--live` flag and don't run it unasked.
- Print a pass/fail table and a score. Good cases must pass (no false positives) and junk cases must be blocked.
- Keep a baseline of known gaps so the run only fails on regressions. Offer a `--strict` mode where any failure exits non-zero, and `--update-baseline`.

## 3. Close the learning edge
- Hook every reject/skip/drop command so it appends the draft to the eval set as junk, with `--reason`, optional `--duplicate-of ID`, and optional `--block PHRASE`, which also writes a rule.
- Interactive review asks "Why?" on reject or skip.
- Keep a durable rules file (phrase, regex, or domain, scoped to story/reply/any) that the drafting step actually reads before drafting. Add `add-rule`, `remove-rule`, and `rules` commands.
- A restore/undo command removes the case again.
- Never invent rules silently. Label any inferred rule "confirm or remove" and ask the owner to confirm it.

## 4. Verify and ship
- Back up runtime state first. Confirm the state files are unchanged afterward.
- Add unit tests for the eval, the rules, and the feedback hooks. Run the full test suite.
- Before pushing, confirm that env files, tokens, and runtime state are gitignored and that the diff has no secrets.
- Report: cases seeded (good/junk), score, the failing cases grouped by cause, the exact commands, and the limitations.

## 5. Iterate
- Treat each failing junk case as a gap. Fix it with a rule or a better filter, re-run, then update the baseline.
- Any new rejection that no rule catches shows up as a regression until a rule is added.
