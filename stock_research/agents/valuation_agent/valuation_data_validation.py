from __future__ import annotations

from typing import Iterable


VALID_STATUSES = {
    "validated",
    "provisional",
    "unavailable",
    "unmapped",
    "conflicting",
    "invalid",
}


def validate_metric(
    *,
    metric: str,
    value: object,
    period: str,
    reporting_basis: str = "CONSOLIDATED",
    source: str | None = None,
    source_field: str | None = None,
    unit: str = "INR_CRORE",
    retrieved_at: str | None = None,
) -> dict:
    if value is None:
        status = "unavailable"
    elif isinstance(value, (int, float)):
        status = "validated"
    else:
        status = "invalid"
    return {
        "metric": metric,
        "value": value,
        "unit": unit,
        "period": period,
        "reporting_basis": reporting_basis,
        "source": source,
        "source_field": source_field,
        "retrieved_at": retrieved_at,
        "status": status,
    }


def validate_series(
    values: dict[str, float | None],
    *,
    metric: str,
    reporting_basis: str = "CONSOLIDATED",
    source: str | None = None,
    source_field: str | None = None,
    unit: str = "INR_CRORE",
) -> dict[str, dict]:
    return {
        period: validate_metric(
            metric=metric,
            value=value,
            period=period,
            reporting_basis=reporting_basis,
            source=source,
            source_field=source_field,
            unit=unit,
        )
        for period, value in values.items()
    }


def find_conflicts(
    primary: dict[str, float],
    fallback: dict[str, float],
    *,
    metric: str,
) -> list[dict]:
    conflicts = []
    for period in sorted(set(primary) & set(fallback)):
        primary_value = primary.get(period)
        fallback_value = fallback.get(period)
        if primary_value in (None, 0) or fallback_value in (None, 0):
            continue
        if abs(primary_value - fallback_value) <= 1e-9:
            continue
        difference = (
            (primary_value - fallback_value) / abs(fallback_value)
        ) * 100
        conflicts.append({
            "metric": metric,
            "period": period,
            "primary_source_value": primary_value,
            "fallback_source_value": fallback_value,
            "difference_percent": round(difference, 4),
            "resolution_status": "unresolved",
        })
    return conflicts
