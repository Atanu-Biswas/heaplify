"""Internet access for agents, through the web search tool of OpenRouter.

The model itself has no internet access. With the tool in the request, OpenRouter runs the
search on its servers and returns the pages it found. Only the text and the links of these
pages are used here; the answer of the search model is ignored.
"""

from __future__ import annotations

import re
import time
from typing import Any

import requests

from stock_research.config.settings import settings
from stock_research.progress import step

MAX_RESULTS = 4
MAX_PAGE_CHARACTERS = 5_000
# A search that takes longer is skipped by the growth agent anyway.
TIMEOUT = 30


class WebSearchError(RuntimeError):
    pass


def search_web(query: str, max_results: int = MAX_RESULTS) -> list[dict[str, str]]:
    """Search once and return the pages as {"title", "url", "content"}."""
    if not (settings.OPEN_ROUTER_API_KEY and settings.OPEN_ROUTER_SUMMARY_MODEL):
        raise WebSearchError("OPEN_ROUTER_API_KEY or OPEN_ROUTER_SUMMARY_MODEL is not configured")
    started = time.monotonic()
    try:
        response = requests.post(
            f"{settings.OPENROUTER_BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {settings.OPEN_ROUTER_API_KEY}"},
            json={
                "model": settings.OPEN_ROUTER_SUMMARY_MODEL,
                "messages": [{
                    "role": "user",
                    "content": (
                        "Search the web once with exactly this query, then answer in at most "
                        f"two sentences and cite every page you found: {query}"
                    ),
                }],
                "tools": [{
                    "type": "openrouter:web_search",
                    "parameters": {"max_results": max_results, "max_total_results": max_results},
                }],
                "max_tokens": 400,
                "usage": {"include": True},
            },
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        message = response.json()["choices"][0]["message"]
    except (requests.RequestException, ValueError, LookupError, TypeError) as exc:
        raise WebSearchError(f"Web search failed for {query!r}: {exc}") from exc

    pages: dict[str, dict[str, Any]] = {}
    for annotation in message.get("annotations") or []:
        citation = annotation.get("url_citation") or {}
        url, content = citation.get("url"), (citation.get("content") or "").strip()
        if url and content:
            pages.setdefault(url, {
                "title": re.sub(r"\s+", " ", citation.get("title") or url).strip(),
                "url": url,
                "content": content[:MAX_PAGE_CHARACTERS],
            })
    usage = response.json().get("usage")
    usage = usage if isinstance(usage, dict) else {}
    # For the live view: what the search cost, as far as OpenRouter reports it.
    figures = {
        name: usage.get(key) for name, key in (
            ("input_tokens", "prompt_tokens"), ("output_tokens", "completion_tokens"),
            ("cost", "cost"),
        )
        if isinstance(usage.get(key), (int, float)) and not isinstance(usage.get(key), bool)
    }
    step(
        f"Found {len(pages)} page{'' if len(pages) == 1 else 's'} for: {query}",
        search=query, state="done", pages=len(pages),
        seconds=round(time.monotonic() - started, 1), **figures,
    )
    return list(pages.values())
