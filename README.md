# GrokWire

Worldwide Tesla, SpaceX, xAI, Neuralink & Boring Company news, powered by Grok.

GrokWire is a small daily brief for those companies, plus X. It asks Grok to search the web and X, then keeps only stories that come back with a real source link. A Nasdaq TSLA snapshot is attached from a market feed. The same pipeline can watch for breaking items, draft posts, and build a weekly thread.

Posts are drafted for **@GrokWire**, the account run by **@halfintelligens**. Nothing is sent until you approve it.

## Setup

1. Clone the repo and enter it.
2. Create a virtualenv and activate it: `python3 -m venv .venv && source .venv/bin/activate`
3. Install it: `pip install -e .` (add the Grok pre-check with `pip install -e '.[ai]'`)
4. Copy the env file and set the key: `cp .env.example .env`, then set `XAI_API_KEY`.
5. Build a brief: `grokwire digest --html output/index.html --md output/digest.md`
6. To post to X, set up OAuth 2.0 as described in [Posting to X: OAuth 2.0 setup](#posting-to-x-oauth-20-setup). Building a brief does not need it.

Preview the layout before a key is set:

```bash
grokwire digest --fixture examples/sample_bundle.json --html examples/sample.html
```

Tests run with no key: `python3 -m unittest discover -s tests -v`

## You approve every post

Approval is the default, and it stays the default. A draft is queued. It is not sent until you edit it and confirm it.

The X tokens in `.env` have to belong to @GrokWire. GrokWire posts as the user those tokens represent. The expected account is also the default in [`examples/grokwire.config.json`](examples/grokwire.config.json):

```json
{
  "posting": {
    "mode": "approve",
    "account": "GrokWire",
    "run_by": "halfintelligens"
  }
}
```

1. `grokwire post list` shows the queue for @GrokWire.
2. `grokwire post approve <id>` opens `$EDITOR`. With no `EDITOR`, a terminal session asks you to type the post and finish with a line that is only a period.
3. Edit the wording. The source credit and the source link should still be in the text when you save.
4. GrokWire checks the draft again. The X-weighted length has to be 280 or less (each URL counts as 23 characters). The text has to contain a `via ...` credit and the original source link. A different link does not pass.
5. It prints the checked text and asks `Post this? [y/N]`.
6. If the check fails, the item stays pending and nothing is posted.
7. `grokwire post reject <id>` drops an item. `grokwire post skip <id>` sets it aside. `grokwire post restore <id>` puts a skipped item back on the queue.

`grokwire post review` walks the pending queue with the same choices: approve as written, edit, reject, skip, quit.

`--dry-run` prints a draft and does not queue it. `--auto`, or `GROKWIRE_POST_MODE=auto`, posts without the queue. That path is opt-in. Leave the mode on `approve`.

Two limits sit on top of approval. A daily cap applies to every send (default 12). A minimum gap between sends applies to auto mode, so confirming a thread yourself is not stalled by that gap. The same story is not posted twice. Posted links are stored in `.grokwire/posted.json`.

### TSLA tag on stock posts

Only stock-related drafts get a compact TSLA tag at the end, for example `$TSLA 412.35 (+1.2%)`. A draft counts as stock-related when the watch scorer filed it under `tsla`, when it is the TSLA price-move alert, or when its headline or summary is clearly about Tesla's shares, stock, market cap, or earnings. Other Tesla posts (FSD, robotaxi, Optimus, and so on) do not get it.

The price is the Nasdaq snapshot from the same brief (`grokwire post draft`) or the same poll (`grokwire watch`). If that snapshot is missing or not ok, the tag is left off. The tag counts toward the 280-character limit. If it would push the post over, GrokWire shortens the lead text and keeps the `via` credit and the source link. If it still does not fit, the tag is omitted. You can still edit or remove the tag when you approve.

Label @GrokWire as an automated account in its bio. X's automation rules are at <https://help.x.com/en/rules-and-policies/x-automation>.

## Posting to X: OAuth 2.0 setup

X no longer lets apps created on or after December 1, 2026 use OAuth 1.0a. Those apps sign in with OAuth 2.0, and GrokWire posts with an OAuth 2.0 user token when one is configured. Older apps can keep using the four OAuth 1.0a keys as a fallback.

1. Open the [X developer console](https://console.x.com) and open your app (or create one).
2. Open **User authentication settings** and click **Set up** or **Edit**:
   - App permissions: **Read and write**.
   - Type of App: **Web App, Automated App or Bot** (a confidential client).
   - Callback URI / Redirect URL: `http://127.0.0.1:8765/callback`
   - Website URL: any URL you control, for example `https://github.com/Halfsiess/grokwire`
3. Save. Under **Keys and tokens**, copy the **OAuth 2.0 Client ID** and **Client Secret** into `.env` as `X_CLIENT_ID` and `X_CLIENT_SECRET`. These are not the Consumer Keys.
4. Run the OAuth 2.0 sign-in (authorization code with PKCE) and open the authorize link while logged in to X as **@GrokWire**. Ask for these scopes:

   ```text
   tweet.read tweet.write users.read offline.access
   ```

   `offline.access` is what gives GrokWire a refresh token, so it can renew the access token (valid for about two hours) without another sign-in.
5. The sign-in writes a tokens JSON file with `access_token`, `refresh_token`, `expires_in`, `scope`, `obtained_at`, and `user`. Put it where GrokWire looks:

   ```bash
   grokwire auth import /path/to/tokens.json
   grokwire auth status
   ```

   `auth import` copies the file to `.grokwire/x_tokens.json` (or `X_OAUTH2_TOKEN_FILE`) with mode 600. `auth status` prints the active auth mode and the signed-in username. Neither command prints a token.

GrokWire refreshes the access token when it is close to expiring, and once more if X answers 401. X rotates refresh tokens, so after each refresh the tokens file is rewritten atomically with the new tokens and a new `obtained_at`, still with mode 600. The tokens file and `.env` are gitignored.

Which auth GrokWire uses:

| Configured | Auth used to post |
| --- | --- |
| An OAuth 2.0 tokens file (`X_OAUTH2_TOKEN_FILE` set, or `.grokwire/x_tokens.json` exists) | OAuth 2.0 Bearer token |
| Otherwise, all four of `X_API_KEY`, `X_API_SECRET`, `X_ACCESS_TOKEN`, `X_ACCESS_SECRET` | OAuth 1.0a |

Approval does not change. A draft still waits in the queue until you edit it and confirm it.

## What a brief contains

- TSLA on Nasdaq: price, daily change, and a short trend. The price comes from the market feed, not from the model.
- FSD software releases and notable updates.
- Robotaxi news, including city launches and regulatory permits.
- Optimus, Cybercab, SpaceX launches and Starship, Starlink, xAI and Grok, X, Neuralink, and The Boring Company.
- A short "what to watch" list.
- A region on every story: North America, China, Europe, Middle East, Asia-Pacific, Latin America, Africa, or Global.
- Non-English reporting summarized in English, with the original headline, the publisher's name, and the original URL kept.

An empty section is a real result. The page says "Nothing sourced today" instead of filling the gap.

## Sample

The block below is an **illustrative fixture**, not a live Grok search. Every sentence in it is sample copy. Regenerate it with:

```bash
grokwire digest --fixture examples/sample_bundle.json --html examples/sample.html --md examples/sample.md
```

The same sample is checked in as [examples/sample.md](examples/sample.md) and [examples/sample.html](examples/sample.html).

```text
GROKWIRE
Worldwide Tesla, SpaceX, xAI, Neuralink & Boring Company news, powered by Grok.

SAMPLE brief — layout only, not a live Grok search
Sunday, December 6, 2026

TSLA  $430.12  +8.57 (+2.03%)  5-day up  ▁▃▄▅▆█
      Nasdaq listing · as of 2026-12-06 21:00 UTC · https://finance.yahoo.com/quote/TSLA

Regions  North America 5 · Europe 2 · China 1 · Global 1 · Middle East 1 · Asia-Pacific 1

FSD
  [North America] Sample: an FSD release note would be summarized here
  Illustrative sample, not a live report. A real brief would describe the
  software version and what changed, with a link to the page Grok opened.
  confirmed · Tesla · https://www.tesla.com/support/fsd

  [China] Sample: Shanghai factory news, translated into English
  Illustrative sample, not a live report. Non-English coverage is summarized
  in English. The link and the credit stay on the original publisher.
  Original (zh): 示例：上海超级工厂出口
  confirmed · 36Kr · https://36kr.com/

ROBOTAXI
  [Europe] Sample: a European robotaxi or type-approval story would be
  summarized here
  Illustrative sample, not a live report. This is the slot for a permit, a
  city launch, or a regulator outside California.
  confirmed · Euronews · https://www.euronews.com/

OPTIMUS
  [North America] Sample: an Optimus update would be summarized here
  Illustrative sample, not a live report. Factory footage and hardware notes
  belong in this section when a source exists.
  confirmed · Tesla · https://www.tesla.com/AI

CYBERCAB
  [North America] Sample: a Cybercab production or launch note would be
  summarized here
  Illustrative sample, not a live report. No city or date is claimed,
  because this fixture is only showing the layout.
  confirmed · Tesla · https://www.tesla.com/cybercab

SPACEX & STARSHIP
  [Global] Sample: a Starship flight test would be summarized here
  Illustrative sample, not a live report. Launch coverage stays in this
  section, including customers and landing zones outside the United States.
  confirmed · SpaceX · https://www.spacex.com/

  [Middle East] Sample: a Starlink license in the Middle East would be
  summarized here
  Illustrative sample, not a live report. Regional spectrum and landing-
  rights stories are tagged with the region where the decision applies.
  confirmed · Arab News · https://www.arabnews.com/

  [Asia-Pacific] Sample: a Starlink or launch story from Asia-Pacific would
  be summarized here
  Illustrative sample, not a live report. Japan, Korea, Australia, India,
  and Southeast Asia are their own region tag, not folded into a US story.
  confirmed · The Japan Times · https://www.japantimes.co.jp/

XAI & GROK
  [North America] Sample: an xAI or Grok product note would be summarized
  here
  Illustrative sample, not a live report. Model releases and major research
  posts would be linked, not paraphrased from memory.
  confirmed · xAI · https://x.ai/

X
  Nothing sourced today.

NEURALINK
  [Europe] Sample: a German Neuralink report, summarized in English
  Illustrative sample, not a live report. The original headline is kept
  under the English summary so the translation can be checked.
  Original (de): Beispiel: Neuralink-Meldung auf Deutsch
  confirmed · Heise · https://www.heise.de/

THE BORING COMPANY
  [North America] Sample: a tunneling contract would be summarized here
  Illustrative sample, not a live report. Empty sections elsewhere on this
  page are intentional: nothing is invented to fill them.
  confirmed · The Boring Company · https://www.boringcompany.com/

WHAT TO WATCH
  1. FSD approval calendars outside the United States, including China and
  Europe
  2. Starlink licensing decisions in the Middle East and Asia-Pacific
  3. The next Starship flight-test notice, wherever the customer or the
  landing is

Stories without a source link are omitted.
Model fixture · not a live search.
Illustrative fixture, not a live Grok search.
```

The HTML page is one file with no external assets, so GitHub Pages can host it as-is. Open [examples/sample.html](examples/sample.html) for the page source, or the [Markdown sample](examples/sample.md).

## Worldwide coverage

The Grok prompt tells the model to search outside the United States on purpose:

- China, including Giga Shanghai and Chinese-language reporting
- Europe, including Giga Berlin and national or EU type approval
- The Middle East, including Starlink licenses
- Asia-Pacific, including Japan, Korea, Australia, India, and Southeast Asia
- Robotaxi launches and permits wherever they are, not only CPUC or California DMV items
- Starship, Falcon, and Starlink news for the customer, the license, or the landing zone

Collected feeds are round-robin'd by region before they are handed to Grok, so a long US feed does not use the whole prompt. Each story is tagged with a region. Keyword hints can move a story off its feed's home region: a Teslarati item about Giga Shanghai is tagged China.

When the source is not English, Grok is asked to translate the headline and summary into English, put the original headline in `original_title`, set `original_language`, and leave the publisher name and URL unchanged. The rendered brief shows the original line under the English summary.

`confirmed` means the link is a company site, a regulator, or a newsroom on the built-in list. `rumor` means a forum, an aggregator, an unrecognized domain, or an X account that is not an official one. A cluster that contains one confirmed outlet is tagged confirmed. Grok does not get to upgrade a rumor.

## Commands

```text
grokwire digest [--html PATH] [--md PATH] [--fixture PATH] [--no-search] [--no-sources]
grokwire feeds
grokwire config init
grokwire watch --once
grokwire post draft [--no-ai-review]
grokwire post ai-review [ID ...] [--force] [--dry-run]
grokwire post list
grokwire post review
grokwire post approve ID
grokwire post reject ID
grokwire post skip ID
grokwire post restore ID
grokwire post manual --text TEXT --source-url URL [--yes]
grokwire post reject ID [--reason WHY] [--duplicate-of TWEET_ID] [--block PHRASE]
grokwire eval [--live] [--strict] [--update-baseline]
grokwire eval build | add-rule VALUE --reason WHY | rules | remove-rule ID | record ...
grokwire recap
grokwire recap --queue
grokwire auth status
grokwire auth import PATH
```

`post manual` posts a one-off news post you wrote yourself. It runs the same checks as the queue: 280 weighted characters (each URL counts as 23), a `via <source name or @handle>` credit, and the `--source-url` link in the text. Without `--yes` it prints the text and posts nothing. Posts are recorded as `manual:<slug>-<timestamp>`. Replies (`grokwire reply ...`) are exempt from the source-credit rule.

`digest` prints the brief and, unless you passed a fixture, archives it under `.grokwire/archive/` for the weekly thread. `watch` polls RSS, Reddit, and YouTube, scores new items, and queues confirmed items that clear the score threshold. Rumors are printed and, by default, not queued. `recap` prints a thread and stops. `--queue` sends that thread through the same approval path.

`--state-dir`, `--config` and `--evals-dir` work before or after the subcommand.

## Eval set and learning edge

GrokWire keeps a regression set of real decisions and replays it through its own checks, so a bad story that was dropped once stays dropped.

- `evals/stories.jsonl`: one case per line. `good` cases are posted stories (tweet id, text, source, engagement when `analytics.json` has per-post numbers). `junk` cases are drafts that were rejected, skipped, denied or dropped, plus decisions made outside the queue (a duplicate, a deleted post). Every case has a label, a reason, and a date. A skipped draft with no stated reason is recorded as "no reason recorded".
- `evals/rules.json`: durable block rules (`phrase`, `regex`, or `domain`, each with a reason). **`post draft` and `watch` read this file**, so a story that matches a rule is not drafted. A story whose words mostly repeat something already posted is not drafted either, even from a new link. A post that says "Correction" is never treated as a duplicate.
- `evals/baseline.json`: the known gaps (junk cases nothing blocks yet).

```bash
grokwire eval build                               # seed or refresh the set from posted.json, queue.json and known decisions
grokwire eval                                     # replay every case: pass/fail table and a score, offline, no API calls
grokwire eval --only-failures                     # just the failing cases
grokwire eval add-rule "Lucid" --reason "competitor EV, off beat"   # --kind regex|domain, --applies-to story|reply|any
grokwire eval rules                               # list rules; remove-rule ID deletes one
grokwire eval record --reason "duplicate" --headline "..." --duplicate-of TWEET_ID   # a decision made outside the queue
grokwire eval --update-baseline                   # accept today's failures as known gaps
grokwire eval --live                              # also ask the xAI model to draft each good story (billed; needs XAI_API_KEY)
```

What a run checks: `check_post` for news posts (the `via <source> <url>` credit and the 280-character limit, where each URL counts 23) or `check_reply` for replies (no source credit needed), then the block rules, then dedupe against posted stories. A good case passes when none of them fires, so a rule that blocks a good story shows up as a false positive. A junk case passes when one fires (the named one, if the case says which). `build` never overwrites a case you edited, and it does not change `queue.json` or `posted.json`.

Exit code: 1 when a case fails that is not in `baseline.json` (a regression), when `--live` finds a bad model draft, or on any failure with `--strict`. A newly rejected draft that no rule blocks yet counts as a regression until you add a rule or update the baseline.

The feedback loop is automatic. `post reject ID` and `post skip ID` (and `r`/`s` in `post review`, which asks for a reason) append the draft to `evals/stories.jsonl` as junk with the reason, and save the reason on the queue item. `--duplicate-of TWEET_ID` marks it as a duplicate, and `--block PHRASE` also writes a rule. `post restore ID` removes the case again. Commit `evals/` to keep the history.

## Architecture

```text
RSS, Reddit, YouTube ──┐
                       ├─ mix by region ─► one Grok call ─► validate links ─► terminal, Markdown, HTML
Yahoo chart (TSLA) ────┘                         │
                                                 ▼
                                           daily archive ─► weekly thread
watch poll ─► dedupe ─► Grok score ─► confirmed / rumor ─► approval queue
approval ─► edit ─► re-check length, credit, link ─► X API as @GrokWire
```

| Piece | Role |
| --- | --- |
| `grokwire/prompts.py` | Worldwide search and translation instructions |
| `grokwire/grok.py` | Responses API client, JSON schema, citation extraction |
| `grokwire/validate.py` | Drops stories with no usable link, and drops links that were not cited when citations exist |
| `grokwire/sources/` | RSS (including Atom and RDF), Reddit public JSON, YouTube (Data API or public channel RSS) |
| `grokwire/stock.py` | TSLA snapshot. A failure is reported on the page and the brief still runs |
| `grokwire/render.py` | Terminal, Markdown, and one static HTML page |
| `grokwire/breaking.py` | Poll, cluster, score, tag |
| `grokwire/xpost/` | OAuth 2.0 and OAuth 1.0a, drafts, the approval queue |
| `grokwire/recap.py` | Weekly thread built only from archived, sourced stories |

State lives in `.grokwire/` (or `GROKWIRE_STATE_DIR`): the queue, the posted-story log, seen URLs, and the archive. None of that is committed.

## How Grok is used

Live briefs call the OpenAI-compatible Responses API:

`POST https://api.x.ai/v1/responses`

The default model is `grok-4.7`. Override it with `XAI_MODEL`. Override the base URL with `XAI_BASE_URL`.

The request turns on server-side tools `web_search` and `x_search`, and it sets `text.format` to a strict JSON schema named `grokwire_digest`. The schema requires a headline, a summary, a URL, a source name, a confidence tag, a region, the original language, and the original title. If the API rejects `x_search`, the client retries once with web search only.

After the call, GrokWire parses the JSON and drops anything that fails a check: missing URL, placeholder host, missing credit, unknown section. When the response includes citation URLs, a story has to match a citation or a URL we fetched ourselves. Tracking parameters are ignored in that comparison. When search is turned off with `--no-search`, only fetched source items are kept.

The model is told not to invent version numbers, cities, permit numbers, or launch dates, and not to include a stock price. The TSLA line is parsed from Yahoo's chart endpoint and linked to the quote page.

A breaking-news poll can ask Grok to score items that were already fetched and to translate titles that are not English. The confirmed/rumor tag is still assigned locally. Draft posts can ask Grok for a short wording. That wording is used only when it still contains the exact source link and a `via` credit. Otherwise the template is used. The template is what the tests exercise.

One digest is one Responses call with search. Scoring and post wording are separate calls, and only when you run `watch` or draft without `--no-grok`.

## Sources

Default feeds include US outlets and international ones, some of them not in English: Electrek, Teslarati, SpaceNews, The Verge, BBC, The Guardian, DW, France 24, Euronews, Le Monde, Heise, Handelsblatt, SCMP, Al Jazeera, Arab News, The Japan Times, Channel News Asia, and ABC Australia. Regional Google News feeds cover China (Chinese), the Middle East, Asia-Pacific, Latin America, and Africa. A feed that times out or returns HTML is skipped. The brief still runs.

Reddit uses the public JSON listing for r/teslamotors, r/SelfDrivingCars, and r/TeslaLounge. Those items start as rumors. YouTube uses the Data API v3 when `YOUTUBE_API_KEY` is set. Without a key it reads each channel's public RSS feed (`https://www.youtube.com/feeds/videos.xml?channel_id=...`), which needs no key. By default the list is the Tesla and SpaceX channels plus the Tesla/EV YouTubers Christopher follows (Dirty Tesla, Whole Mars Catalog, the Out of Spec Studios channels, and others). The RSS path keeps uploads from the last 48 hours, at most 2 per channel and 10 in total, newest first, and drops "Raw 1x:" copies of an edited upload. Change those limits under `youtube` in the config (`max_age_hours`, `per_channel`, `max_total`). Add channels under `youtube_channels` with a `channel_id`; a handle alone only works with an API key. Creator uploads are credited "via <Creator> on YouTube" and tagged `creator_video`. `grokwire post draft` fetches the recent creator uploads itself and drafts them by default, alongside the latest brief's stories, in the same approval-only queue. Real rumors are still skipped unless `--include-rumors` is passed. Official channels are tagged confirmed.

Instagram and Facebook are not sources. Their terms do not allow this kind of collection, and GrokWire does not scrape them.

`grokwire feeds` prints the active list. `grokwire config init` writes `grokwire.config.json`. If that file contains `rss_feeds`, it replaces the built-in list. The checked-in example only sets the posting account, so the built-in feeds stay in place.

Add a domain to `confirmed_domains` when a newsroom you trust should count as confirmed.

## Breaking news

```bash
grokwire watch --once
```

Each poll fetches the sources, drops URLs it has already seen, and clusters copies of the same story. The same URL with different tracking parameters is one story. Similar titles are clustered too. Grok scores importance when a key is set: an FSD release, a new robotaxi city or permit, a large TSLA move, a Starship launch, Giga Shanghai or Giga Berlin, an international Starlink license. Without a key, a keyword score is used and non-English titles are left in the original language with the language code attached.

A Nasdaq move of 3% or more becomes its own alert, linked to the Yahoo Finance quote, at most once per day. Confirmed alerts at or above the score (default 70) are queued for @GrokWire. They are not posted.

## Weekly recap

`grokwire recap` reads the archived briefs from the last seven days and prints a thread. Each story post carries a region, a `via` credit, and the original link. Rumors are left out. The thread is a dry run. `grokwire recap --queue` adds it to the approval queue as one item. Editing it keeps the posts separated by a line that is only `---`. `--polish` asks Grok to tighten the wording and keeps the original thread if any link or credit disappears.

## GitHub Actions

[`.github/workflows/tests.yml`](.github/workflows/tests.yml) runs the unit tests.

[`.github/workflows/daily.yml`](.github/workflows/daily.yml) builds the brief on a daily schedule and publishes the HTML with GitHub Pages. It does not post to X.

To turn the daily page on:

1. In the repo on GitHub, open **Settings → Secrets and variables → Actions → New repository secret**.
2. Name the secret `XAI_API_KEY` and paste the key.
3. Open **Settings → Pages** and set the source to **GitHub Actions**.
4. Run the workflow once from the Actions tab. The schedule is 13:00 UTC. GitHub can start scheduled runs late.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The tests mock the xAI API, the market feed, RSS, Reddit, and YouTube. They cover link checks, region tagging, translation fields, dedupe, the approval edit path (including a draft that loses its link), the OAuth 1.0a signature, and the fixture render. No API key is required.

## Configuration

| Variable | Purpose |
| --- | --- |
| `XAI_API_KEY` | Required for a live brief |
| `XAI_MODEL` | Default `grok-4.7` |
| `XAI_BASE_URL` | Default `https://api.x.ai/v1` |
| `YOUTUBE_API_KEY` | Optional. Without it, YouTube channels are read from their public RSS feeds |
| `X_CLIENT_ID`, `X_CLIENT_SECRET` | OAuth 2.0 Client ID and Secret of the X app. Used to refresh the OAuth 2.0 token |
| `X_OAUTH2_TOKEN_FILE` | OAuth 2.0 tokens file. Default `.grokwire/x_tokens.json` |
| `X_API_KEY`, `X_API_SECRET`, `X_ACCESS_TOKEN`, `X_ACCESS_SECRET` | OAuth 1.0a tokens for @GrokWire (older apps). Fallback when no OAuth 2.0 tokens file is configured |
| `GROKWIRE_POST_MODE` | `approve` (default), `dry-run`, or `auto` |
| `GROKWIRE_STATE_DIR` | Default `.grokwire` |

`.env` is gitignored. `.env.example` lists the names.

## Layout

```text
src/grokwire/          package and the grokwire command
evals/                 eval set (stories.jsonl), block rules (rules.json), known gaps (baseline.json)
tests/                 mocked unit tests
examples/sample_bundle.json
examples/sample.html
examples/sample.md
examples/grokwire.config.json
.github/workflows/     tests, and the daily Pages build
```

## License

MIT. See [LICENSE](LICENSE).

## AI pre-check (advisory)

When `xai-sdk` is installed (`pip install -e '.[ai]'`) and `XAI_API_KEY` is set, every new draft from `post draft`, `watch` and `reply draft` gets a second Grok call (`src/grokwire/ai.py`, structured output). It compares the draft with its source and with what was already posted or dropped, and saves an `ai_review` note on the queue item: a verdict (`ok` or `warn`), flags (`duplicate`, `blocked_brand` for Rivian or Lucid, `off_topic`, `unsupported_claims`) and a one-sentence reason. `grokwire post list` and `post review` show it.

It is advice only. It never blocks, edits, approves or posts, and `check_post` plus your approval stay the final gates. With no key, no SDK or an API error, the review is skipped and drafting works as before.

- Review drafts already in the queue: `grokwire post ai-review` (all pending) or `grokwire post ai-review ID`. Add `--force` to redo one, `--dry-run` to not save.
- Turn it off: `--no-ai-review` on a command, or `"ai_review": {"enabled": false}` in the config.
- Model: `XAI_MODEL`, default the same as the rest of GrokWire.
