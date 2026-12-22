"""Tracing with Langfuse. Without LANGFUSE_* keys in .env, everything runs untraced.

One analysis is one trace: every agent, LLM call and web search with its input, output,
tokens, cost and time. All stocks of one API request share a session.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Iterator

from stock_research.config.settings import settings

logger = logging.getLogger(__name__)


@dataclass
class Trace:
    trace_id: str | None = None
    callbacks: list[Any] = field(default_factory=list)

    def url(self) -> str | None:
        if not self.trace_id:
            return None
        try:
            from langfuse import get_client

            return get_client().get_trace_url(trace_id=self.trace_id)
        except Exception as exc:
            logger.warning("No Langfuse URL for trace %s: %s", self.trace_id, exc)
            return None


def tracing_enabled() -> bool:
    return bool(settings.LANGFUSE_PUBLIC_KEY and settings.LANGFUSE_SECRET_KEY)


def _start(run_id: str) -> Trace:
    """A problem with tracing must never stop an analysis."""
    if not tracing_enabled():
        return Trace()
    try:
        from langfuse import get_client
        from langfuse.langchain import CallbackHandler

        trace_id = get_client().create_trace_id(seed=run_id)
        return Trace(trace_id, [CallbackHandler(trace_context={"trace_id": trace_id})])
    except Exception as exc:
        logger.warning("Langfuse tracing is off for %s: %s", run_id, exc)
        return Trace()


@contextmanager
def trace_run(run_id: str, symbol: str, batch_id: str) -> Iterator[Trace]:
    trace = _start(run_id)
    if not trace.callbacks:
        yield trace
        return
    from langfuse import propagate_attributes

    with propagate_attributes(
        session_id=batch_id,
        trace_name=f"stock analysis {symbol}",
        tags=[symbol],
        metadata={"run_id": run_id, "symbol": symbol},
    ):
        yield trace


def flush() -> None:
    """Send what is still waiting, before the process ends."""
    if tracing_enabled():
        try:
            from langfuse import get_client

            get_client().flush()
        except Exception as exc:
            logger.warning("Langfuse flush failed: %s", exc)
