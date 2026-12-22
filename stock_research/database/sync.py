"""Run a data-source tool against the database: reuse what has not changed."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Callable

from .source_store import SourceStore

USABLE_SUMMARIES = ("completed", "needs_review")


@dataclass(frozen=True)
class Filing:
    """One item listed by a source, before its files are downloaded."""

    key: str
    metadata: dict[str, str]
    fingerprint: str
    record_date: date | None = None
    published_at: datetime | None = None


def fingerprint(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sync_filings(
    store: SourceStore | None,
    source: str,
    symbol: str,
    filings: list[Filing],
    process: Callable[[int], dict | None],
    *,
    from_date: date | None = None,
    to_date: date | None = None,
) -> tuple[list[dict], dict | None]:
    """Return the tool output of every filing, in order, and the run statistics.

    process(index) downloads and summarizes filings[index]; it is called only for
    filings that are not stored yet. Its result needs an "llm_summary" dictionary
    and may set "incomplete" if a file could not be read. It may return None for a
    filing that has nothing to summarize; that filing is then left out of the output
    and not saved. With store=None every filing is processed and nothing is saved.
    """
    if store is None:
        processed = [process(index) for index in range(len(filings))]
        return [output for output in processed if output is not None], None

    run_id = store.start_run(source, symbol, from_date, to_date)
    counts = {"new": 0, "updated": 0, "unchanged": 0, "failed": 0}
    errors: list[dict] = []
    outputs: dict[int, dict] = {}
    # Oldest first, so a revision gets a higher version than the original.
    order = sorted(
        range(len(filings)),
        key=lambda i: (
            filings[i].published_at.timestamp() if filings[i].published_at else 0.0,
            -i,
        ),
    )
    try:
        for index in order:
            filing = filings[index]
            stored = store.find_version(
                source, symbol, filing.key, filing.fingerprint
            )
            if stored is not None and stored["summary_status"] != "partial":
                store.confirm_version(stored)
                outputs[index] = stored["payload"]
                counts["unchanged"] += 1
                continue

            output = process(index)
            if output is None:
                continue
            outputs[index] = output
            llm_summary = output["llm_summary"]
            if llm_summary["status"] not in USABLE_SUMMARIES:
                # Not saved: stored data stays current and the next run retries.
                counts["failed"] += 1
                errors.append({"key": filing.key, "error": llm_summary.get("reason")})
                continue
            incomplete = bool(output.get("incomplete"))
            if stored is not None and incomplete:
                store.confirm_version(stored)
                counts["unchanged"] += 1
                continue
            version = store.save_version(
                source,
                symbol,
                record_key=filing.key,
                record_date=filing.record_date,
                published_at=filing.published_at,
                fingerprint=filing.fingerprint,
                metadata=filing.metadata,
                summary=llm_summary["summary"],
                summary_status="partial" if incomplete else llm_summary["status"],
                payload=output,
                run_id=run_id,
            )
            counts["new" if version == 1 else "updated"] += 1
    except BaseException as exc:
        errors.append({"key": None, "error": f"{type(exc).__name__}: {exc}"})
        store.finish_run(run_id, "failed", counts, errors)
        raise
    store.finish_run(run_id, "partial" if errors else "completed", counts, errors)
    return (
        [outputs[index] for index in sorted(outputs)],
        {"run_id": run_id, **counts, "errors": errors},
    )
