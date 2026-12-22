"""NSE shares and their ISIN, from the public instrument list of Upstox."""

from __future__ import annotations

import gzip
import json
import re
import threading
import time
from dataclasses import dataclass

import requests

INSTRUMENTS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
MAX_AGE_SECONDS = 24 * 60 * 60
# Series of shares: normal, trade-to-trade, and small companies. Others are bonds or warrants.
SHARE_SERIES = ("EQ", "BE", "BZ", "SM", "ST")
# Exchange traded funds are listed like shares, but have no financial statements.
_FUND = re.compile(r"\bETF\b|ETF$|BEES$|\bAM[CL]\b|AML\s*-|AMC\s*-|\bMF\b", re.IGNORECASE)

_lock = threading.Lock()
_shares: dict[str, Stock] = {}
_loaded_at = float("-inf")


class UnknownSymbolError(LookupError):
    pass


@dataclass(frozen=True)
class Stock:
    symbol: str
    isin: str
    name: str


def normalize_symbol(symbol: str) -> str:
    """"tcs", "NSE:TCS" and "TCS.NS" all mean TCS."""
    return symbol.strip().upper().removeprefix("NSE:").removesuffix(".NS").strip()


def _load() -> dict[str, Stock]:
    """Shares by symbol. Loaded once a day."""
    global _shares, _loaded_at
    with _lock:
        if time.monotonic() - _loaded_at > MAX_AGE_SECONDS:
            response = requests.get(INSTRUMENTS_URL, timeout=60)
            response.raise_for_status()
            items = json.loads(gzip.decompress(response.content))
            shares: dict[str, Stock] = {}
            for series in SHARE_SERIES:
                for item in items:
                    symbol = str(item.get("trading_symbol") or "").upper()
                    name = str(item.get("name") or "")
                    if (
                        item.get("segment") == "NSE_EQ"
                        and item.get("instrument_type") == series
                        and item.get("isin")
                        and not _FUND.search(name) and not _FUND.search(symbol)
                    ):
                        shares.setdefault(symbol, Stock(symbol, item["isin"], name))
            if not shares:
                raise ValueError("the instrument list contains no shares")
            _shares, _loaded_at = shares, time.monotonic()
        return _shares


def find_stock(symbol: str) -> Stock:
    """The share with exactly this symbol. A similar symbol or name is only suggested."""
    shares = _load()
    symbol = normalize_symbol(symbol)
    if symbol in shares:
        return shares[symbol]
    similar = [f"{stock.symbol} ({stock.name.title()})" for stock in search(symbol, 5)]
    hint = f" Did you mean: {', '.join(similar)}?" if similar and len(symbol) >= 3 else ""
    raise UnknownSymbolError(f"{symbol} is not the symbol of a share on the NSE.{hint}")


def find_isin(symbol: str) -> str:
    return find_stock(symbol).isin


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9&]+", text.casefold())


def search(query: str, limit: int = 10) -> list[Stock]:
    """Shares whose symbol or name matches, the best matches first."""
    query = normalize_symbol(query)
    wanted = _words(query)
    if not wanted:
        return []
    found: list[tuple[int, str, Stock]] = []
    for stock in _load().values():
        words = _words(stock.name)
        joined = "".join(words)
        if stock.symbol == query:
            rank = 0
        elif stock.symbol.startswith(query):
            rank = 1
        elif all(any(word.startswith(part) for word in words) for part in wanted):
            # "tata cons" finds Tata Consultancy, "reliance ind" Reliance Industries.
            rank = 2 if words and words[0].startswith(wanted[0]) else 3
        elif "".join(wanted) in joined:
            rank = 4
        else:
            continue
        found.append((rank, stock.symbol, stock))
    found.sort(key=lambda entry: (entry[0], len(entry[1]), entry[1]))
    return [stock for _, _, stock in found[:limit]]
