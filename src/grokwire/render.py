"""Terminal, Markdown, and a single static HTML page."""

from __future__ import annotations

import html
import textwrap
from collections import Counter

from grokwire import APP_NAME, TAGLINE
from grokwire.models import Digest, Section, Story
from grokwire.regions import region_label
from grokwire.textutil import sanitize

_REGION_COLORS = {
    "north_america": "#1d4e89",
    "china": "#9a3412",
    "europe": "#1f6b4a",
    "middle_east": "#8a5a00",
    "asia_pacific": "#0f6f8c",
    "latin_america": "#6b3fa0",
    "africa": "#9a3b4a",
    "global": "#3f3f46",
    "unknown": "#71717a",
}


def region_counts(digest: Digest) -> list[tuple[str, int]]:
    counts: Counter[str] = Counter()
    for story in digest.stories():
        counts[story.region] += 1
    return [(region, count) for region, count in counts.most_common() if count]


def _spark_chars(values: list[float]) -> str:
    blocks = "▁▂▃▄▅▆▇█"
    usable = values[-12:]
    if len(usable) < 2:
        return ""
    low, high = min(usable), max(usable)
    span = high - low or 1
    return "".join(blocks[round((value - low) / span * (len(blocks) - 1))] for value in usable)


def _money(price: float, currency: str) -> str:
    if currency.upper() == "USD":
        return f"${price:,.2f}"
    return f"{price:,.2f} {currency}"


def _change(digest: Digest) -> str:
    stock = digest.stock
    if stock.change is None or stock.change_percent is None:
        return "change unavailable"
    return f"{stock.change:+.2f} ({stock.change_percent:+.2f}%)"


def _wrap(text: str, width: int = 76, indent: str = "  ") -> str:
    cleaned = sanitize(text).replace("\n", " ")
    if not cleaned:
        return ""
    return textwrap.fill(cleaned, width=width, initial_indent=indent, subsequent_indent=indent)


def _md(text: str) -> str:
    cleaned = sanitize(text).replace("\n", " ")
    for char in ("\\", "[", "]", "*", "_", "`"):
        cleaned = cleaned.replace(char, "\\" + char)
    return cleaned


def render_terminal(digest: Digest, *, color: bool = False) -> str:
    def paint(text: str, code: str) -> str:
        if not color or not text:
            return text
        return f"\033[{code}m{text}\033[0m"

    lines = [
        paint(APP_NAME.upper(), "1"),
        TAGLINE,
        "",
        paint(sanitize(digest.headline), "1"),
        digest.display_date or digest.date,
        "",
    ]
    stock = digest.stock
    if stock.ok and stock.price is not None:
        trend = stock.trend
        tone = "32" if trend == "up" else "31" if trend == "down" else "2"
        spark = _spark_chars(stock.closes)
        spark_bit = f"  {spark}" if spark else ""
        lines.append(
            f"TSLA  {paint(_money(stock.price, stock.currency), '1')}  "
            f"{paint(_change(digest), tone)}  5-day {trend}{spark_bit}"
        )
        as_of = f"as of {stock.as_of} · " if stock.as_of else ""
        lines.append(f"      Nasdaq listing · {as_of}{stock.source_url}")
    else:
        lines.append(f"TSLA  snapshot unavailable ({stock.error or 'no data'})")
        lines.append("      The rest of the brief does not depend on it.")
    counts = region_counts(digest)
    if counts:
        lines.append("")
        lines.append("Regions  " + " · ".join(f"{region_label(region)} {count}" for region, count in counts))
    lines.append("")
    for section in digest.sections:
        lines.append(paint(section.title.upper(), "1"))
        if not section.stories:
            lines.append("  Nothing sourced today.")
            lines.append("")
            continue
        for story in section.stories:
            lines.append(_wrap(f"[{region_label(story.region)}] {story.headline}", indent="  "))
            lines.append(_wrap(story.summary, indent="  "))
            if story.original_title:
                lines.append(_wrap(f"Original ({story.original_language}): {story.original_title}", indent="  "))
            lines.append(
                _wrap(
                    f"{story.confidence} · {story.source} · {story.url}",
                    indent="  ",
                )
            )
            lines.append("")
    lines.append(paint("WHAT TO WATCH", "1"))
    for index, item in enumerate(digest.watch, start=1):
        lines.append(_wrap(f"{index}. {item}", indent="  "))
    lines.append("")
    lines.append("Stories without a source link are omitted.")
    if digest.live:
        lines.append(f"Model {digest.model} · grounded with Grok web and X search when citations come back.")
    else:
        lines.append(f"Model {digest.model} · not a live search.")
    for note in digest.notes:
        lines.append(sanitize(note))
    lines.append("")
    return "\n".join(lines)


def render_markdown(digest: Digest) -> str:
    parts = [
        f"# {APP_NAME}",
        "",
        f"_{_md(TAGLINE)}_",
        "",
        f"## {_md(digest.headline)}",
        "",
        digest.display_date or digest.date,
        "",
    ]
    stock = digest.stock
    if stock.ok and stock.price is not None:
        parts.append(
            f"**TSLA** {_money(stock.price, stock.currency)} {_change(digest)} · 5-day {stock.trend}"
        )
        as_of = f"as of {stock.as_of} · " if stock.as_of else ""
        parts.append("")
        parts.append(f"Nasdaq listing · {as_of}[{stock.source_url}]({stock.source_url})")
    else:
        parts.append(f"**TSLA** snapshot unavailable ({_md(stock.error or 'no data')}).")
    counts = region_counts(digest)
    if counts:
        parts.append("")
        parts.append("**Regions** " + " · ".join(f"{region_label(region)} {count}" for region, count in counts))
    parts.append("")
    for section in digest.sections:
        parts.append(f"## {section.title}")
        parts.append("")
        if not section.stories:
            parts.append("Nothing sourced today.")
            parts.append("")
            continue
        for story in section.stories:
            parts.extend(_markdown_story(story))
    parts.append("## What to watch")
    parts.append("")
    for item in digest.watch:
        parts.append(f"- {_md(item)}")
    parts.append("")
    parts.append("---")
    parts.append("")
    parts.append("Stories without a source link are omitted.")
    parts.append("")
    parts.append(_footer_line(digest))
    for note in digest.notes:
        parts.append("")
        parts.append(_md(note))
    parts.append("")
    return "\n".join(parts)


def _markdown_story(story: Story) -> list[str]:
    lines = [
        f"### [{region_label(story.region)}] {_md(story.headline)}",
        "",
        _md(story.summary),
        "",
    ]
    if story.original_title:
        lines.append(f"Original ({story.original_language}): {_md(story.original_title)}")
        lines.append("")
    lines.append(
        f"{story.confidence} · [{_md(story.source)}]({story.url}) · {region_label(story.region)}"
    )
    lines.append("")
    return lines


def _footer_line(digest: Digest) -> str:
    if digest.live:
        return f"{APP_NAME} · model {digest.model} · non-English sources are summarized in English; the link and credit stay on the original."
    return f"{APP_NAME} · model {digest.model} · illustrative or degraded output, not a live Grok search."


def _spark_svg(values: list[float], trend: str) -> str:
    usable = values[-24:]
    if len(usable) < 2:
        return ""
    width, height = 128, 36
    low, high = min(usable), max(usable)
    span = high - low or 1
    points = []
    for index, value in enumerate(usable):
        x = index * (width / (len(usable) - 1))
        y = height - 3 - ((value - low) / span) * (height - 6)
        points.append(f"{x:.1f},{y:.1f}")
    color = "#0d6b45" if trend == "up" else "#a3262a" if trend == "down" else "#5e584c"
    return (
        f'<svg class="spark" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
        f'role="img" aria-label="recent daily closes">'
        f'<polyline fill="none" stroke="{color}" stroke-width="2" points="{" ".join(points)}"/>'
        f"</svg>"
    )


def render_html(digest: Digest) -> str:
    title = html.escape(f"{APP_NAME} — {digest.display_date or digest.date}")
    sections = "\n".join(_html_section(section) for section in digest.sections)
    watch = "\n".join(f"<li>{html.escape(item)}</li>" for item in digest.watch)
    counts = region_counts(digest)
    regions = ""
    if counts:
        bits = "".join(
            f'<span class="stamp {html.escape(region)}">{html.escape(region_label(region))} {count}</span>'
            for region, count in counts
        )
        regions = f'<p class="regions">{bits}</p>'
    notes = "".join(f"<p class='note'>{html.escape(note)}</p>" for note in digest.notes)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
:root {{
  --paper: #f3efe4;
  --ink: #1b1914;
  --muted: #5e584c;
  --rule: #1b1914;
  --up: #0d6b45;
  --down: #a3262a;
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0;
  background: var(--paper);
  color: var(--ink);
  font-family: "Iowan Old Style", Palatino, "Palatino Linotype", Georgia, serif;
  line-height: 1.45;
}}
article {{
  max-width: 42rem;
  margin: 0 auto;
  padding: 2.5rem 1.25rem 4rem;
}}
.brand {{
  font-family: ui-sans-serif, "Segoe UI", sans-serif;
  font-weight: 700;
  letter-spacing: 0.18em;
  font-size: 0.78rem;
  margin: 0;
}}
header {{
  border-top: 3px solid var(--rule);
  border-bottom: 1px solid var(--rule);
  padding: 0.8rem 0 1rem;
  margin-bottom: 1.25rem;
}}
.tagline {{ color: var(--muted); margin: 0.35rem 0 0; font-size: 0.95rem; }}
h1 {{ font-size: 1.7rem; line-height: 1.2; font-weight: 600; margin: 0.8rem 0 0.3rem; }}
.date {{ margin: 0; color: var(--muted); font-family: ui-sans-serif, "Segoe UI", sans-serif; font-size: 0.85rem; }}
.tape {{
  display: flex;
  gap: 1rem;
  align-items: center;
  justify-content: space-between;
  border-bottom: 1px solid #d9d2c3;
  padding: 0.8rem 0;
  margin-bottom: 0.6rem;
}}
.price {{ font-variant-numeric: tabular-nums; font-size: 1.6rem; margin: 0; }}
.change {{ font-family: ui-sans-serif, "Segoe UI", sans-serif; font-variant-numeric: tabular-nums; margin: 0.15rem 0 0; }}
.up {{ color: var(--up); }}
.down {{ color: var(--down); }}
.meta, .note, footer {{ color: var(--muted); font-family: ui-sans-serif, "Segoe UI", sans-serif; font-size: 0.82rem; }}
a {{ color: inherit; }}
.regions {{ display: flex; flex-wrap: wrap; gap: 0.4rem; }}
.stamp {{
  font-family: ui-sans-serif, "Segoe UI", sans-serif;
  font-size: 0.68rem;
  letter-spacing: 0.06em;
  text-transform: uppercase;
  border: 1px solid currentColor;
  padding: 0.12rem 0.4rem;
  color: var(--muted);
}}
.north_america {{ color: {_REGION_COLORS["north_america"]}; }}
.china {{ color: {_REGION_COLORS["china"]}; }}
.europe {{ color: {_REGION_COLORS["europe"]}; }}
.middle_east {{ color: {_REGION_COLORS["middle_east"]}; }}
.asia_pacific {{ color: {_REGION_COLORS["asia_pacific"]}; }}
.latin_america {{ color: {_REGION_COLORS["latin_america"]}; }}
.africa {{ color: {_REGION_COLORS["africa"]}; }}
.global {{ color: {_REGION_COLORS["global"]}; }}
.unknown {{ color: {_REGION_COLORS["unknown"]}; }}
h2 {{
  font-family: ui-sans-serif, "Segoe UI", sans-serif;
  font-size: 0.78rem;
  letter-spacing: 0.14em;
  text-transform: uppercase;
  margin: 1.6rem 0 0.4rem;
  border-bottom: 1px solid #d9d2c3;
  padding-bottom: 0.25rem;
}}
.story {{ margin: 0 0 1rem; }}
.story h3 {{ font-size: 1.15rem; margin: 0.2rem 0; font-weight: 600; }}
.original {{ font-style: italic; }}
.empty {{ color: var(--muted); }}
footer {{ border-top: 3px solid var(--rule); margin-top: 2rem; padding-top: 0.8rem; }}
@media (max-width: 600px) {{
  article {{ padding: 1.25rem 1rem 3rem; }}
  .tape {{ flex-direction: column; align-items: flex-start; }}
  h1 {{ font-size: 1.4rem; }}
}}
</style>
</head>
<body>
<article>
<header>
  <p class="brand">{APP_NAME}</p>
  <p class="tagline">{html.escape(TAGLINE)}</p>
  <h1>{html.escape(digest.headline)}</h1>
  <p class="date">{html.escape(digest.display_date or digest.date)}</p>
</header>
{_html_tape(digest)}
{regions}
{sections}
<h2>What to watch</h2>
<ol>
{watch}
</ol>
<footer>
  <p>Stories without a source link are omitted. Non-English sources are summarized in English; the link and the credit stay on the original.</p>
  <p>{html.escape(_footer_line(digest))}</p>
  {notes}
</footer>
</article>
</body>
</html>
"""


def _html_tape(digest: Digest) -> str:
    stock = digest.stock
    if not stock.ok or stock.price is None:
        detail = html.escape(stock.error or "no data")
        return f"<section class='tape'><p>TSLA snapshot unavailable ({detail}). The rest of the brief does not depend on it.</p></section>"
    tone = "up" if (stock.change or 0) > 0 else "down" if (stock.change or 0) < 0 else ""
    as_of = f"as of {html.escape(stock.as_of)} · " if stock.as_of else ""
    return (
        "<section class='tape'>"
        "<div>"
        f"<p class='price'>{html.escape(_money(stock.price, stock.currency))}</p>"
        f"<p class='change {tone}'>TSLA {html.escape(_change(digest))} · 5-day {html.escape(stock.trend)}</p>"
        f"<p class='meta'>Nasdaq listing · {as_of}<a href='{html.escape(stock.source_url)}'>Yahoo Finance</a></p>"
        "</div>"
        f"{_spark_svg(stock.closes, stock.trend)}"
        "</section>"
    )


def _html_section(section: Section) -> str:
    if not section.stories:
        body = "<p class='empty'>Nothing sourced today.</p>"
    else:
        body = "\n".join(_html_story(story) for story in section.stories)
    return f"<section><h2>{html.escape(section.title)}</h2>{body}</section>"


def _html_story(story: Story) -> str:
    original = ""
    if story.original_title:
        lang = story.original_language if story.original_language.isalpha() or "-" in story.original_language else ""
        lang_attr = f" lang='{html.escape(lang)}'" if lang and lang != "unknown" else ""
        original = (
            f"<p class='original'{lang_attr}>Original ({html.escape(story.original_language)}): "
            f"{html.escape(story.original_title)}</p>"
        )
    stamp = (
        f"<span class='stamp {html.escape(story.region)}'>{html.escape(region_label(story.region))}</span>"
    )
    return (
        "<div class='story'>"
        f"<p>{stamp}</p>"
        f"<h3>{html.escape(story.headline)}</h3>"
        f"<p>{html.escape(story.summary)}</p>"
        f"{original}"
        "<p class='meta'>"
        f"{html.escape(story.confidence)} · "
        f"<a href='{html.escape(story.url, quote=True)}'>{html.escape(story.source)}</a>"
        "</p></div>"
    )
