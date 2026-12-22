"""What each agent is doing right now, as a list of events for the user interface.

An agent reports a step with `step("...")`. Calls to AI models are reported by the callback,
without any code in the agents. Nothing here may ever stop an analysis.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler

logger = logging.getLogger(__name__)

# fn(agent, kind, message); kinds: start, step, ai, done, error
Sink = Callable[[str, str, str], None]
# Key in config["configurable"] for the sink of a run
ON_PROGRESS = "on_progress"

_current: ContextVar[tuple[Sink, str] | None] = ContextVar("progress", default=None)


def _send(sink: Sink | None, agent: str, kind: str, message: str) -> None:
    if sink is None:
        return
    try:
        sink(agent, kind, message)
    except Exception:
        logger.warning("Progress of %s could not be saved", agent, exc_info=True)


@contextmanager
def agent_scope(sink: Sink | None, agent: str) -> Iterator[None]:
    """Steps reported inside, also from threads started with ContextThreadPoolExecutor,
    belong to this agent."""
    token = _current.set((sink, agent) if sink else None)
    try:
        yield
    finally:
        _current.reset(token)


def step(message: str) -> None:
    current = _current.get()
    if current:
        _send(current[0], current[1], "step", message)


def _model(serialized: dict[str, Any] | None, options: dict[str, Any]) -> str:
    params = options.get("invocation_params") or {}
    metadata = options.get("metadata") or {}
    kwargs = (serialized or {}).get("kwargs") or {}
    model = str(
        params.get("model") or params.get("model_name") or metadata.get("ls_model_name")
        or kwargs.get("model") or kwargs.get("model_name") or "AI model"
    )
    return model.rsplit("/", 1)[-1]  # Without the provider, such as openai/


class ProgressCallback(BaseCallbackHandler):
    """Reports every call to an AI model with the agent that made it."""

    def __init__(self, sink: Sink) -> None:
        self.sink = sink
        self._calls: dict[UUID, tuple[str, str, float]] = {}
        self._lock = threading.Lock()

    def on_chat_model_start(self, serialized, messages, *, run_id, **options) -> None:
        agent = (options.get("metadata") or {}).get("langgraph_node") or "analysis"
        model = _model(serialized, options)
        with self._lock:
            self._calls[run_id] = agent, model, time.monotonic()
        _send(self.sink, agent, "ai", f"Asking {model}")

    def on_llm_end(self, response, *, run_id, **options) -> None:
        with self._lock:
            call = self._calls.pop(run_id, None)
        if call is None:
            return
        agent, model, started = call
        usage = (getattr(response, "llm_output", None) or {}).get("token_usage") or {}
        tokens = usage.get("total_tokens")
        size = f", {tokens:,} tokens" if isinstance(tokens, int) else ""
        _send(self.sink, agent, "ai",
              f"Answer from {model} after {time.monotonic() - started:.0f} s{size}")

    def on_llm_error(self, error, *, run_id, **options) -> None:
        with self._lock:
            call = self._calls.pop(run_id, None)
        if call:
            _send(self.sink, call[0], "error", f"{call[1]} failed: {str(error)[:200]}")
