"""Read-only look at the @GrokWire profile, plus bio options and what the API can change.

Nothing in this module changes the profile or pins a post.
"""

from __future__ import annotations

import html
from dataclasses import dataclass

from grokwire.errors import XApiError
from grokwire.textutil import weighted_length
from grokwire.xpost.xapi import XReader, explain_error

LANE = (
    "Grok-built bot that tracks Tesla/SpaceX/xAI/Neuralink/Starlink news 24/7, "
    "cuts the rumors, posts the signal; human-approved"
)
BIO_LIMIT = 160
PIN_RECOMMENDATION = "https://x.com/GrokWire/status/2130193912895545533"

BIO_OPTIONS = [
    "Grok-built bot tracking Tesla, SpaceX, xAI, Neuralink & Starlink news 24/7. Cuts the rumors, posts the signal. Every post human-approved by @halfintelligens.",
    "🤖 Automated, Grok-built news bot. Tesla · SpaceX · xAI · Neuralink · Starlink, 24/7. Rumors cut, signal posted. Human-approved. Run by @halfintelligens",
    "Signal, not rumors. A Grok-powered bot watching Tesla, SpaceX, xAI, Neuralink & Starlink around the clock. A human approves every post (@halfintelligens).",
]

WRITE_SCOPES = {"tweet.write", "users.read", "tweet.read", "offline.access"}


@dataclass
class ProfileView:
    name: str = ""
    username: str = ""
    bio: str = ""
    url: str = ""
    pinned_id: str = ""
    pinned_text: str = ""
    followers: int | None = None
    scopes: list[str] | None = None
    error: str = ""


def fetch_profile(reader: XReader) -> ProfileView:
    view = ProfileView()
    try:
        view.scopes = reader.scopes
    except Exception:
        view.scopes = None
    try:
        payload = reader.me(expansions_pinned=True)
    except XApiError as exc:
        view.error = explain_error(exc, "users.read")
        return view
    user = payload.get("data") or {}
    view.name = str(user.get("name") or "")
    view.username = str(user.get("username") or "")
    view.bio = html.unescape(str(user.get("description") or ""))
    view.url = str(user.get("url") or "")
    view.followers = (user.get("public_metrics") or {}).get("followers_count")
    view.pinned_id = str(user.get("pinned_tweet_id") or "")
    for tweet in (payload.get("includes") or {}).get("tweets") or []:
        if str(tweet.get("id")) == view.pinned_id:
            view.pinned_text = " ".join(html.unescape(str(tweet.get("text") or "")).split())
    return view


def capability_report(scopes: list[str] | None) -> list[str]:
    have = ", ".join(scopes) if scopes else "unknown"
    return [
        f"Token scopes: {have}",
        "Edit bio / name / URL: NOT possible through the X API v2 with this token. v2 has no profile-update endpoint, "
        "and the old v1.1 account/update_profile call needs OAuth 1.0a user keys, which this account does not use. "
        "Do it in the browser: x.com > Profile > Edit profile.",
        "Pin a post: NOT possible through the X API v2 (pinned_tweet_id is read-only). "
        "Do it in the browser: open the post > ... menu > Pin to your profile.",
        "Mark the account as automated: browser only: Settings > Your account > Automation, "
        "which links the managing account (@halfintelligens).",
        "Not needed: the follows.read scope would let GrokWire read its own following list; the reply drafter uses a curated list instead.",
    ]


def render(view: ProfileView) -> str:
    lines = ["@GrokWire profile (read-only)"]
    if view.error:
        lines.append("Could not read the profile: " + view.error)
    else:
        lines += [
            f"Name: {view.name}",
            f"Bio: {view.bio or '(empty)'}  [{len(view.bio)} chars]",
            f"URL: {view.url or '(none)'}",
            f"Followers: {view.followers}",
            "Pinned: " + (f"https://x.com/GrokWire/status/{view.pinned_id}  {view.pinned_text[:100]}" if view.pinned_id else "(nothing pinned)"),
        ]
    lines.append("")
    lines.append(f"Lane: {LANE}")
    lines.append("Bio options (each under 160 characters):")
    for index, option in enumerate(BIO_OPTIONS, start=1):
        lines.append(f"  {index}. {option}  [{len(option)}]")
    lines.append("")
    lines.append(f"Recommended pin: {PIN_RECOMMENDATION}")
    lines.append("")
    lines += capability_report(view.scopes)
    return "\n".join(lines)
