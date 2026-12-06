"""Nasdaq TSLA snapshot from Yahoo's public chart endpoint.

The price on the page always comes from this feed. Grok is told not to
invent one. If the feed fails, the brief still runs.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from grokwire.http import USER_AGENT, Transport
from grokwire.models import StockSnapshot

CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/TSLA?interval=1d&range=1mo"
QUOTE_URL = "https://finance.yahoo.com/quote/TSLA"


def trend_from_closes(closes: list[float]) -> str:
    usable = [value for value in closes if isinstance(value, (int, float))][-5:]
    if len(usable) < 2:
        return "unknown"
    first, last = usable[0], usable[-1]
    if last > first * 1.005:
        return "up"
    if last < first * 0.995:
        return "down"
    return "flat"


def parse_yahoo_chart(payload: dict) -> StockSnapshot:
    try:
        result = (payload.get("chart") or {}).get("result") or []
        if not result:
            error = (payload.get("chart") or {}).get("error") or {}
            description = error.get("description") if isinstance(error, dict) else None
            return StockSnapshot(error=description or "market feed returned no chart", source_url=QUOTE_URL)
        meta = result[0].get("meta") or {}
        price = meta.get("regularMarketPrice")
        previous = meta.get("chartPreviousClose", meta.get("previousClose"))
        closes: list[float] = []
        quotes = (result[0].get("indicators") or {}).get("quote") or []
        if quotes and isinstance(quotes[0], dict):
            for value in quotes[0].get("close") or []:
                if isinstance(value, (int, float)):
                    closes.append(float(value))
        if not isinstance(price, (int, float)):
            return StockSnapshot(error="price missing from market feed", source_url=QUOTE_URL, closes=closes)
        price_f = float(price)
        previous_f = float(previous) if isinstance(previous, (int, float)) else None
        change = None
        percent = None
        if previous_f:
            change = price_f - previous_f
            percent = (change / previous_f) * 100
        as_of = ""
        stamp = meta.get("regularMarketTime")
        if isinstance(stamp, (int, float)):
            as_of = datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        return StockSnapshot(
            symbol=str(meta.get("symbol") or "TSLA"),
            price=price_f,
            previous_close=previous_f,
            change=change,
            change_percent=percent,
            currency=str(meta.get("currency") or "USD"),
            as_of=as_of,
            trend=trend_from_closes(closes),
            closes=closes,
            source_url=QUOTE_URL,
        )
    except (AttributeError, IndexError, TypeError, ValueError) as exc:
        return StockSnapshot(error=f"could not read market feed ({exc})", source_url=QUOTE_URL)


def stock_from_fixture(raw: dict | None) -> StockSnapshot:
    """A fixture may pass a finished snapshot, including the fields we compute."""
    if not raw:
        return StockSnapshot(error="fixture did not include a market snapshot")
    if raw.get("error"):
        return StockSnapshot(error=str(raw["error"]), source_url=QUOTE_URL)
    closes = [float(value) for value in raw.get("closes") or [] if isinstance(value, (int, float))]
    price = raw.get("price")
    previous = raw.get("previous_close")
    if not isinstance(price, (int, float)):
        return StockSnapshot(error="fixture snapshot has no price", source_url=QUOTE_URL)
    price_f = float(price)
    previous_f = float(previous) if isinstance(previous, (int, float)) else None
    change = price_f - previous_f if previous_f is not None else None
    percent = (change / previous_f) * 100 if change is not None and previous_f else None
    return StockSnapshot(
        symbol=str(raw.get("symbol") or "TSLA"),
        price=price_f,
        previous_close=previous_f,
        change=change,
        change_percent=percent,
        currency=str(raw.get("currency") or "USD"),
        as_of=str(raw.get("as_of") or ""),
        trend=str(raw.get("trend") or trend_from_closes(closes)),
        closes=closes,
        source_url=str(raw.get("source_url") or QUOTE_URL),
    )


def fetch_stock(transport: Transport, timeout: float = 10) -> StockSnapshot:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    try:
        status, body = transport("GET", CHART_URL, headers, None, timeout)
    except Exception as exc:  # network errors stay on the snapshot, not the brief
        return StockSnapshot(error=f"market feed failed ({exc})", source_url=QUOTE_URL)
    if status >= 400:
        return StockSnapshot(error=f"market feed returned HTTP {status}", source_url=QUOTE_URL)
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return StockSnapshot(error="market feed returned invalid JSON", source_url=QUOTE_URL)
    if not isinstance(payload, dict):
        return StockSnapshot(error="market feed returned invalid JSON", source_url=QUOTE_URL)
    return parse_yahoo_chart(payload)
