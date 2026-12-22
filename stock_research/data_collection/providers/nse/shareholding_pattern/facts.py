"""Compare two filings and write them as ready-to-quote text for the LLM.

All arithmetic and unit conversion happens here, so the LLM only copies numbers.
"""

from __future__ import annotations

from .xbrl_parser import PROMOTERS, PUBLIC

# Parent rows; left out of "largest moves" so a change is not listed twice.
_TOTAL_ROWS = {
    "indian", "foreign", PUBLIC, "institutionsdomestic", "institutionsforeign",
    "institutions", "noninstitutions",
}
_MAX_PROMOTERS_LISTED = 10
_MAX_HOLDER_MOVES = 10
_MAX_OWNERS_LISTED = 5


def format_count(value: int) -> str:
    """12345678 -> 1,23,45,678 (Indian digit grouping)."""
    digits = str(abs(value))
    head, tail = digits[:-3], digits[-3:]
    parts = []
    while head:
        parts.insert(0, head[-2:])
        head = head[:-2]
    return ("-" if value < 0 else "") + ",".join([*parts, tail])


def format_shares(value: int) -> str:
    if abs(value) >= 10_000_000:
        return f"{value / 10_000_000:.2f} crore shares"
    if abs(value) >= 100_000:
        return f"{value / 100_000:.2f} lakh shares"
    return f"{format_count(value)} shares"


def format_percent(value: float) -> str:
    return "less than 0.01%" if 0 < value < 0.005 else f"{value:.2f}%"


def _points(before: float, after: float) -> float:
    # From the rounded values, so the text always adds up.
    return round(round(after, 2) - round(before, 2), 2)


def _direction(points: float) -> str:
    if points > 0:
        return f"increased by {points:.2f} percentage points"
    if points < 0:
        return f"decreased by {-points:.2f} percentage points"
    return "unchanged at two decimals"


def compute_changes(current: dict, previous: dict | None) -> dict | None:
    """Return category and holder changes since the previous filing."""
    if previous is None:
        return None
    empty = {"shares": 0, "percent": 0.0, "holders": 0}

    categories = {}
    for key in {**current["categories"], **previous["categories"]}:
        after = current["categories"].get(key, empty)
        before = previous["categories"].get(key, empty)
        categories[key] = {
            "label": (after if "label" in after else before)["label"],
            "before_percent": before["percent"],
            "after_percent": after["percent"],
            "points": _points(before["percent"], after["percent"]),
            "share_change": after["shares"] - before["shares"],
            "holder_change": after["holders"] - before["holders"],
        }

    def named(filing: dict) -> dict:
        return {
            (holder["section"], holder["name"].casefold()): holder
            for holder in filing["holders"]
            if holder["section"] != "other"
        }

    now, then = named(current), named(previous)
    holders = []
    for key in {**now, **then}:
        after, before = now.get(key), then.get(key)
        points = _points(
            before["percent"] if before else 0.0,
            after["percent"] if after else 0.0,
        )
        if points:
            holders.append({
                "name": (after or before)["name"],
                "section": key[0],
                "before_percent": before["percent"] if before else None,
                "after_percent": after["percent"] if after else None,
                "points": points,
            })
    holders.sort(key=lambda item: -abs(item["points"]))
    return {
        "categories": categories,
        "holders": holders,
        "total_share_change": current["total_shares"] - previous["total_shares"],
        "total_holder_change": current["total_holders"] - previous["total_holders"],
        "pledged_share_change": (
            current["promoter_pledged_shares"] - previous["promoter_pledged_shares"]
        ),
    }


def _share_change(value: int) -> str:
    if not value:
        return "share count unchanged"
    return f"{format_shares(abs(value))} {'more' if value > 0 else 'fewer'}"


def _holder_change_line(change: dict) -> str:
    kind = "Promoter" if change["section"] == "promoter" else "Public holder"
    name, before, after = (
        change["name"], change["before_percent"], change["after_percent"]
    )
    if before is None:
        return f"{kind} {name}: newly listed at {format_percent(after)}"
    if after is None:
        return f"{kind} {name}: no longer listed, was {format_percent(before)}"
    return (
        f"{kind} {name}: {_direction(change['points'])}, "
        f"from {format_percent(before)} to {format_percent(after)}"
    )


def build_facts(
    current: dict,
    previous: dict | None,
    changes: dict | None,
    previous_date: str | None,
) -> str:
    lines = ["== HOLDING BY CATEGORY =="]
    for category in current["categories"].values():
        holders = category["holders"]
        lines.append(
            f"{category['label']}: {format_percent(category['percent'])} "
            f"({format_shares(category['shares'])}; "
            f"{format_count(holders)} {'holder' if holders == 1 else 'holders'})"
        )
    if PROMOTERS not in current["categories"]:
        lines.append("Promoters: none (0%), the company has no promoter holding")
    lines.append(f"Total shares: {format_shares(current['total_shares'])}")
    lines.append(f"Total shareholders: {format_count(current['total_holders'])}")

    promoters = [h for h in current["holders"] if h["section"] == "promoter"]
    if promoters:
        lines.append("\n== PROMOTER HOLDERS ==")
        for holder in promoters[:_MAX_PROMOTERS_LISTED]:
            pledge = ""
            if holder["pledged_shares"]:
                share = holder["pledged_shares"] / holder["shares"] * 100
                pledge = f"; {format_percent(share)} of this holding is pledged"
            lines.append(f"{holder['name']}: {format_percent(holder['percent'])}{pledge}")
        if len(promoters) > _MAX_PROMOTERS_LISTED:
            lines.append(
                f"(largest {_MAX_PROMOTERS_LISTED} of {len(promoters)} promoter "
                "holders shown)"
            )

    lines.append("\n== PUBLIC HOLDERS DISCLOSED BY NAME (generally above 1%) ==")
    public = [h for h in current["holders"] if h["section"] == "public"]
    lines += [f"{h['name']}: {format_percent(h['percent'])}" for h in public]
    if not public:
        lines.append("None")

    lines.append("\n== RISK AND DILUTION ==")
    pledged = current["promoter_pledged_shares"]
    promoter_shares = current["categories"].get(PROMOTERS, {}).get("shares", 0)
    if pledged and promoter_shares:
        lines.append(
            f"Promoter shares pledged or encumbered: {format_shares(pledged)}, "
            f"{format_percent(pledged / promoter_shares * 100)} of promoter holding"
        )
    elif promoter_shares:
        lines.append("Promoter shares pledged or encumbered: none")
    dilution = current["convertible_warrant_esop_shares"]
    lines.append(
        "Shares that may be issued from convertibles, warrants and ESOPs: "
        + (
            f"{format_shares(dilution)}, equal to "
            f"{format_percent(dilution / current['total_shares'] * 100)} "
            "of current total shares"
            if dilution else "none reported"
        )
    )
    for label, key in (
        ("Of these, ESOPs", "esop_shares"),
        ("Locked-in shares", "locked_in_shares"),
        ("Partly paid shares", "partly_paid_shares"),
        ("Shares held by custodian for ADRs/GDRs (excluded from all percentages)",
         "depository_receipt_shares"),
    ):
        if current[key]:
            lines.append(f"{label}: {format_shares(current[key])}")

    owners = current["beneficial_owners"]
    if owners:
        lines.append("\n== SIGNIFICANT BENEFICIAL OWNERS (who ultimately control shares) ==")
        lines += owners[:_MAX_OWNERS_LISTED]
        if len(owners) > _MAX_OWNERS_LISTED:
            lines.append(f"({len(owners)} in total)")
    if current["notes"]:
        lines.append("\n== COMPANY NOTES ==")
        lines += current["notes"]

    if changes is None or previous is None:
        lines.append("\n== CHANGE SINCE PREVIOUS FILING ==\nNOT AVAILABLE")
        return "\n".join(lines)

    lines.append(f"\n== CHANGE SINCE PREVIOUS FILING (as on {previous_date}) ==")
    same_share_count = not changes["total_share_change"]
    if same_share_count:
        lines.append("Total shares of the company: unchanged")
    else:
        lines.append(
            "Total shares of the company changed from "
            f"{format_shares(previous['total_shares'])} to "
            f"{format_shares(current['total_shares'])}; percentages can move "
            "without any holder buying or selling"
        )
    lines.append(
        "Total shareholders: "
        f"{format_count(previous['total_holders'])} to "
        f"{format_count(current['total_holders'])} ("
        + (
            f"{format_count(abs(changes['total_holder_change']))} "
            + ("more)" if changes["total_holder_change"] > 0 else "fewer)")
            if changes["total_holder_change"] else "unchanged)"
        )
    )
    for change in changes["categories"].values():
        if not change["points"] and not change["share_change"]:
            lines.append(f"{change['label']}: unchanged")
            continue
        detail = (
            f"; {_share_change(change['share_change'])}" if same_share_count else ""
        )
        lines.append(
            f"{change['label']}: {_direction(change['points'])}, from "
            f"{format_percent(change['before_percent'])} to "
            f"{format_percent(change['after_percent'])}{detail}"
        )
    pledge_change = changes["pledged_share_change"]
    if pledge_change:
        lines.append(
            "Promoter shares pledged or encumbered: "
            f"{format_shares(previous['promoter_pledged_shares'])} to "
            f"{format_shares(pledged)}"
        )

    moves = sorted(
        (
            change
            for key, change in changes["categories"].items()
            if key not in _TOTAL_ROWS and change["points"]
        ),
        key=lambda change: -abs(change["points"]),
    )
    lines.append("\n== LARGEST CATEGORY MOVES, BIGGEST FIRST ==")
    lines += [
        f"{change['label']}: {_direction(change['points'])}" for change in moves[:5]
    ] or ["None: every category is unchanged at two decimals"]
    lines.append("\n== NAMED HOLDERS THAT CHANGED ==")
    lines += [
        _holder_change_line(change)
        for change in changes["holders"][:_MAX_HOLDER_MOVES]
    ] or ["None"]
    return "\n".join(lines)
