# Growing @GrokWire: replies, analytics, profile

Nothing here posts or edits anything on its own. Every reply is a queued draft until you approve it.

## Commands

```bash
grokwire reply draft [--limit 3] [--max-age-hours 3] [--accounts Tesla,SpaceX] [--dry-run]
grokwire post list                          # replies show as [reply -> @author, send via api|browser]
grokwire post approve ID                    # edit, check, confirm, then send as a reply
grokwire reply mark-posted ID [--tweet-id]  # after you posted a reply by hand in the browser
grokwire analytics [--days 7] [--no-save] [--json]
grokwire profile                            # read-only: bio, pin, bio options, what the API can change
```

## Replies

`reply draft` reads the last few hours of original posts (no replies or retweets) from a curated list of big accounts
(`DEFAULT_TARGETS` in `xpost/replies.py`, or `.grokwire/reply_targets.json` with `{"accounts": [...]}`), keeps on-topic
ones (Tesla, SpaceX, xAI, Neuralink, Starlink), skips anything GrokWire already answered, and asks Grok (with web and X
search so facts can be checked) for one short reply per post. At most 3 are queued, one per author, and no more than 6 may be
pending. A reply must add a fact, context or a sharp question, with no hashtags, flattery, human claims, leading @mention,
or more than one link. It is rechecked when you approve it, and you can edit it first.

The current token has no `follows.read` scope, so GrokWire's own following list cannot be read. The curated list stands in.

### X's reply rule

Since 23 Feb 2026, self-serve X API apps can only reply to a post if its author @mentioned the account or quoted one of its
posts. Replies to big accounts that never mentioned @GrokWire come back as a 403. Those drafts are flagged
`send via browser`: post the text by hand as @GrokWire, then run `grokwire reply mark-posted ID` so it is recorded and never
drafted again. Drafts for posts that do mention @GrokWire are sent through the API.

## Analytics

`grokwire analytics` stores a follower snapshot in `.grokwire/analytics.json` on each run and prints the change since the
previous one, 24h and 7d totals, top and bottom posts, and up to three suggestions. Suggestions only appear once there is
enough data (see `analytics.py`). Plain reposts are left out of the metrics. If non-public metrics are refused, it falls back
to public metrics and says so.

## Profile

`grokwire profile` only reads. X API v2 has no endpoint to edit the bio or pin a post, so both are done in the browser.
