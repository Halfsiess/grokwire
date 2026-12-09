"""grokwire command line. Approval is the default; auto posting is opt-in."""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from grokwire import TAGLINE
from grokwire import evals as evals_module
from grokwire.ai import review_line
from grokwire.breaking import pull_once, render_alert, story_from_alert
from grokwire.config import AppConfig, load_config, posting_label, write_default_config
from grokwire.digest import build_digest, digest_from_fixture
from grokwire.dotenv import load_dotenv
from grokwire.filters import RuleSet, evals_dir_from_env, validate_rule
from grokwire.errors import ConfigError, EditorAbort, GrokError, XApiError
from grokwire.grok import DEFAULT_MODEL, GrokClient
from grokwire.http import urllib_transport
from grokwire.recap import build_thread, grok_rewriter, load_week, polish_thread
from grokwire.render import render_html, render_markdown, render_terminal
from grokwire.sources import collect_sources
from grokwire.sources.youtube import collect_creator_stories
from grokwire.stock import fetch_stock
from grokwire.store import QueueItem, StateStore
from grokwire.textutil import check_post, sanitize, weighted_length
from grokwire.xpost.client import auth_mode, make_poster
from grokwire.xpost.workflow import (
    approve_item,
    draft_stories,
    edit_in_editor,
    format_queue,
    join_thread,
    post_manual,
    resolve_mode,
    set_status,
)

_POSTING_HELP = (
    "Default mode is approve: drafts go to a queue and nothing is posted "
    "until you edit and confirm. --dry-run only prints. --auto posts without the queue."
)


def _feedback_args(command) -> None:
    command.add_argument("id")
    command.add_argument("--reason", default="", help="why; recorded with the eval case")
    command.add_argument("--duplicate-of", default="", metavar="TWEET_ID", help="the posted tweet this repeats")
    command.add_argument("--block", default="", metavar="PHRASE", help="also block drafts that mention this phrase")


def _ai_review_flag(command) -> None:
    command.add_argument(
        "--no-ai-review",
        action="store_true",
        help="skip the advisory Grok pre-check of new drafts (also off when ai_review.enabled is false)",
    )


def _reviewer(args, config, store):
    """The advisory pre-check for new drafts, or None when it is off or cannot run."""
    if getattr(args, "no_ai_review", False) or not config.ai_review.enabled:
        return None
    from grokwire.ai import make_reviewer

    return make_reviewer(store)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="grokwire", description=TAGLINE)
    parser.add_argument("--state-dir", default=os.environ.get("GROKWIRE_STATE_DIR", ".grokwire"))
    parser.add_argument("--config", default=None)
    parser.add_argument("--evals-dir", default=None, help="eval set and block rules (default evals, or GROKWIRE_EVALS_DIR)")
    sub = parser.add_subparsers(dest="command", required=True)

    digest = sub.add_parser("digest", help="build today's brief")
    digest.add_argument("--md", help="write Markdown to this path")
    digest.add_argument("--html", help="write a static HTML page to this path")
    digest.add_argument("--fixture", help="render a saved sample instead of calling the API")
    digest.add_argument("--model", default=None)
    digest.add_argument("--no-sources", action="store_true")
    digest.add_argument("--no-search", action="store_true")
    digest.add_argument("--no-x-search", action="store_true")
    digest.add_argument("--no-archive", action="store_true")
    digest.add_argument("--no-color", action="store_true")
    digest.add_argument("--verbose", action="store_true")
    digest.set_defaults(func=cmd_digest)

    watch = sub.add_parser("watch", help="poll sources and score breaking items")
    watch.add_argument("--once", action="store_true", help="poll one time and exit")
    watch.add_argument("--interval", type=int, default=None)
    watch.add_argument("--min-score", type=int, default=None)
    watch.add_argument("--dry-run", action="store_true")
    watch.add_argument("--auto", action="store_true")
    watch.add_argument("--no-queue", action="store_true", help="print alerts only; do not draft posts")
    watch.add_argument("--include-rumors", action="store_true")
    _ai_review_flag(watch)
    watch.set_defaults(func=cmd_watch)

    feeds = sub.add_parser("feeds", help="print the configured source list")
    feeds.set_defaults(func=cmd_feeds)

    config = sub.add_parser("config", help="write grokwire.config.json")
    config_sub = config.add_subparsers(dest="config_cmd", required=True)
    init = config_sub.add_parser("init", help="write the default config if it does not exist")
    init.add_argument("--path", default="grokwire.config.json")
    init.set_defaults(func=cmd_config_init)

    post = sub.add_parser("post", help="draft and approve posts", description=_POSTING_HELP)
    post_sub = post.add_subparsers(dest="post_cmd", required=True)

    listing = post_sub.add_parser("list", help="show the approval queue")
    listing.set_defaults(func=cmd_post_list)

    review = post_sub.add_parser("review", help="walk pending posts: edit, approve, reject, or skip")
    review.add_argument("--yes", action="store_true")
    review.set_defaults(func=cmd_post_review)

    approve = post_sub.add_parser("approve", help="edit one queued post, re-check it, then post")
    approve.add_argument("id")
    approve.add_argument("--text", default=None, help="use this text instead of opening an editor")
    approve.add_argument("--keep", action="store_true", help="approve the draft as queued, after the checks")
    approve.add_argument("--editor", default=None)
    approve.add_argument("--yes", action="store_true", help="post after a passing check without a second prompt")
    approve.set_defaults(func=cmd_post_approve)

    reject = post_sub.add_parser("reject", help="drop a queued post (it joins the eval set as junk)")
    _feedback_args(reject)
    reject.set_defaults(func=lambda args: _status_cmd(args, "rejected"))

    skip = post_sub.add_parser("skip", help="set a queued post aside without posting (it joins the eval set as junk)")
    _feedback_args(skip)
    skip.set_defaults(func=lambda args: _status_cmd(args, "skipped"))

    restore = post_sub.add_parser("restore", help="put a skipped post back in the queue")
    restore.add_argument("id")
    restore.set_defaults(func=lambda args: _status_cmd(args, "pending"))

    draft = post_sub.add_parser("draft", help="draft posts from the latest brief")
    draft.add_argument("--dry-run", action="store_true")
    draft.add_argument("--auto", action="store_true")
    draft.add_argument("--include-rumors", action="store_true")
    draft.add_argument("--limit", type=int, default=5)
    draft.add_argument("--no-grok", action="store_true", help="use the template instead of asking Grok to word the post")
    _ai_review_flag(draft)
    draft.set_defaults(func=cmd_post_draft)

    ai_review = post_sub.add_parser(
        "ai-review",
        help="advisory Grok pre-check of queued drafts (flags duplicates, Rivian/Lucid, off-topic, unsupported claims)",
        description="Saves an ai_review note on each draft. It never edits, approves or posts anything.",
    )
    ai_review.add_argument("ids", nargs="*", help="queue ids to review; omit to review every pending draft")
    ai_review.add_argument("--force", action="store_true", help="redo drafts that already have a review")
    ai_review.add_argument("--dry-run", action="store_true", help="show the reviews without saving them")
    ai_review.set_defaults(func=cmd_post_ai_review)

    manual = post_sub.add_parser(
        "manual",
        help="post a one-off news post written by hand, after the same checks (needs --yes)",
    )
    manual.add_argument("--text", required=True, help="the full post text, including 'via <source> <url>'")
    manual.add_argument("--source-url", required=True, help="the source link, which must appear in --text")
    manual.add_argument("--yes", action="store_true", help="actually post; without it the text is printed and nothing is sent")
    manual.set_defaults(func=cmd_post_manual)

    _add_eval_parser(sub)

    recap = sub.add_parser("recap", help="weekly thread from archived briefs (dry-run unless you say otherwise)")
    recap.add_argument("--days", type=int, default=7)
    recap.add_argument("--queue", action="store_true", help="add the thread to the approval queue")
    recap.add_argument("--auto", action="store_true", help="post the thread now; opt-in")
    recap.add_argument("--polish", action="store_true", help="ask Grok to tighten wording; rejected if a source link disappears")
    recap.set_defaults(func=cmd_recap)

    reply = sub.add_parser(
        "reply",
        help="draft replies to big Tesla/SpaceX/xAI accounts for your approval",
        description="Drafts are queued as kind 'reply' and never sent until you run: grokwire post approve ID",
    )
    reply_sub = reply.add_subparsers(dest="reply_cmd", required=True)
    reply_draft = reply_sub.add_parser("draft", help="find fresh high-signal posts and queue up to 3 replies")
    reply_draft.add_argument("--limit", type=int, default=3, help="most replies to queue (default 3)")
    reply_draft.add_argument("--max-age-hours", type=float, default=3.0)
    reply_draft.add_argument("--accounts", default=None, help="comma-separated handles to watch instead of the default list")
    reply_draft.add_argument("--dry-run", action="store_true", help="print the drafts and do not queue them")
    _ai_review_flag(reply_draft)
    reply_draft.set_defaults(func=cmd_reply_draft)
    reply_mark = reply_sub.add_parser("mark-posted", help="record a reply you posted by hand in the browser")
    reply_mark.add_argument("id")
    reply_mark.add_argument("--tweet-id", default="", help="id of the reply you posted, if you have it")
    reply_mark.set_defaults(func=cmd_reply_mark_posted)

    analytics = sub.add_parser("analytics", help="@GrokWire follower change, post metrics, and data-driven hints (read-only)")
    analytics.add_argument("--days", type=int, default=7)
    analytics.add_argument("--no-save", action="store_true", help="do not store a follower snapshot")
    analytics.add_argument("--json", action="store_true", help="print a JSON summary")
    analytics.set_defaults(func=cmd_analytics)

    profile = sub.add_parser("profile", help="read @GrokWire's bio and pin, list bio options (read-only; changes nothing)")
    profile.set_defaults(func=cmd_profile)

    auth = sub.add_parser("auth", help="show which X sign-in GrokWire will post with")
    auth_sub = auth.add_subparsers(dest="auth_cmd", required=True)
    auth_status = auth_sub.add_parser("status", help="print the active X auth mode and the signed-in account")
    auth_status.set_defaults(func=cmd_auth_status)
    auth_import = auth_sub.add_parser(
        "import", help="copy an OAuth 2.0 tokens file into the configured location (mode 600)"
    )
    auth_import.add_argument("path", help="tokens JSON written by the OAuth 2.0 sign-in")
    auth_import.set_defaults(func=cmd_auth_import)
    return parser


def _state(args) -> StateStore:
    return StateStore(Path(args.state_dir))


def _config(args) -> AppConfig:
    path = Path(args.config) if args.config else None
    return load_config(path)


def _write(path: str | None, text: str) -> None:
    if not path:
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def cmd_digest(args) -> int:
    if args.fixture:
        digest = digest_from_fixture(args.fixture)
    else:
        config = _config(args)
        model = args.model or os.environ.get("XAI_MODEL") or DEFAULT_MODEL
        client = GrokClient(
            os.environ.get("XAI_API_KEY", ""),
            model=model,
            base_url=os.environ.get("XAI_BASE_URL") or "https://api.x.ai/v1",
            reasoning_effort=os.environ.get("XAI_REASONING_EFFORT") or "",
        )
        if args.no_sources:
            items, notes = [], []
        else:
            items, notes = collect_sources(
                config,
                urllib_transport,
                youtube_key=os.environ.get("YOUTUBE_API_KEY", ""),
            )
        stock = fetch_stock(urllib_transport)
        digest = build_digest(
            config,
            client,
            source_items=items,
            source_notes=notes,
            stock=stock,
            search=not args.no_search,
            x_search=not args.no_x_search,
        )
        if not args.no_archive:
            _state(args).archive_digest(digest)
    color = sys.stdout.isatty() and not args.no_color
    print(render_terminal(digest, color=color))
    _write(args.md, render_markdown(digest))
    _write(args.html, render_html(digest))
    if args.verbose:
        for line in digest.dropped:
            print(line, file=sys.stderr)
    return 0


def _mode_from_flags(args) -> str:
    explicit = None
    if getattr(args, "auto", False) and getattr(args, "dry_run", False):
        raise ConfigError("choose only one of --auto and --dry-run")
    if getattr(args, "auto", False):
        explicit = "auto"
    elif getattr(args, "dry_run", False):
        explicit = "dry-run"
    return resolve_mode(explicit, os.environ.get("GROKWIRE_POST_MODE"))


def _poster():
    # OAuth 2.0 user token when a tokens file is configured, otherwise OAuth 1.0a.
    return make_poster()


def _maybe_client(skip: bool):
    if skip:
        return None
    key = os.environ.get("XAI_API_KEY", "").strip()
    if not key:
        return None
    return GrokClient(
        key,
        model=os.environ.get("XAI_MODEL") or DEFAULT_MODEL,
        base_url=os.environ.get("XAI_BASE_URL") or "https://api.x.ai/v1",
        reasoning_effort=os.environ.get("XAI_REASONING_EFFORT") or "",
    )


def cmd_watch(args) -> int:
    config = _config(args)
    mode = _mode_from_flags(args)
    store = _state(args)
    interval = args.interval or config.watch.interval_seconds
    client = _maybe_client(False)

    def once() -> None:
        items, notes = collect_sources(
            config,
            urllib_transport,
            youtube_key=os.environ.get("YOUTUBE_API_KEY", ""),
        )
        for note in notes:
            print(note, file=sys.stderr)
        stock = fetch_stock(urllib_transport)
        alerts, seen = pull_once(
            config,
            items,
            stock,
            store.seen(),
            client=client,
            min_score=args.min_score,
        )
        store.mark_seen(seen)
        if not alerts:
            print("No breaking items at the threshold.")
            return
        for alert in alerts:
            print(render_alert(alert))
            print()
        if args.no_queue:
            return
        messages = draft_stories(
            [story_from_alert(alert) for alert in alerts],
            mode=mode,
            store=store,
            posting=config.posting,
            client=client,
            poster=_poster() if mode == "auto" else None,
            include_rumors=args.include_rumors,
            limit=8,
            stock=stock,
            rules=RuleSet.load(args.evals_dir),
            reviewer=_reviewer(args, config, store) if mode == "approve" else None,
        )
        for message in messages:
            print(message)

    once()
    if args.once:
        return 0
    while True:
        time.sleep(interval)
        once()


def cmd_feeds(args) -> int:
    config = _config(args)
    print("RSS")
    for feed in config.feeds:
        print(f"  {feed.region:<16} {feed.language:<6} {feed.name}  {feed.url}")
    print("Reddit")
    for subreddit in config.subreddits:
        print(f"  r/{subreddit}")
    print("YouTube")
    for channel in config.channels:
        marker = "official" if channel.official else "unofficial"
        ident = channel.channel_id or f"@{channel.handle}"
        print(f"  {channel.region:<16} {marker:<12} {channel.name}  {ident}")
    return 0


def cmd_config_init(args) -> int:
    write_default_config(Path(args.path))
    print(f"Wrote {args.path}")
    return 0


def cmd_post_list(args) -> int:
    print(f"Queue for {posting_label(_config(args).posting)}")
    print(format_queue(_state(args).load_queue()))
    return 0


def _status_cmd(args, status: str) -> int:
    print(
        set_status(
            _state(args),
            args.id,
            status,
            reason=getattr(args, "reason", "") or "",
            duplicate_of=getattr(args, "duplicate_of", "") or "",
            evals_dir=evals_dir_from_env(args.evals_dir),
            block=getattr(args, "block", "") or "",
        )
    )
    return 0


def _confirm(args, text: str) -> bool:
    if args.yes:
        return True
    if not sys.stdin.isatty():
        print("not posted: pass --yes after you review, or run this in a terminal", file=sys.stderr)
        return False
    print(text)
    answer = input("Post this? [y/N] ").strip().lower()
    return answer == "y"


def cmd_post_approve(args) -> int:
    config = _config(args)
    if args.text is not None and args.keep:
        raise ConfigError("pass only one of --text and --keep")

    def editor(current: str) -> str:
        if args.text is not None:
            return args.text
        if args.keep:
            return current
        return edit_in_editor(current, args.editor)

    result = approve_item(
        _state(args),
        args.id,
        editor,
        _poster(),
        config.posting,
        confirm=lambda text: _confirm(args, text),
    )
    print(result)
    return 0 if result.startswith("posted") else 1


def cmd_post_review(args) -> int:
    config = _config(args)
    store = _state(args)
    pending = [item for item in store.load_queue() if item.status == "pending"]
    if not pending:
        print("No posts waiting for approval.")
        return 0
    for item in pending:
        while True:
            print(format_queue([item]))
            if item.kind == "reply":
                print(f"Replying to @{item.target_author}: {item.target_url}")
                print(f"  {item.target_text[:200]}")
            print(item.text)
            print("[a]pprove as written  [e]dit  [r]eject  [s]kip  [q]uit")
            try:
                choice = input("> ").strip().lower()
            except EOFError:
                return 0
            if choice in {"q", "quit"}:
                return 0
            if choice in {"s", "skip", "r", "reject"}:
                status = "skipped" if choice in {"s", "skip"} else "rejected"
                try:
                    why = input("Why? (optional, feeds the eval set) > ").strip()
                except EOFError:
                    why = ""
                print(set_status(store, item.id, status, reason=why, evals_dir=evals_dir_from_env(args.evals_dir)))
                break
            if choice in {"a", "approve", "e", "edit"}:

                def editor(current: str, choice=choice) -> str:
                    if choice in {"e", "edit"}:
                        return edit_in_editor(current)
                    return current

                result = approve_item(
                    store,
                    item.id,
                    editor,
                    _poster(),
                    config.posting,
                    confirm=lambda text: _confirm(args, text),
                )
                print(result)
                if result.startswith("posted") or result.startswith("not posted: left"):
                    break
                continue
            print("Choose a, e, r, s, or q.")
    return 0


def cmd_post_manual(args) -> int:
    text = sanitize(args.text or "").strip("\n")
    print(text)
    print(f"({weighted_length(text)}/280)")
    problem = check_post(text, args.source_url)
    if problem:
        print(f"not posted: {problem}")
        return 1
    if not args.yes:
        print("not posted: pass --yes after you review the text above")
        return 1
    config = _config(args)
    result = post_manual(
        text,
        args.source_url,
        _poster(),
        _state(args),
        config.posting,
        yes=True,
    )
    print(result)
    return 0 if result.startswith("posted") else 1


def cmd_post_draft(args) -> int:
    config = _config(args)
    store = _state(args)
    digest = store.latest_digest()
    if digest is None:
        raise ConfigError("no archived brief yet. Run grokwire digest first.")
    mode = _mode_from_flags(args)
    creator_stories, creator_notes = collect_creator_stories(
        config,
        urllib_transport,
        youtube_key=os.environ.get("YOUTUBE_API_KEY", ""),
    )
    for note in creator_notes:
        print(note, file=sys.stderr)
    messages = draft_stories(
        digest.stories() + creator_stories,
        mode=mode,
        store=store,
        posting=config.posting,
        client=_maybe_client(args.no_grok),
        poster=_poster() if mode == "auto" else None,
        include_rumors=args.include_rumors,
        limit=args.limit,
        stock=digest.stock,
        rules=RuleSet.load(args.evals_dir),
        reviewer=_reviewer(args, config, store) if mode == "approve" else None,
    )
    for message in messages:
        print(message)
    if mode == "approve":
        print(f"Nothing was posted to {posting_label(config.posting)}.")
        print("Review the queue with: grokwire post list")
        print(f"Approve with an edit: grokwire post approve ID")
    return 0


def _queue_thread(store: StateStore, posts, when: datetime) -> QueueItem:
    created = when.strftime("%Y-%m-%dT%H:%M:%SZ")
    identity = "thread:" + created
    thread = []
    for index, post in enumerate(posts):
        part_identity = post.identity or f"{identity}:{index}"
        thread.append(
            {
                "text": post.text,
                "kind": post.kind,
                "url": post.url,
                "identity": part_identity,
            }
        )
    item = QueueItem(
        id=identity.replace(":", "")[-8:],
        status="pending",
        text=join_thread([post.text for post in posts]),
        url=next((post.url for post in posts if post.url), ""),
        credit="",
        headline=f"Weekly thread {posts[0].text[:48]}",
        region="global",
        created_at=created,
        kind="thread",
        thread=thread,
        identity=identity,
    )
    items = store.load_queue()
    taken = {entry.id for entry in items}
    if item.id in taken:
        item.id = (item.id + created[-4:])[:12]
    items.append(item)
    store.save_queue(items)
    return item


def cmd_recap(args) -> int:
    if args.queue and args.auto:
        raise ConfigError("choose only one of --queue and --auto")
    store = _state(args)
    digests = load_week(store, days=args.days)
    posts = build_thread(digests)
    if not posts:
        raise ConfigError("no archived briefs in that window. Run grokwire digest during the week first.")
    if args.polish:
        client = _maybe_client(False)
        if client is None:
            print("Polish skipped: XAI_API_KEY is not set. Showing the sourced thread.", file=sys.stderr)
        else:
            posts = polish_thread(posts, grok_rewriter(client))
    for post in posts:
        print(post.text)
        print("---")
    if not args.queue and not args.auto:
        print("Dry run. Nothing was queued or posted. Use --queue to send the thread for approval.")
        return 0
    if args.queue:
        item = _queue_thread(store, posts, datetime.now(timezone.utc))
        print(f"Queued {item.id}. Edit and approve with: grokwire post approve {item.id}")
        return 0
    config = _config(args)
    poster = _poster()
    when = datetime.now(timezone.utc)
    for post in posts:
        identity = post.identity or f"recap:{post.kind}:{normalize_piece(post.text)}"
        from grokwire.xpost.workflow import _commit_text

        result = _commit_text(
            post.text,
            url=post.url,
            identity=identity,
            poster=poster,
            store=store,
            posting=config.posting,
            mode="auto",
            when=when,
        )
        print(result)
        if not result.startswith("posted"):
            return 1
        when = datetime.now(timezone.utc)
    return 0


def _account_line(username: str) -> str:
    if not username:
        return "Signed in as: unknown (the token file has no user)"
    return f"Signed in as: @{username.lstrip('@')}"


def cmd_reply_draft(args) -> int:
    from grokwire.xpost.replies import draft_replies, load_targets
    from grokwire.xpost.xapi import XReader, explain_error

    store = _state(args)
    client = _maybe_client(False)
    if client is None:
        raise ConfigError("reply drafting needs XAI_API_KEY; a template cannot write a substantive reply")
    targets = (
        [name.strip().lstrip("@") for name in args.accounts.split(",") if name.strip()]
        if args.accounts
        else load_targets(store.root)
    )
    reader = XReader.from_env()
    try:
        result = draft_replies(
            reader=reader,
            client=client,
            store=store,
            targets=targets,
            limit=max(1, min(args.limit, 3)),
            max_age_hours=args.max_age_hours,
            dry_run=args.dry_run,
            reviewer=None if args.dry_run else _reviewer(args, _config(args), store),
        )
    except XApiError as exc:
        print("error: " + explain_error(exc, "tweet.read users.read"), file=sys.stderr)
        return 1
    for note in result.notes:
        print(note)
    for item in result.queued:
        route = "API-sendable" if item.api_replyable else "browser only (author did not mention @GrokWire)"
        print()
        print(f"[{item.id}] reply to @{item.target_author}  {item.target_url}")
        print(f"  their post: {item.target_text[:200]}")
        print(f"  reply ({weighted_length(item.text)}/280, {route}):")
        print(f"  {item.text}")
        if item.ai_review:
            print("  " + review_line(item.ai_review))
    print()
    if args.dry_run:
        print("Dry run: nothing was queued, nothing was posted.")
    else:
        print(f"Queued {len(result.queued)} pending reply draft(s). Nothing was posted to X.")
        print("Review with: grokwire post list     Send with: grokwire post approve ID")
    return 0


def cmd_post_ai_review(args) -> int:
    from grokwire.ai import review_existing

    for line in review_existing(_state(args), args.ids or None, force=args.force, dry_run=args.dry_run):
        print(line)
    print("Advisory only: nothing was edited, approved or posted.")
    return 0


def cmd_reply_mark_posted(args) -> int:
    from grokwire.xpost.replies import mark_replied

    print(mark_replied(_state(args), args.id, args.tweet_id))
    return 0


def cmd_analytics(args) -> int:
    import json as _json

    from grokwire.xpost import analytics
    from grokwire.xpost.xapi import XReader

    store = _state(args)
    reader = XReader.from_env()
    report = analytics.collect(reader, store.root, days=max(1, args.days), save=not args.no_save)
    if args.json:
        print(_json.dumps(analytics.to_json(report), indent=2))
    else:
        print(analytics.render(report))
    return 0


def cmd_profile(args) -> int:
    from grokwire.xpost import profile
    from grokwire.xpost.xapi import XReader

    print(profile.render(profile.fetch_profile(XReader.from_env())))
    return 0


def cmd_auth_status(args) -> int:
    from grokwire.xpost.oauth2 import OAuth2TokenStore, load_tokens

    mode = auth_mode()
    if mode == "oauth2":
        store = OAuth2TokenStore.from_env()
        print("X auth: OAuth 2.0 user token")
        print(f"Token file: {store.path}")
        try:
            tokens = load_tokens(store.path)
        except ConfigError as exc:
            print(f"Problem: {exc}")
            print("Posting will not work until the token file is in place.")
            return 1
        print(_account_line(tokens.username))
        expires = tokens.expires_at()
        if expires is None:
            print("Access token expiry: unknown")
        else:
            when = datetime.fromtimestamp(expires).astimezone()
            state = "expired or near expiry; it will be refreshed before posting" if tokens.needs_refresh(time.time()) else "valid"
            print(f"Access token: {state} (expires {when:%Y-%m-%d %H:%M %Z})")
        print("Refresh token: " + ("present" if tokens.refresh_token else "missing (sign in again with offline.access)"))
        missing = [name for name in ("X_CLIENT_ID", "X_CLIENT_SECRET") if not os.environ.get(name, "").strip()]
        print("Client credentials for refresh: " + ("set" if not missing else "missing " + ", ".join(missing)))
        return 0
    if mode == "oauth1":
        print("X auth: OAuth 1.0a (X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_SECRET)")
        print("Signed in as: whichever account those access tokens belong to")
        print("Apps created on or after Dec 1, 2026 cannot use OAuth 1.0a. Use OAuth 2.0 instead.")
        return 0
    print("X auth: none configured")
    print("Set up OAuth 2.0 (X_CLIENT_ID, X_CLIENT_SECRET, and a tokens file via grokwire auth import),")
    print("or, for older apps, the four OAuth 1.0a keys.")
    return 1


def cmd_auth_import(args) -> int:
    from grokwire.xpost.oauth2 import import_tokens, token_file_from_env

    destination = token_file_from_env()
    tokens = import_tokens(Path(args.path).expanduser(), destination)
    print(f"Imported OAuth 2.0 tokens to {destination} (mode 600)")
    print(_account_line(tokens.username))
    if not tokens.refresh_token:
        print("Warning: no refresh_token in the file. GrokWire cannot refresh it when it expires.")
    return 0


def _add_eval_parser(sub) -> None:
    ev = sub.add_parser(
        "eval",
        help="replay the eval set through GrokWire's real checks (offline); build, add-rule, record",
        description="Without a subcommand: run every case in evals/stories.jsonl and print pass/fail. "
        "Exit 1 on a regression (a failing case that is not in evals/baseline.json).",
    )
    ev.add_argument("--live", action="store_true", help="also ask the xAI model to draft each good story (paid; needs XAI_API_KEY)")
    ev.add_argument("--strict", action="store_true", help="exit 1 on any failing case, known gaps included")
    ev.add_argument("--update-baseline", action="store_true", help="record the current failures as known gaps")
    ev.add_argument("--only-failures", action="store_true", help="print only failing cases")
    ev.set_defaults(func=cmd_eval)
    ev_sub = ev.add_subparsers(dest="eval_cmd", required=False)

    build = ev_sub.add_parser("build", help="seed evals/stories.jsonl from posted.json, queue.json and known decisions")
    build.add_argument("--no-known", action="store_true", help="skip the built-in Dec 8 decisions")
    build.set_defaults(func=cmd_eval_build)

    add_rule = ev_sub.add_parser("add-rule", help="add a block rule that drafting reads; needs a reason")
    add_rule.add_argument("value", help="the phrase, regex, or domain to block")
    add_rule.add_argument("--reason", required=True)
    add_rule.add_argument("--kind", choices=("phrase", "regex", "domain"), default="phrase")
    add_rule.add_argument("--applies-to", choices=("story", "reply", "any"), default="story")
    add_rule.set_defaults(func=cmd_eval_add_rule)

    rules = ev_sub.add_parser("rules", help="list the block rules")
    rules.set_defaults(func=cmd_eval_rules)

    remove = ev_sub.add_parser("remove-rule", help="delete a block rule by id")
    remove.add_argument("id")
    remove.set_defaults(func=cmd_eval_remove_rule)

    record = ev_sub.add_parser("record", help="add a decision made outside the queue (a dropped duplicate, a deleted post)")
    record.add_argument("--label", choices=("good", "junk"), default="junk")
    record.add_argument("--headline", default="")
    record.add_argument("--text", default="")
    record.add_argument("--url", default="")
    record.add_argument("--reason", required=True)
    record.add_argument("--date", default=None, help="YYYY-MM-DD (default today, UTC)")
    record.add_argument("--duplicate-of", default="", metavar="TWEET_ID")
    record.add_argument("--tweet-id", default="")
    record.add_argument("--expect", choices=("check_post", "rules", "dedupe"), default="")
    record.add_argument("--id", default="")
    record.set_defaults(func=cmd_eval_record)


def cmd_eval_build(args) -> int:
    store = _state(args)
    evals_dir = evals_dir_from_env(args.evals_dir)
    cases, added = evals_module.build_cases(store, evals_dir, known=not args.no_known)
    path = evals_module.save_cases(cases, evals_dir)
    good = sum(1 for case in cases if case.label == "good")
    print(f"wrote {path}: {len(cases)} cases ({good} good, {len(cases) - good} junk)")
    print(f"added this run: {added['good']} good, {added['junk']} junk")
    return 0


def cmd_eval(args) -> int:
    if getattr(args, "eval_cmd", None):
        return args.func(args)
    store = _state(args)
    evals_dir = evals_dir_from_env(args.evals_dir)
    cases = evals_module.load_cases(evals_dir)
    if not cases:
        raise ConfigError(f"no cases in {evals_module.stories_path(evals_dir)}. Run: grokwire eval build")
    rules = RuleSet.load(evals_dir)
    posted = store.load_posted()
    results = evals_module.run_eval(cases, posted, rules)
    shown = [r for r in results if not r.passed] if args.only_failures else results
    if shown:
        print(evals_module.format_table(shown))
        print()
    baseline = evals_module.load_baseline(evals_dir)
    if args.update_baseline:
        failing = {r.case.id for r in results if not r.passed}
        path = evals_module.save_baseline(failing, evals_dir)
        print(f"baseline updated: {len(failing)} known gaps in {path}")
        baseline = failing
    summary = evals_module.summarize(results, baseline)
    print(evals_module.format_summary(summary))
    live_failed = 0
    if args.live:
        key = os.environ.get("XAI_API_KEY", "")
        if not key:
            raise ConfigError("--live needs XAI_API_KEY (this calls the xAI API and is billed)")
        client = GrokClient(
            key,
            model=os.environ.get("XAI_MODEL") or DEFAULT_MODEL,
            base_url=os.environ.get("XAI_BASE_URL") or "https://api.x.ai/v1",
            reasoning_effort=os.environ.get("XAI_REASONING_EFFORT") or "",
        )
        problems = evals_module.live_check(cases, client, posted, rules)
        live_failed = len(problems)
        print(f"live: {live_failed} model draft(s) failed the checks")
        for case_id, problem in problems:
            print(f"  {case_id}: {problem}")
    if summary.regressions or live_failed or (args.strict and summary.failures):
        return 1
    return 0


def cmd_eval_add_rule(args) -> int:
    problem = validate_rule(args.kind, args.value, args.reason, args.applies_to)
    if problem:
        raise ConfigError(problem)
    evals_dir = evals_dir_from_env(args.evals_dir)
    rules = RuleSet.load(evals_dir)
    rule = rules.add(args.kind, args.value, args.reason, applies_to=args.applies_to)
    rules.save()
    print(f"added {rule.id}: {rule.kind} {rule.value!r} ({rule.reason}) -> {rules.path}")
    return 0


def cmd_eval_rules(args) -> int:
    rules = RuleSet.load(evals_dir_from_env(args.evals_dir))
    if not rules.rules:
        print("no rules yet. Add one with: grokwire eval add-rule PHRASE --reason WHY")
    for rule in rules.rules:
        print(f"{rule.id}  {rule.kind:<6} {rule.applies_to:<5} {rule.value!r}  {rule.reason}  [{rule.origin}, {rule.added}]")
    return 0


def cmd_eval_remove_rule(args) -> int:
    rules = RuleSet.load(evals_dir_from_env(args.evals_dir))
    rule = rules.remove(args.id)
    rules.save()
    print(f"removed {rule.id}: {rule.value!r}")
    return 0


def cmd_eval_record(args) -> int:
    evals_dir = evals_dir_from_env(args.evals_dir)
    when = datetime.now(timezone.utc)
    date = args.date or when.strftime("%Y-%m-%d")
    case = evals_module.Case(
        id=args.id or f"{args.label}-{when.strftime('%Y%m%dT%H%M%S')}",
        label=args.label,
        date=date,
        at=f"{date}T00:00:00Z" if args.date else when.strftime("%Y-%m-%dT%H:%M:%SZ"),
        headline=args.headline,
        text=args.text,
        url=args.url,
        source=evals_module.credit_name(args.text),
        reason=args.reason,
        origin="recorded",
        tweet_id=args.tweet_id,
        duplicate_of=args.duplicate_of,
        expect=args.expect or ("dedupe" if args.duplicate_of else ""),
    )
    problem = evals_module.validate_case(case)
    if problem:
        raise ConfigError(problem)
    cases = evals_module.load_cases(evals_dir)
    evals_module.upsert_case(cases, case)
    evals_module.save_cases(cases, evals_dir)
    print(f"recorded {case.id} as {case.label}: {case.reason}")
    return 0


def normalize_piece(text: str) -> str:
    return " ".join(text.split())[:40]


def _hoist_globals(argv: list[str]) -> list[str]:
    """Let --state-dir, --config and --evals-dir sit before or after the subcommand."""
    flags = {"--state-dir", "--config", "--evals-dir"}
    pulled: list[str] = []
    rest: list[str] = []
    index = 0
    while index < len(argv):
        token = argv[index]
        if token in flags and index + 1 < len(argv):
            pulled.extend((token, argv[index + 1]))
            index += 2
            continue
        rest.append(token)
        index += 1
    return pulled + rest


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = _parser()
    if argv is None:
        argv = sys.argv[1:]
    args = parser.parse_args(_hoist_globals(list(argv)))
    try:
        return args.func(args)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (GrokError, EditorAbort) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nstopped", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
