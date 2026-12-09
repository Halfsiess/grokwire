"""The approval queue.

Nothing is posted until a check passes: 280 weighted characters, a "via"
credit, and the original source link still in the text. Auto mode is opt-in.
The interval limit applies to auto mode. The daily cap applies to every post.
"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import subprocess
import tempfile
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from grokwire.config import PostingConfig
from grokwire.errors import ConfigError, EditorAbort, XApiError
from grokwire.filters import RuleSet, duplicate_of_posted
from grokwire.models import StockSnapshot, Story
from grokwire.quality import DRAFTABLE_QUALITIES
from grokwire.store import QueueItem, StateStore
from grokwire.textutil import check_post, sanitize, weighted_length
from grokwire.urls import normalize_url
from grokwire.xpost.compose import compose_story, credit_for_name
from grokwire.xpost.stocktag import add_stock_tag, is_stock_story, stock_tag

MODES = ("approve", "dry-run", "auto")
REPLY_DAILY_CAP = 15
FEEDBACK_STATUSES = frozenset({"rejected", "skipped", "denied", "dropped"})


def resolve_mode(explicit: str | None = None, env: str | None = None) -> str:
    if explicit:
        mode = explicit
    elif env:
        mode = env.strip().lower()
    else:
        mode = "approve"
    if mode not in MODES:
        raise ConfigError("posting mode must be approve, dry-run, or auto")
    return mode


def story_identity(story: Story) -> str:
    return story.identity or normalize_url(story.url)


def _new_id(identity: str, created: str, taken: set[str]) -> str:
    digest = hashlib.sha256(f"{identity}|{created}".encode("utf-8")).hexdigest()
    for size in (8, 12, 16):
        candidate = digest[:size]
        if candidate not in taken:
            return candidate
    return digest[:20]


def tracked(items: list[QueueItem], identity: str, headline: str) -> bool:
    from grokwire.urls import titles_similar

    for item in items:
        if (item.identity or normalize_url(item.url)) == identity:
            return True
        if item.headline and titles_similar(item.headline, headline):
            return True
    return False


def draft_stories(
    stories: list[Story],
    *,
    mode: str,
    store: StateStore,
    posting: PostingConfig,
    client=None,
    poster=None,
    when: datetime | None = None,
    include_rumors: bool = False,
    limit: int = 5,
    stock: StockSnapshot | None = None,
    rules: RuleSet | None = None,
    reviewer=None,
) -> list[str]:
    """Draft posts. Stock-related stories get a `$TSLA price (change)` tag from `stock`."""
    when = when or datetime.now(timezone.utc)
    tag = stock_tag(stock)
    queue = store.load_queue()
    posted = store.posted_identities()
    posted_entries = store.load_posted()
    messages: list[str] = []
    drafted = 0
    for story in stories:
        if drafted >= limit:
            break
        if story.confidence not in DRAFTABLE_QUALITIES and not include_rumors:
            continue
        identity = story_identity(story)
        if not identity:
            continue
        if identity in posted or tracked(queue, identity, story.headline):
            messages.append(f"already tracked: {story.headline}")
            continue
        repeat = duplicate_of_posted(
            posted_entries, url=story.url, identity=identity, headline=story.headline, text=story.summary
        )
        if repeat:
            messages.append(f"already posted (tweet {repeat.get('tweet_id')}): {story.headline}")
            continue
        if rules is not None:
            rule = rules.blocked_by(story.headline, story.summary, story.url)
            if rule:
                messages.append(f"blocked by rule {rule.id} ({rule.reason}): {story.headline}")
                continue
        text = compose_story(story, client)
        if tag and is_stock_story(story):
            text = add_stock_tag(text, tag, story.url)
        problem = check_post(text, story.url)
        if problem:
            messages.append(f"could not draft {story.headline}: {problem}")
            continue
        credit = credit_for_name(story.source)
        if mode == "dry-run":
            messages.append(text)
            drafted += 1
            continue
        if mode == "approve":
            created = when.strftime("%Y-%m-%dT%H:%M:%SZ")
            item = QueueItem(
                id=_new_id(identity, created, {entry.id for entry in queue}),
                status="pending",
                text=text,
                url=story.url,
                credit=credit,
                headline=story.headline,
                region=story.region,
                created_at=created,
                identity=identity,
            )
            queue.append(item)
            messages.append(f"queued {item.id}: {story.headline}")
            messages.extend(_attach_review(item, reviewer, story.summary))
            drafted += 1
            continue
        result = _commit_text(
            text,
            url=story.url,
            identity=identity,
            poster=poster,
            store=store,
            posting=posting,
            mode="auto",
            when=when,
        )
        messages.append(result)
        drafted += 1
    if mode == "approve":
        store.save_queue(queue)
    if drafted == 0 and not messages:
        messages.append("nothing new to draft")
    return messages


def _attach_review(item: QueueItem, reviewer, summary: str = "") -> list[str]:
    """Run the advisory reviewer on a new draft. Any failure leaves the item exactly as drafted."""
    if reviewer is None:
        return []
    from grokwire.ai import review_line

    try:
        review, note = reviewer(item, summary)
    except Exception as exc:  # a reviewer bug must never lose a draft
        return [f"  AI review failed ({type(exc).__name__})"]
    if review:
        item.ai_review = review
        return ["  " + review_line(review)]
    return ["  " + note] if note else []


def _commit_text(
    text: str,
    *,
    url: str,
    identity: str,
    poster,
    store: StateStore,
    posting: PostingConfig,
    mode: str,
    when: datetime,
    in_reply_to: str | None = None,
) -> str:
    if poster is None:
        raise ConfigError("no X client is configured")
    if store.already_posted(identity):
        return "not posted: this reply was already sent" if in_reply_to else "not posted: this story was already posted"
    block = store.block_reason(
        when,
        mode=mode,
        daily_cap=REPLY_DAILY_CAP if in_reply_to else posting.daily_cap,
        min_seconds=posting.min_seconds_between_posts,
        reply=bool(in_reply_to),
    )
    if block:
        return f"not posted: {block}"
    tweet_id = poster(text, in_reply_to=in_reply_to) if in_reply_to else poster(text)
    store.record_post(identity, url, text, str(tweet_id), when)
    return f"posted {tweet_id}"


def manual_identity(text: str, when: datetime) -> str:
    """'manual:<slug>-<timestamp>' for a one-off post written by hand."""
    plain = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii").lower()
    words = re.findall(r"[a-z0-9]+", plain)
    slug = ""
    for word in words:
        candidate = f"{slug}-{word}" if slug else word
        if len(candidate) > 40:
            break
        slug = candidate
    stamp = when.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"manual:{slug}-{stamp}" if slug else f"manual:{stamp}"


def post_manual(
    text: str,
    source_url: str,
    poster,
    store: StateStore,
    posting: PostingConfig,
    *,
    yes: bool,
    when: datetime | None = None,
) -> str:
    """Post a one-off news post written by hand, after the same checks as the queue.

    Without yes, nothing is sent. The daily cap still applies.
    """
    when = when or datetime.now(timezone.utc)
    text = sanitize(text or "").strip("\n")
    problem = check_post(text, source_url)
    if problem:
        return f"not posted: {problem}"
    if not yes:
        return "not posted: pass --yes after you review the text above"
    return _commit_text(
        text,
        url=source_url,
        identity=manual_identity(text, when),
        poster=poster,
        store=store,
        posting=posting,
        mode="approve",
        when=when,
    )


def find_item(items: list[QueueItem], item_id: str) -> QueueItem:
    for item in items:
        if item.id == item_id:
            return item
    raise ConfigError(f"no queued post with id {item_id}")


def set_status(
    store: StateStore,
    item_id: str,
    status: str,
    *,
    reason: str = "",
    duplicate_of: str = "",
    evals_dir=None,
    block: str = "",
) -> str:
    """Change a queued item's status.

    The learning edge: rejecting or skipping a draft appends it to the eval set
    (``evals/stories.jsonl``) with the reason, when ``evals_dir`` is given.
    ``block`` also adds a phrase rule so the same kind of story is not drafted again.
    Restoring a draft takes its junk case back out.
    """
    items = store.load_queue()
    item = find_item(items, item_id)
    if item.status == "posted":
        return f"{item_id} was already posted"
    previous = item.status
    item.status = status
    if reason:
        item.reason = reason.strip()
    store.save_queue(items)
    message = f"{status} {item_id}"
    if evals_dir is not None:
        from grokwire import evals as evals_module

        if status in FEEDBACK_STATUSES:
            case = evals_module.record_feedback(evals_dir, item, reason=reason, duplicate_of=duplicate_of)
            message += f" (added to the eval set as {case.id}: {case.reason})"
            if block:
                rules = RuleSet.load(evals_dir)
                try:
                    rule = rules.add(
                        "phrase",
                        block,
                        reason or f"{status} draft {item_id}",
                        applies_to="reply" if item.kind == "reply" else "story",
                        origin="feedback",
                    )
                except ConfigError as exc:
                    message += f"; no new rule: {exc}"
                else:
                    rules.save()
                    message += f"; blocking phrase {block!r} as rule {rule.id}"
        elif status == "pending" and previous in FEEDBACK_STATUSES:
            if evals_module.forget_feedback(evals_dir, item_id):
                message += " (removed from the eval set)"
    return message


def approve_item(
    store: StateStore,
    item_id: str,
    editor,
    poster,
    posting: PostingConfig,
    *,
    confirm,
    when: datetime | None = None,
) -> str:
    """Edit, re-check, then post. A failed check leaves the item pending."""
    when = when or datetime.now(timezone.utc)
    items = store.load_queue()
    item = find_item(items, item_id)
    if item.status != "pending":
        return f"{item_id} is {item.status}, not pending"
    try:
        edited = editor(item.text if item.kind == "story" else item.text)
    except EditorAbort as exc:
        return f"not posted: {exc}"
    edited = (edited or "").strip("\n")
    if item.kind == "thread":
        return _approve_thread(store, items, item, edited, poster, posting, confirm, when)
    if item.kind == "reply":
        return _approve_reply(store, items, item, edited, poster, posting, confirm, when)
    problem = check_post(edited, item.url)
    if problem:
        return f"not posted: {problem}"
    if not confirm(edited):
        return "not posted: left in the queue"
    result = _commit_text(
        edited,
        url=item.url,
        identity=item.identity or normalize_url(item.url),
        poster=poster,
        store=store,
        posting=posting,
        mode="approve",
        when=when,
    )
    if result.startswith("posted"):
        item.text = edited
        item.status = "posted"
        item.error = ""
        store.save_queue(items)
    else:
        item.error = result
        store.save_queue(items)
    return result


def _approve_reply(store, items, item, edited, poster, posting, confirm, when) -> str:
    """Replies are checked as replies: no source credit is required, and they go out with reply.in_reply_to_tweet_id."""
    from grokwire.xpost.replies import api_block_message, check_reply

    if not item.in_reply_to:
        return "not posted: this reply draft has no target post id"
    problem = check_reply(edited)
    if problem:
        return f"not posted: {problem}"
    if not confirm(edited):
        return "not posted: left in the queue"
    try:
        result = _commit_text(
            edited,
            url=item.target_url or item.url,
            identity=item.identity or f"reply:{item.in_reply_to}",
            poster=poster,
            store=store,
            posting=posting,
            mode="approve",
            when=when,
            in_reply_to=item.in_reply_to,
        )
    except XApiError as exc:
        result = "not posted: " + api_block_message(item, exc)
    if result.startswith("posted"):
        item.text = edited
        item.status = "posted"
        item.error = ""
    else:
        item.error = result
    store.save_queue(items)
    return result


def _approve_thread(store, items, item, edited, poster, posting, confirm, when) -> str:
    parts = split_thread(edited)
    metas = item.thread or []
    problem = check_thread(parts, metas)
    if problem:
        return f"not posted: {problem}"
    if not confirm(edited):
        return "not posted: left in the queue"
    start = item.posted_count
    for index, text in enumerate(parts):
        if index < start:
            continue
        meta = metas[index]
        result = _commit_text(
            text,
            url=str(meta.get("url") or ""),
            identity=str(meta.get("identity") or normalize_url(str(meta.get("url") or "")) or f"thread:{item.id}:{index}"),
            poster=poster,
            store=store,
            posting=posting,
            mode="approve",
            when=when,
        )
        if not result.startswith("posted"):
            item.posted_count = index
            item.error = result
            item.text = join_thread(parts)
            store.save_queue(items)
            return result
        item.posted_count = index + 1
        store.save_queue(items)
    item.text = join_thread(parts)
    item.status = "posted"
    item.error = ""
    store.save_queue(items)
    return "posted thread"


def split_thread(text: str) -> list[str]:
    return [part.strip("\n") for part in (text or "").split("\n---\n")]


def join_thread(parts: list[str]) -> str:
    return "\n---\n".join(parts)


def check_thread(parts: list[str], metas: list[dict]) -> str | None:
    if len(parts) != len(metas):
        return "keep the same number of posts, separated by a line containing only ---"
    known = set()
    for meta in metas:
        url = str(meta.get("url") or "")
        if url:
            known.add(normalize_url(url))
    for text, meta in zip(parts, metas):
        if weighted_length(text) > 280:
            return f"over the 280-character limit ({weighted_length(text)})"
        kind = str(meta.get("kind") or "story")
        if kind == "story":
            problem = check_post(text, str(meta.get("url") or ""))
            if problem:
                return problem
        else:
            from grokwire.urls import extract_urls

            for url in extract_urls(text):
                if normalize_url(url) not in known:
                    return "a framing post contains a link that was not in the recap"
    return None


def format_queue(items: list[QueueItem]) -> str:
    if not items:
        return "Queue is empty."
    lines = []
    for item in items:
        length = weighted_length(item.text)
        if item.kind == "reply":
            where = "api" if item.api_replyable else "browser"
            preview = sanitize(f"[reply -> @{item.target_author}, send via {where}] {item.text}").replace("\n", " ")
        else:
            preview = sanitize(item.headline or item.text).replace("\n", " ")
        if len(preview) > 72:
            preview = preview[:71] + "…"
        lines.append(f"{item.id}  {item.status:<9} {length:>3}/280  {preview}")
        if item.ai_review:
            from grokwire.ai import review_line

            lines.append("    " + review_line(item.ai_review))
    return "\n".join(lines)


def edit_in_editor(text: str, program: str | None = None) -> str:
    command = program or os.environ.get("EDITOR") or os.environ.get("VISUAL")
    if not command:
        if os.isatty(0):
            return edit_inline(text)
        raise EditorAbort("set EDITOR, or pass --text / --keep. Refusing to post with no edit step.")
    path = ""
    try:
        with tempfile.NamedTemporaryFile("w+", suffix=".txt", delete=False, encoding="utf-8") as handle:
            handle.write(text)
            path = handle.name
        result = subprocess.run(shlex.split(command) + [path], check=False)
        if result.returncode != 0:
            raise EditorAbort(f"editor exited {result.returncode}")
        return Path(path).read_text(encoding="utf-8")
    finally:
        if path:
            Path(path).unlink(missing_ok=True)


def edit_inline(text: str) -> str:
    print(text)
    print("Type the post you want. End with a line that is only a period.")
    print("A single period keeps the draft. A line that is only 'abort' cancels.")
    lines = []
    while True:
        try:
            line = input()
        except EOFError as exc:
            raise EditorAbort("edit cancelled") from exc
        if line == ".":
            break
        if line == "abort" and not lines:
            raise EditorAbort("edit cancelled")
        lines.append(line)
    if not lines:
        return text
    return "\n".join(lines)
