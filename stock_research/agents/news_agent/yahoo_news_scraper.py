"""Collect the latest Yahoo Finance news of one Indian stock.

Only articles in the HTML of the listing page are found. Yahoo may rate-limit or block
requests; the scraper then stops and reports it instead of working around it.
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

BASE_URL = "https://finance.yahoo.com"
NEWS_URL = BASE_URL + "/quote/{symbol}/latest-news/"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://finance.yahoo.com/",
}
# NSE and BSE; Yahoo lists partly different articles for the two.
EXCHANGE_SUFFIXES = (".NS", ".BO")
DEFAULT_MAX_ARTICLES = 20
DEFAULT_DELAY = 1.5


class YahooBlockedError(RuntimeError):
    """Yahoo refused the request; more requests would only make it worse."""


def get_soup(session: requests.Session, url: str) -> BeautifulSoup:
    response = session.get(url, timeout=(15, 35))
    if response.status_code in (401, 403, 429):
        raise YahooBlockedError(
            f"Yahoo Finance returned HTTP {response.status_code}; the request may be "
            "blocked or rate-limited, try later"
        )
    response.raise_for_status()
    return BeautifulSoup(response.text, "html.parser")


def clean_text(value: str) -> str:
    """Normalize whitespace while preserving paragraph boundaries."""
    value = value.replace("\xa0", " ")
    lines = [re.sub(r"\s+", " ", line).strip() for line in value.splitlines()]
    return "\n".join(line for line in lines if line)


def is_yahoo_article_url(url: str) -> bool:
    parsed = urlparse(url)
    return (
        parsed.netloc.endswith("yahoo.com")
        and parsed.path.endswith(".html")
        and "/articles/" in parsed.path
    )


def extract_listing_articles(soup: BeautifulSoup) -> list[dict[str, str]]:
    """Find article headline/link pairs in the listing HTML."""
    found: dict[str, dict[str, str]] = {}

    for anchor in soup.select("a[href]"):
        headline = clean_text(anchor.get_text(" ", strip=True))
        href = urljoin(BASE_URL, anchor.get("href", ""))

        if not headline or not is_yahoo_article_url(href):
            continue
        if len(headline) < 12:
            continue

        # Keep the first useful headline for each canonical URL.
        canonical = href.split("?", 1)[0]
        found.setdefault(canonical, {"headline": headline, "url": canonical})

    return list(found.values())


def walk_jsonld(value: Any):
    """Yield JSON-LD dictionaries, including nested @graph structures."""
    if isinstance(value, dict):
        yield value
        graph = value.get("@graph")
        if isinstance(graph, list):
            for item in graph:
                yield from walk_jsonld(item)
    elif isinstance(value, list):
        for item in value:
            yield from walk_jsonld(item)


def extract_jsonld_article(soup: BeautifulSoup) -> tuple[str, str, str]:
    """Return (headline, date, body) from structured article metadata if present."""
    headline = date = body = ""

    for tag in soup.select('script[type="application/ld+json"]'):
        raw = tag.string or tag.get_text()
        if not raw.strip():
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue

        for item in walk_jsonld(data):
            kind = item.get("@type", [])
            if isinstance(kind, str):
                kind = [kind]
            if not any(x in ("NewsArticle", "Article", "ReportageNewsArticle") for x in kind):
                continue

            headline = headline or str(item.get("headline", "")).strip()
            date = date or str(
                item.get("datePublished") or item.get("dateCreated") or ""
            ).strip()

            article_body = item.get("articleBody")
            if isinstance(article_body, str):
                body = body or clean_text(article_body)

    return headline, date, body


def extract_article_content(soup: BeautifulSoup) -> tuple[str, str, str]:
    """Extract headline, publication date, and article text."""
    headline, date, body = extract_jsonld_article(soup)

    if not headline:
        meta = soup.find("meta", property="og:title")
        if meta and meta.get("content"):
            headline = clean_text(meta["content"])

    if not date:
        for selector, attr in (
            ('meta[property="article:published_time"]', "content"),
            ('meta[name="date"]', "content"),
            ('meta[name="pubdate"]', "content"),
            ("time[datetime]", "datetime"),
        ):
            node = soup.select_one(selector)
            if node and node.get(attr):
                date = node.get(attr).strip()
                break

    if not body:
        # Yahoo's markup changes; try common article-body containers first.
        selectors = [
            '[data-testid="article-body"]',
            'div[class*="article-body"]',
            'div[class*="body-wrap"]',
            "article",
            "main",
        ]
        for selector in selectors:
            container = soup.select_one(selector)
            if not container:
                continue

            paragraphs = [
                clean_text(p.get_text(" ", strip=True))
                for p in container.select("p")
            ]
            paragraphs = [
                p for p in paragraphs
                if len(p) > 35
                and not p.lower().startswith(("read more", "also read", "advertisement"))
            ]
            candidate = "\n\n".join(paragraphs)
            if len(candidate) > len(body):
                body = candidate
            if len(body) > 250:
                break

    # Last fallback: collect substantial paragraphs from the document.
    if len(body) < 80:
        paragraphs = [
            clean_text(p.get_text(" ", strip=True))
            for p in soup.select("p")
        ]
        paragraphs = [p for p in paragraphs if len(p) > 50]
        body = max(body, "\n\n".join(paragraphs), key=len)

    return headline, date, body


def yahoo_symbols(symbol: str) -> list[str]:
    symbol = symbol.strip().upper()
    if symbol.endswith(EXCHANGE_SUFFIXES):
        return [symbol]
    return [symbol + suffix for suffix in EXCHANGE_SUFFIXES]


def extract_company_name(soup: BeautifulSoup, yahoo_symbol: str) -> str | None:
    """Company name from a page title like "Tata Consultancy ... Limited (TCS.NS) ..."."""
    title = soup.title.get_text() if soup.title else ""
    name, found, _ = title.partition(f"({yahoo_symbol})")
    return clean_text(name) or None if found else None


def parse_date(text: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def scrape_news(
    symbol: str,
    max_articles: int = DEFAULT_MAX_ARTICLES,
    delay: float = DEFAULT_DELAY,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Return the company name, the articles (newest first) and any errors.

    Raises RuntimeError if no listing page could be read.
    """
    session = session or requests.Session()
    session.headers.update(HEADERS)
    company_name = None
    errors: list[str] = []
    not_listed: list[str] = []
    listings: list[list[dict[str, str]]] = []
    for yahoo_symbol in yahoo_symbols(symbol):
        try:
            soup = get_soup(session, NEWS_URL.format(symbol=quote(yahoo_symbol)))
        except YahooBlockedError as exc:
            errors.append(f"News list of {yahoo_symbol}: {exc}")
            break
        except requests.RequestException as exc:
            # Normal for a company listed on one exchange, or under another BSE name.
            missing = getattr(exc.response, "status_code", None) == 404
            (not_listed if missing else errors).append(f"News list of {yahoo_symbol}: {exc}")
            continue
        name = extract_company_name(soup, yahoo_symbol)
        listed = extract_listing_articles(soup)
        if not name and not listed:
            errors.append(
                f"News list of {yahoo_symbol}: not a stock page (unknown symbol, or a "
                "consent or bot-check page)"
            )
            continue
        company_name = company_name or name
        listings.append(listed)
    if not listings:
        raise RuntimeError("; ".join(errors + not_listed))

    # Alternate between the exchanges, so the limit does not cut off only one of them.
    links: dict[str, str] = {}
    for position in range(max(map(len, listings))):
        for listed in listings:
            if position < len(listed):
                links.setdefault(listed[position]["url"], listed[position]["headline"])

    articles: list[dict[str, str]] = []
    for index, (url, listed_headline) in enumerate(list(links.items())[:max_articles]):
        if index:
            time.sleep(max(0.0, delay))
        logger.info("Fetching %s", url)
        try:
            headline, date, content = extract_article_content(get_soup(session, url))
        except YahooBlockedError as exc:
            errors.append(f"{url}: {exc}")
            break
        except requests.RequestException as exc:
            errors.append(f"{url}: {exc}")
            continue
        if not content:
            errors.append(f"{url}: no article text found")
            continue
        articles.append({
            "headline": headline or listed_headline,
            "date": date,
            "content": content,
            "url": url,
        })

    # The same story is sometimes published under two addresses.
    unique = {
        re.sub(r"\W+", " ", article["headline"]).casefold(): article
        for article in reversed(articles)
    }
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    return {
        "company_name": company_name,
        "articles": sorted(
            unique.values(),
            key=lambda article: parse_date(article["date"]) or oldest,
            reverse=True,
        ),
        "errors": errors,
    }
