"""Uniform access to the results that the agents leave in the state."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def agent_summary(name: str, result: dict[str, Any]) -> Any:
    """The summary of an agent; for the governance agent the latest one of each source."""
    if name == "management_governance":
        return {
            code: source["records"][0]["summary"]
            for code, source in (result.get("sources") or {}).items()
            if source.get("records")
        }
    return result.get("summary")


def agent_report(result: dict[str, Any]) -> Any:
    """The detailed report behind the summary, if the agent stored one."""
    path = (result.get("report_ref") or {}).get("path")
    if not path:
        return None
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
