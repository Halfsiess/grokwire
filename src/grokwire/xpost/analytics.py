"""Read-only analytics for @GrokWire: followers over time, post metrics, and a few data-driven hints."""

from __future__ import annotations

import html
import json
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from grokwire.errors import XApiError
from grokwire.store import load_json, save_json
from grokwire.xpost.xapi import XReader, explain_error, parse_time

LOCAL_TZ = ZoneInfo("America/Chicago")
MIN_GROUP = 3  # posts needed per group before a comparison means anything
MIN_AGE_HOURS = 2  # newer posts have not collected their impressions yet


@dataclass
class PostStat:
    tweet_id: str
    created_at: datetime
    text: str
    kind: str  # post | reply
    has_media: bool
    has_link: bool
    impressions: int = 0
    likes: int = 0
    replies: int = 0
    reposts: int = 0
    quotes: int = 0
    bookmarks: int = 0
    profile_clicks: int | None = None
    link_clicks: int | None = None

    @property
    def engagement(self) -> int:
        return self.likes + self.replies + self.reposts + self.quotes + self.bookmarks

    @property
    def url(self) -> str:
        return f"https://x.com/GrokWire/status/{self.tweet_id}"


@dataclass
class Report:
    now: datetime
    username: str = "GrokWire"
    followers: int | None = None
    following: int | None = None
    listed: int | None = None
    total_posts: int | None = None
    previous: dict | None = None
    posts: list[PostStat] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    scopes: list[str] = field(default_factory=list)
    non_public: bool = False


def snapshot_path(root: Path) -> Path:
    return Path(root) / "analytics.json"


def load_snapshots(root: Path) -> list[dict]:
    raw = load_json(snapshot_path(root), {"snapshots": []})
    return list(raw.get("snapshots") or []) if isinstance(raw, dict) else []


def save_snapshot(root: Path, snapshot: dict, keep: int = 400) -> None:
    snapshots = load_snapshots(root)
    snapshots.append(snapshot)
    save_json(snapshot_path(root), {"snapshots": snapshots[-keep:]})


def to_stat(post: dict, media_types: dict[str, str]) -> PostStat | None:
    created = parse_time(str(post.get("created_at") or ""))
    if created is None:
        return None
    pub = post.get("public_metrics") or {}
    organic = post.get("organic_metrics") or {}
    nonpub = post.get("non_public_metrics") or {}
    refs = post.get("referenced_tweets") or []
    if any(r.get("type") == "retweeted" for r in refs):
        kind = "repost"  # its metrics belong to the original author, not to @GrokWire
        pub, organic, nonpub = {}, {}, {}
    else:
        kind = "reply" if any(r.get("type") == "replied_to" for r in refs) else "post"
    text = html.unescape(str(post.get("text") or ""))
    media = (post.get("attachments") or {}).get("media_keys") or []
    urls = ((post.get("entities") or {}).get("urls")) or []
    # The post's own media link (pic.x.com) is an entity URL too; count only real links.
    has_link = any("x.com/" not in str(u.get("expanded_url") or "") and "twitter.com/" not in str(u.get("expanded_url") or "") for u in urls)
    if not urls and "http" in text and not media:
        has_link = True
    impressions = max(int(pub.get("impression_count") or 0), int(organic.get("impression_count") or 0), int(nonpub.get("impression_count") or 0))
    return PostStat(
        tweet_id=str(post.get("id") or ""),
        created_at=created,
        text=" ".join(text.split()),
        kind=kind,
        has_media=bool(media),
        has_link=has_link,
        impressions=impressions,
        likes=int(pub.get("like_count") or 0),
        replies=int(pub.get("reply_count") or 0),
        reposts=int(pub.get("retweet_count") or 0),
        quotes=int(pub.get("quote_count") or 0),
        bookmarks=int(pub.get("bookmark_count") or 0),
        profile_clicks=_opt(nonpub.get("user_profile_clicks")),
        link_clicks=_opt(nonpub.get("url_link_clicks")),
    )


def _opt(value) -> int | None:
    return int(value) if isinstance(value, (int, float)) else None


def collect(reader: XReader, root: Path, *, days: int = 7, now: datetime | None = None, save: bool = True) -> Report:
    now = now or datetime.now(timezone.utc)
    report = Report(now=now)
    try:
        report.scopes = reader.scopes
    except Exception:  # token file problems surface elsewhere
        report.scopes = []
    try:
        me = reader.me(expansions_pinned=False)
    except XApiError as exc:
        report.notes.append("could not read the profile: " + explain_error(exc, "users.read"))
        return report
    user = me.get("data") or {}
    report.username = str(user.get("username") or "GrokWire")
    metrics = user.get("public_metrics") or {}
    report.followers = _opt(metrics.get("followers_count"))
    report.following = _opt(metrics.get("following_count"))
    report.listed = _opt(metrics.get("listed_count"))
    report.total_posts = _opt(metrics.get("tweet_count"))
    snapshots = load_snapshots(root)
    report.previous = snapshots[-1] if snapshots else None
    if save and report.followers is not None:
        save_snapshot(
            root,
            {
                "at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "followers": report.followers,
                "following": report.following,
                "listed": report.listed,
                "posts": report.total_posts,
            },
        )
    start = now - timedelta(days=days)
    pages = 4
    try:
        raw, includes = reader.user_posts(str(user["id"]), start_time=start, max_results=100, own=True, pages=pages)
        report.non_public = True
    except XApiError as exc:
        if exc.status in (400, 403):
            report.notes.append(
                "non-public metrics (impressions detail, link and profile clicks) were refused: "
                + explain_error(exc, "tweet.read on your own posts")
                + " Falling back to public metrics."
            )
            try:
                raw, includes = reader.user_posts(str(user["id"]), start_time=start, max_results=100, own=False, pages=pages)
            except XApiError as exc2:
                report.notes.append("could not read posts: " + explain_error(exc2, "tweet.read"))
                return report
        else:
            report.notes.append("could not read posts: " + explain_error(exc, "tweet.read"))
            return report
    media = {str(m.get("media_key")): str(m.get("type")) for m in (includes.get("media") or [])}
    for post in raw:
        stat = to_stat(post, media)
        if stat:
            report.posts.append(stat)
    reposts = [p for p in report.posts if p.kind == "repost"]
    report.posts = [p for p in report.posts if p.kind != "repost"]
    if reposts:
        report.notes.append(
            f"{len(reposts)} of the posts in this window are plain reposts (RT) of other accounts. "
            "They are left out of the metrics. If GrokWire is not meant to repost, check what is sending them."
        )
    report.posts.sort(key=lambda p: p.created_at, reverse=True)
    if len(raw) >= 100 * pages:
        report.notes.append("more than %d posts in the window; older ones were not read" % (100 * pages))
    return report


def window(posts: list[PostStat], now: datetime, hours: float) -> list[PostStat]:
    cutoff = now - timedelta(hours=hours)
    return [p for p in posts if p.created_at >= cutoff]


def totals(posts: list[PostStat]) -> dict:
    return {
        "posts": len(posts),
        "impressions": sum(p.impressions for p in posts),
        "likes": sum(p.likes for p in posts),
        "replies": sum(p.replies for p in posts),
        "reposts": sum(p.reposts for p in posts),
        "bookmarks": sum(p.bookmarks for p in posts),
    }


MIN_LIFT = 1.5  # one group must beat the other by this factor
MIN_AVG = 5  # and average at least this many impressions


def _meaningful(a: float, b: float) -> bool:
    hi, lo = max(a, b), min(a, b)
    return hi >= MIN_AVG and hi >= MIN_LIFT * max(lo, 1)


def _avg(posts: list[PostStat]) -> float:
    return statistics.mean(p.impressions for p in posts) if posts else 0.0


def ranked(posts: list[PostStat], now: datetime) -> list[PostStat]:
    mature = [p for p in posts if (now - p.created_at).total_seconds() >= MIN_AGE_HOURS * 3600]
    return sorted(mature, key=lambda p: (p.impressions, p.engagement), reverse=True)


def suggestions(report: Report) -> list[str]:
    posts = [p for p in report.posts if (report.now - p.created_at).total_seconds() >= MIN_AGE_HOURS * 3600]
    out: list[str] = []
    if len(posts) < 8:
        out.append(
            f"Only {len(posts)} posts are older than {MIN_AGE_HOURS}h in this window, which is too few to trust patterns. "
            "Keep posting 3-6 times a day and re-run this daily; the hints below firm up after about a week."
        )
    originals = [p for p in posts if p.kind == "post"]
    replies = [p for p in posts if p.kind == "reply"]
    # best hour
    by_hour: dict[int, list[PostStat]] = {}
    for p in originals:
        by_hour.setdefault(p.created_at.astimezone(LOCAL_TZ).hour, []).append(p)
    hours = {h: v for h, v in by_hour.items() if len(v) >= 2}
    overall = _avg(originals)
    if hours and len(originals) >= 6 and _meaningful(max(_avg(v) for v in hours.values()), overall):
        best = max(hours, key=lambda h: _avg(hours[h]))
        out.append(
            f"Best hour so far: {_hour_label(best)} CT (avg {_avg(hours[best]):.0f} impressions over {len(hours[best])} posts). "
            "Weak evidence until each hour has several posts; try moving one daily post there."
        )
    elif originals:
        out.append(
            "Best posting hour: no clear winner yet. It needs 2+ posts per hour across 6+ posts, "
            f"and an hour averaging at least {MIN_AVG} impressions and {MIN_LIFT}x the overall average."
        )
    # format
    if not replies:
        out.append("No replies sent yet. Small accounts that grew fast leaned on daily, substantive replies; approve a few drafts from `grokwire reply draft`.")
    for label, test in (("media", lambda p: p.has_media), ("links", lambda p: p.has_link)):
        yes = [p for p in originals if test(p)]
        no = [p for p in originals if not test(p)]
        if len(yes) >= MIN_GROUP and len(no) >= MIN_GROUP:
            ay, an = _avg(yes), _avg(no)
            if _meaningful(ay, an):
                better = "with" if ay > an else "without"
                out.append(
                    f"Posts {better} {label} average more impressions ({max(ay, an):.0f} vs {min(ay, an):.0f}, "
                    f"n={len(yes)} vs {len(no)}). Test one change at a time for a week."
                )
            else:
                out.append(f"Format test ({label}): no meaningful difference yet ({ay:.0f} vs {an:.0f} avg impressions).")
        elif originals:
            out.append(f"Format test ({label} vs none): needs {MIN_GROUP}+ posts of each kind; have {len(yes)} vs {len(no)}.")
    if len(replies) >= MIN_GROUP and len(originals) >= MIN_GROUP:
        out.append(
            f"Replies average {_avg(replies):.0f} impressions vs {_avg(originals):.0f} for original posts."
        )
    if report.followers == 0 and posts:
        out.append("0 followers: the bio and pinned post are the conversion points. See `grokwire profile`.")
    return out[:3]


def _hour_label(hour: int) -> str:
    suffix = "am" if hour < 12 else "pm"
    return f"{hour % 12 or 12}{suffix}"


def _short(text: str, width: int = 70) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"


def _line(p: PostStat, now: datetime) -> str:
    when = p.created_at.astimezone(LOCAL_TZ).strftime("%b %d %I:%M%p").replace(" 0", " ")
    metrics = f"{p.impressions:>5} imp {p.likes:>3} like {p.replies:>3} rep {p.reposts:>3} rp {p.bookmarks:>3} bm"
    return f"  {p.tweet_id}  {when:<14} {p.kind:<5} {metrics}  {_short(p.text, 48)}"


def render(report: Report, limit: int = 5) -> str:
    now = report.now
    local = now.astimezone(LOCAL_TZ)
    lines = [f"@{report.username} analytics, {local:%Y-%m-%d %H:%M} CT"]
    lines.append("")
    if report.followers is None:
        lines.append("Followers: unavailable")
    else:
        change = ""
        prev = report.previous
        if prev and isinstance(prev.get("followers"), int):
            delta = report.followers - prev["followers"]
            since = parse_time(str(prev.get("at") or ""))
            ago = ""
            if since:
                hours = (now - since).total_seconds() / 3600
                ago = f" in {hours:.1f}h" if hours < 48 else f" in {hours / 24:.1f}d"
            change = f"  ({delta:+d} since last run{ago})"
        else:
            change = "  (first snapshot saved; change shows from the next run)"
        lines.append(f"Followers: {report.followers}{change}")
        lines.append(f"Following: {report.following}   Listed: {report.listed}   Total posts: {report.total_posts}")
    lines.append("")
    for label, hours in (("Last 24h", 24), ("Last 7d", 24 * 7)):
        t = totals(window(report.posts, now, hours))
        lines.append(
            f"{label}: {t['posts']} posts, {t['impressions']} impressions, {t['likes']} likes, "
            f"{t['replies']} replies, {t['reposts']} reposts, {t['bookmarks']} bookmarks"
        )
    lines.append("")
    rank = ranked(report.posts, now)
    if rank:
        lines.append(f"Top posts (by impressions, older than {MIN_AGE_HOURS}h):")
        lines += [_line(p, now) for p in rank[:limit]]
        if len(rank) > limit:
            lines.append("Bottom posts:")
            lines += [_line(p, now) for p in rank[-min(limit, len(rank) - limit) :][::-1]]
    else:
        lines.append(f"No posts older than {MIN_AGE_HOURS}h in the window to rank.")
    if report.non_public:
        clicks = [p for p in report.posts if p.profile_clicks is not None]
        if clicks:
            lines.append("")
            lines.append(
                f"Non-public metrics (own posts): {sum(p.profile_clicks or 0 for p in clicks)} profile clicks, "
                f"{sum(p.link_clicks or 0 for p in clicks)} link clicks in the 7-day window."
            )
    lines.append("")
    lines.append("Suggestions:")
    for index, tip in enumerate(suggestions(report), start=1):
        lines.append(f"  {index}. {tip}")
    if report.notes:
        lines.append("")
        lines.append("Notes:")
        lines += [f"  - {n}" for n in report.notes]
    scopes = " ".join(report.scopes) or "unknown"
    lines.append("")
    lines.append(f"Token scopes: {scopes}")
    return "\n".join(lines)


def to_json(report: Report) -> dict:
    return {
        "at": report.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "followers": report.followers,
        "previous_followers": (report.previous or {}).get("followers"),
        "posts_24h": totals(window(report.posts, report.now, 24)),
        "posts_7d": totals(window(report.posts, report.now, 24 * 7)),
        "suggestions": suggestions(report),
        "notes": report.notes,
    }
