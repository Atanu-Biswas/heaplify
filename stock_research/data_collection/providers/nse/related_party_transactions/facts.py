"""Write the related-party transactions of one half-year as text for the LLM.

A filing has up to about 2,000 transactions. All selecting, adding up and comparing
happens here, so the LLM only copies numbers.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import date

from ..business_responsibility_and_sustainability.facts import (
    format_rupees,
    format_share,
)
from ..shareholding_pattern.facts import format_count

SUBSIDIARIES = "own subsidiaries"
ASSOCIATES = "associates and joint ventures"
GROUP = "promoters, holding company and their other companies"
PEOPLE = "directors, key managers, their relatives and their companies"
FUNDS = "employee benefit funds"
OTHERS = "other related parties"
# Tested in this order: "KMP of fellow subsidiary" is a person, "subsidiary of the
# promoter" is a group company and not an own subsidiary.
_RELATIONSHIPS = (
    (FUNDS, r"benefit plan|provident|gratuity|superannuation|welfare|employee.? (?:fund|trust)|trust"),
    (PEOPLE, r"\bkmp|key manag|director|relative|close member|personnel"),
    (GROUP, r"promoter|holding compan|parent|fellow|common control|venturer|invest(?:or|ing)"),
    (ASSOCIATES, r"associate|joint|\bjv"),
    (SUBSIDIARIES, r"subsidiar"),
)
_TRADE_TYPES = (
    "Sale of goods or services", "Purchase of goods or services",
    "Sale of fixed assets", "Purchase of fixed assets",
    "Interest received", "Interest paid", "Dividend received", "Dividend paid",
    "Remuneration",
)
_OTHER_TYPE = "Any other transaction"
# Companies also enter loans and guarantees under "Any other transaction".
_LENDING = re.compile(r"\bloans?\b|inter-? ?corporate deposit|\bicds?\b|\badvances?\b", re.I)
_GUARANTEE = re.compile(r"guarantee|letters? of comfort|commitment", re.I)
_LENDING_TYPES = ("Loan", "Inter-corporate deposit", "Advance")

_MAX_PARTIES = 8
_MAX_PER_GROUP = 5
_MAX_OTHER = 6
# Below this the filer almost certainly did not enter rupees.
_MIN_PLAUSIBLE_TOTAL = 100_000
# A deal with promoters or directors of at least Rs. 1 crore must be in the summary.
_MATERIAL = 10_000_000
# An "other" transaction or change of a balance of this share of revenue must be in it too.
_LARGE_SHARE = 0.03


def relationship_group(text: str | None) -> str:
    # "Related party of subsidiary" is not itself a subsidiary.
    text = re.sub(r"related part(?:y|ies) of (?:the )?subsidiar\w*", "", text or "", flags=re.I)
    for group, pattern in _RELATIONSHIPS:
        if re.search(pattern, text, re.IGNORECASE):
            return group
    return OTHERS


def normalize_name(name: str | None) -> str:
    """Company names are written differently within one filing ("&" and "and", "Ltd")."""
    text = (name or "").casefold().replace("&", " and ")
    words = re.findall(r"\w+", text)
    return " ".join(
        {"ltd": "limited", "pvt": "private"}.get(word, word)
        for word in words if word != "the"
    )


def _party(name: str) -> str:
    """Readable name, without "(formerly ...)" notes and text in capitals."""
    name = re.sub(r"\(\s*(?:formerly|w\.?\s?e\.?\s?f|earlier)[^)]*\)", "", name, flags=re.I)
    name = re.sub(r"\s+", " ", name).strip()
    return name.title() if name.isupper() and len(name) > 12 else name


# The word that says which way a transaction went, from the entity's point of view.
_DIRECTIONS = (
    ("sale of", "to"), ("purchase of", "from"), ("interest received", "from"),
    ("interest paid", "to"), ("dividend received", "from"), ("dividend paid", "to"),
    ("investment", "in"), ("donation", "to"), ("remuneration", "to"),
)


def _describe(what: str, name: str) -> str:
    """For example "Sale of goods or services to X", so the direction is never in doubt."""
    for start, word in _DIRECTIONS:
        if what.casefold() == start or what.casefold() in {
            f"{start} goods or services", f"{start} fixed assets",
        }:
            return f"{what} {word} {name}"
    return f"{what}, with {name}"


def own_transactions(parsed: dict, csv_company: str = "") -> list[dict]:
    """Transactions of the listed company itself, without those of its subsidiaries."""
    rows = parsed["transactions"]
    names = Counter(normalize_name(row.get("entity")) for row in rows)
    for name in (parsed["company"], csv_company):
        if names.get(normalize_name(name)):
            own = normalize_name(name)
            break
    else:
        own = names.most_common(1)[0][0] if names else ""
    return [row for row in rows if normalize_name(row.get("entity")) == own]


def _amount(row: dict, field: str = "amount") -> float:
    return row.get(field) or 0.0


def _total(rows: list[dict], field: str = "amount") -> float:
    return sum(_amount(row, field) for row in rows)


def _without_repeats(rows: list[dict]) -> list[dict]:
    """Drop a balance that is repeated on several rows of one party and type."""
    seen, kept = set(), []
    for row in rows:
        closing, opening = _amount(row, "closing"), _amount(row, "opening")
        key = (normalize_name(row["counterparty"]), row.get("type"),
               (row.get("detail") or "").casefold(), opening, closing)
        if closing and key in seen:
            continue
        seen.add(key)
        kept.append(row)
    return kept


def _is_lending(row: dict) -> bool:
    if row.get("type") in _LENDING_TYPES:
        return True
    detail = row.get("detail") or ""
    return row.get("type") == _OTHER_TYPE and bool(_LENDING.search(detail)) and not (
        _is_guarantee(row) or re.search(r"investments?|plans?\b", detail, re.IGNORECASE)
    )


def _is_guarantee(row: dict) -> bool:
    return row.get("type") == _OTHER_TYPE and bool(_GUARANTEE.search(row.get("detail") or ""))


def _change(current: float, previous: float) -> str:
    if round(current) == round(previous):
        return "unchanged"
    direction = "increased" if current > previous else "decreased"
    # A percentage of a tiny or negative base says nothing.
    if previous <= 0 or current > previous * 10:
        return direction
    return f"{direction} by {abs(current - previous) / previous * 100:.2f}%"


def _interest(text: str | None) -> str | None:
    """Rates are filed both as 0.09 and as 9."""
    try:
        rate = float(text or "")
    except ValueError:
        return None
    return f"{rate * 100 if 0 < rate < 1 else rate:.2f}% interest"


def revenue_name(parsed: dict) -> str:
    names = {item["name"] for item in parsed["revenue"] if item["amount"]}
    return "Income" if names == {"Income"} else "RevenueFromOperations"


def half_year_revenue(parsed: dict, quarter_end: date, previous_quarter: dict | None) -> float | None:
    """Revenue of the six months; a year-end filing only has the quarter and the year.

    Banks file no revenue, only a total income.
    """
    name = revenue_name(parsed)

    def of(filing: dict, low: int, high: int, end: date | None) -> float | None:
        for item in filing["revenue"]:
            if item["name"] != name:
                continue
            start, stop = date.fromisoformat(item["start"]), date.fromisoformat(item["end"])
            if low <= (stop - start).days <= high and (end is None or stop == end):
                return item["amount"]
        return None

    direct = of(parsed, 175, 190, quarter_end)
    if direct is not None:
        return direct
    last = of(parsed, 85, 95, quarter_end)
    first = of(previous_quarter, 85, 95, None) if previous_quarter else None
    return last + first if last is not None and first is not None else None


class _Facts:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.warnings: list[str] = []
        self.must_mention: list[dict] = []
        self.parties: list[str] = []

    def section(self, title: str, lines: list[str | None]) -> None:
        kept = [line for line in lines if line]
        if kept:
            self.lines += ["", f"{title}:", *(f"- {line}" for line in kept)]

    def require(self, topic: str, *any_of: str) -> None:
        self.must_mention.append({"topic": topic, "any_of": list(any_of)})

    def party(self, row: dict) -> str:
        name = _party(row["counterparty"])
        self.parties.append(name)
        return name


def _grouped(rows: list[dict]) -> list[dict]:
    """Add up the rows of the same party and type, largest amount first."""
    groups: dict[tuple, dict] = {}
    for row in rows:
        what = row.get("detail") if row.get("type") == _OTHER_TYPE else row.get("type")
        key = (normalize_name(row["counterparty"]), (what or "other").casefold())
        group = groups.setdefault(key, {**row, "what": what or "other", "amount": 0.0})
        group["amount"] += _amount(row)
    return sorted(groups.values(), key=lambda row: -abs(row["amount"]))


def build_facts(
    parsed: dict,
    csv_company: str,
    quarter_end: date,
    revenue: float | None,
    year_ago: dict | None,
) -> tuple[str, list[str], list[dict], list[str]]:
    """Return the facts text, data warnings, points not to leave out, and party names."""
    facts = _Facts()
    own = own_transactions(parsed, csv_company)
    before = own_transactions(year_ago, csv_company) if year_ago else None

    if 0 < max((abs(_amount(row)) for row in own), default=0) < _MIN_PLAUSIBLE_TOTAL:
        facts.warnings.append(
            "All amounts are very small; the company may not have entered them in rupees"
        )

    base = "total income" if revenue_name(parsed) == "Income" else "revenue"
    facts.section("FILING", [
        f"Company: {csv_company or parsed['company']}",
        f"Period: the six months ended {quarter_end.isoformat()}",
        f"Number of transactions listed: {format_count(len(parsed['transactions']))}, "
        + ("all by the company itself" if len(own) == len(parsed["transactions"]) else
           f"of which {format_count(len(own))} by the company itself and the rest by its "
           "subsidiaries"),
        f"Company's own {base} in these six months: {format_rupees(revenue)}"
        if revenue else "NOT AVAILABLE: the company's revenue in these six months",
        f"Related-party policy last updated: {parsed['policy_updated']}"
        if parsed["policy_updated"] else None,
        None if before is not None else
        "NOT AVAILABLE: comparison with the same six months of the previous year",
    ])

    # --- income and expense totals ------------------------------------------------
    def total_line(kind: str) -> str | None:
        now = _total([row for row in own if row.get("type") == kind])
        old = (
            _total([row for row in before if row.get("type") == kind])
            if before is not None else None
        )
        if not now and not old:
            return None
        label = "Remuneration paid" if kind == "Remuneration" else kind
        line = f"{label}: {format_rupees(now)}"
        if revenue and now and kind in _TRADE_TYPES[:2]:
            line += f", equal to {format_share(now / revenue)} of the company's {base}"
        if old is not None:
            line += f" (previous year: {format_rupees(old)}; {_change(now, old)})"
        if now and kind in _TRADE_TYPES[:2]:
            facts.require(
                f"{kind.lower()} with related parties ({format_rupees(now)})",
                format_rupees(now),
            )
        return line

    facts.section(
        "TOTALS WITH ALL RELATED PARTIES, BY KIND (the company itself)",
        [total_line(kind) for kind in _TRADE_TYPES],
    )

    # --- who the counterparties are -----------------------------------------------
    trade = [row for row in own if row.get("type") in _TRADE_TYPES[:4]]
    whole = sum(abs(_amount(row)) for row in trade)
    by_group: Counter = Counter()
    for row in trade:
        by_group[relationship_group(row.get("relationship"))] += abs(_amount(row))
    facts.section(
        "BUYING AND SELLING OF GOODS, SERVICES AND ASSETS, BY RELATIONSHIP",
        [
            f"Buying and selling together, with {group}: {format_rupees(value)}, or "
            f"{format_share(value / whole)} of all buying and selling with related parties"
            for group, value in by_group.most_common() if value
        ] if len(by_group) > 1 and whole > 0.1 * sum(abs(_amount(row)) for row in own) else [],
    )

    business = [
        row for row in own
        if row.get("type") in _TRADE_TYPES[:4]
        or (row.get("type") == _OTHER_TYPE and not _is_lending(row) and not _is_guarantee(row))
    ]
    previous_amounts = {
        (normalize_name(row["counterparty"]), row["what"].casefold()): row["amount"]
        for row in _grouped(before or [])
    }

    def deal(row: dict, relationship: bool = True) -> str:
        line = f"{_describe(row['what'], facts.party(row))}: {format_rupees(row['amount'])}"
        if before is not None:
            old = previous_amounts.get(
                (normalize_name(row["counterparty"]), row["what"].casefold())
            )
            line += (
                f" (previous year: {format_rupees(old)}; {_change(row['amount'], old)})"
                if old else " (none listed in the previous year)"
            )
        if relationship and row.get("relationship"):
            line += f"; relationship: {row['relationship'][:90]}"
        return line

    largest = [row for row in _grouped(business) if row["amount"]]
    facts.section("LARGEST DEALS OF THE COMPANY", [deal(row) for row in largest[:_MAX_PARTIES]])
    if largest:
        facts.require(
            "the largest deal, "
            f"{_describe(largest[0]['what'], _party(largest[0]['counterparty']))} "
            f"({format_rupees(largest[0]['amount'])})",
            format_rupees(largest[0]["amount"]),
        )
    shown = {id(row) for row in largest[:_MAX_PARTIES]}
    for group, title in (
        (GROUP, "LARGEST OTHER DEALS WITH PROMOTERS, HOLDING COMPANY AND THEIR COMPANIES"),
        (PEOPLE, "DEALS WITH DIRECTORS, KEY MANAGERS, RELATIVES AND THEIR COMPANIES "
                 "(without pay)"),
    ):
        of_group = [
            row for row in largest
            if relationship_group(row.get("relationship")) == group
        ]
        facts.section(
            title,
            [deal(row) for row in [r for r in of_group if id(r) not in shown][:_MAX_PER_GROUP]],
        )
        for row in of_group[:2]:
            if abs(row["amount"]) >= _MATERIAL:
                facts.require(
                    f"{_describe(row['what'], _party(row['counterparty']))} "
                    f"({format_rupees(row['amount'])})",
                    format_rupees(row["amount"]),
                )

    # --- money lent, invested and guaranteed --------------------------------------
    def balances(rows: list[dict]) -> str:
        return (
            f"{format_rupees(_total(rows, 'closing'))} at the end of the six months, "
            f"{format_rupees(_total(rows, 'opening'))} at the start"
        )

    lending = _without_repeats([row for row in own if _is_lending(row)])
    lending = [row for row in lending if _amount(row) or _amount(row, "closing")
               or _amount(row, "opening")]
    lines: list[str | None] = []
    if lending:
        if closing := _total(lending, "closing"):
            lines.append(f"Outstanding loans, deposits and advances: {balances(lending)}")
            facts.require(
                f"the outstanding loans, deposits and advances ({format_rupees(closing)})",
                format_rupees(closing),
            )
        ranked = sorted(
            lending, key=lambda row: (-abs(_amount(row, "closing")), -abs(_amount(row)))
        )
        for row in ranked[:_MAX_PER_GROUP]:
            terms = [
                _interest(row.get("interest_rate")), row.get("security"),
                f"tenure {row['tenure'][:60]}" if row.get("tenure") else None,
                f"purpose: {row['purpose'][:80]}" if row.get("purpose") else None,
            ]
            what = row["detail"] if row["type"] == _OTHER_TYPE else row["type"]
            # The terms are filled in only for funds that were given.
            if row.get("funds_nature") and _amount(row, "closing") >= 0:
                what += " (given)"
            lines.append(
                f"{_describe(what, facts.party(row))}: {format_rupees(_amount(row))} in the period, "
                f"{format_rupees(_amount(row, 'closing'))} outstanding; "
                + "; ".join(filter(None, [
                    f"relationship: {(row.get('relationship') or 'not given')[:90]}", *terms,
                ]))
            )
    facts.section(
        "LOANS, DEPOSITS AND ADVANCES (a minus or a repeated entry can be a repayment; the "
        "filing does not always say who lent)", lines,
    )

    investments = _without_repeats([row for row in own if row.get("type") == "Investment"])
    if _total(investments) or _total(investments, "closing"):
        top = sorted(investments, key=lambda row: -abs(_amount(row, "closing")))
        top = [row for row in top if _amount(row, "closing")]
        new = sorted(investments, key=lambda row: -abs(_amount(row)))
        facts.section("INVESTMENTS IN RELATED PARTIES", [
            f"Invested in the period, net of sales: {format_rupees(_total(investments))}",
            f"Balances listed: {balances(investments)}",
            *(f"Balance of the investment in {facts.party(row)}: {format_rupees(_amount(row, 'closing'))} "
              f"(at the start: {format_rupees(_amount(row, 'opening'))})" for row in top[:3]),
            *(f"Invested in the period in {facts.party(row)}: {format_rupees(_amount(row))}"
              for row in new[:3] if _amount(row)),
        ])

    guarantees = _without_repeats([row for row in own if _is_guarantee(row)])
    if _total(guarantees) or _total(guarantees, "closing"):
        kinds: dict[str, list[dict]] = {}
        for row in guarantees:
            kinds.setdefault(row["detail"][:90], []).append(row)
        top = sorted(guarantees, key=lambda row: -abs(_amount(row, "closing")))
        facts.section("GUARANTEES, LETTERS OF COMFORT AND COMMITMENTS", [
            # Given and taken ones are not added up: they are opposite risks.
            *(f"{detail}, total: {balances(rows)}" for detail, rows in kinds.items()
              if _total(rows, "closing") or _total(rows, "opening")),
            *(f"{_describe(row['detail'][:60], facts.party(row))}: "
              f"{format_rupees(_amount(row, 'closing'))} at the end"
              for row in top[:3] if _amount(row, "closing")),
        ])
        facts.require("the guarantees or commitments", "guarantee", "comfort", "commitment")

    # --- everything filed as "Any other transaction" ------------------------------
    other: dict[str, list[dict]] = {}
    for row in own:
        if row.get("type") == _OTHER_TYPE and not _is_lending(row) and not _is_guarantee(row):
            other.setdefault((row.get("detail") or "not described").casefold(), []).append(row)
    flows = sorted(other.values(), key=lambda rows: -abs(_total(rows)))
    stocks = sorted(other.values(), key=lambda rows: -abs(_total(rows, "closing")))
    other_before: Counter = Counter()
    for row in before or []:
        if row.get("type") == _OTHER_TYPE:
            other_before[(row.get("detail") or "not described").casefold()] += _amount(row)

    def other_line(rows: list[dict]) -> str:
        detail, now = rows[0].get("detail") or "Not described", _total(rows)
        line = f"{detail[:90]}, total in the period: {format_rupees(now)}"
        if old := other_before.get(detail.casefold()):
            line += f" (previous year: {format_rupees(old)}; {_change(now, old)})"
        return line

    facts.section("OTHER KINDS OF TRANSACTIONS, WITH ALL PARTIES", [
        *(other_line(rows) for rows in flows[:_MAX_OTHER] if _total(rows)),
        *(f"{(rows[0].get('detail') or 'Not described')[:90]}, balance: {balances(rows)}"
          for rows in stocks[:4] if _total(rows, "closing")),
    ])

    # Large against the company's size: easily missed, as the filing calls them "other".
    for rows in flows[:_MAX_OTHER] if revenue else []:
        if abs(_total(rows)) >= _LARGE_SHARE * revenue:
            facts.require(
                f"{(rows[0].get('detail') or 'other transactions')[:90]} "
                f"({format_rupees(_total(rows))})",
                format_rupees(_total(rows)),
            )
    for rows in stocks[:4] if revenue else []:
        closing, opening = _total(rows, "closing"), _total(rows, "opening")
        if opening and abs(closing - opening) >= _LARGE_SHARE * revenue:
            facts.require(
                f"the change of the balance of {(rows[0].get('detail') or 'other items')[:90]} "
                f"from {format_rupees(opening)} to {format_rupees(closing)}",
                format_rupees(closing),
            )

    pay = [row for row in _grouped([r for r in own if r.get("type") == "Remuneration"])
           if row["amount"]]
    facts.section("LARGEST PAY TO DIRECTORS AND KEY MANAGERS", [
        f"{facts.party(row)}: {format_rupees(row['amount'])}" for row in pay[:3]
    ])

    # --- approvals ----------------------------------------------------------------
    moved = [row for row in parsed["transactions"] if _amount(row)]
    above = [row for row in moved if 0 < _amount(row, "approved") < _amount(row)]
    without = [row for row in moved if not _amount(row, "approved")]
    lines = []
    for row in sorted(above, key=lambda row: -_amount(row))[:_MAX_PER_GROUP]:
        name = facts.party(row)
        lines.append(
            f"ABOVE THE APPROVED AMOUNT, {_describe(row.get('type') or 'Deal', name)} by "
            f"{_party(row.get('entity') or 'an unnamed company')}: {format_rupees(_amount(row))} against "
            f"{format_rupees(_amount(row, 'approved'))} approved"
            + (" (so far apart that the filing may contain a typing mistake)"
               if _amount(row) >= 5 * _amount(row, "approved") else "")
        )
        facts.require(
            f"the deal with {name} by {_party(row.get('entity') or 'an unnamed company')}: "
            f"{format_rupees(_amount(row))}, above its approved "
            f"{format_rupees(_amount(row, 'approved'))}",
            format_rupees(_amount(row, "approved")),
        )
    if moved:
        if above:
            lines.append(f"Number of deals above their approved amount: {len(above)}")
        else:
            lines.append("Deals above the amount approved by the audit committee: none found")
        lines.append(
            f"Deals with no approved amount filed: {format_count(len(without))} of "
            f"{format_count(len(moved))} (approval is not needed for some deals "
            "inside a group, so this alone is not a breach)"
        )
    by_shareholders = [row for row in moved if re.search(
        r"shareholders?\b.*\bapproved", row.get("approval_remark") or "", re.IGNORECASE
    )]
    if by_shareholders:
        lines.append(
            f"Deals whose limit was also approved by shareholders: {len(by_shareholders)}"
        )
    facts.section("APPROVAL BY THE AUDIT COMMITTEE (company and subsidiaries)", lines)

    # --- subsidiaries dealing outside the group -------------------------------------
    inside = {normalize_name(row.get("entity")) for row in parsed["transactions"]}
    own_ids = {id(row) for row in own}
    outside = [
        row for row in parsed["transactions"]
        if id(row) not in own_ids and normalize_name(row["counterparty"]) not in inside
        and row.get("type") in _TRADE_TYPES[:4] + _LENDING_TYPES + ("Investment",)
    ]
    by_entity: dict[str, list[dict]] = {}
    for row in outside:
        by_entity.setdefault(normalize_name(row.get("entity")), []).append(row)
    deals = sorted(
        (deal_ for rows in by_entity.values() for deal_ in _grouped(rows)),
        key=lambda row: -abs(row["amount"]),
    )
    facts.section(
        "LARGEST DEALS OF SUBSIDIARIES WITH PARTIES THAT FILED NO DEALS OF THEIR OWN HERE",
        [
            f"{_describe(row['what'], facts.party(row))} by "
            f"{_party(row.get('entity') or 'a subsidiary')}: {format_rupees(row['amount'])}"
            for row in deals[:_MAX_PER_GROUP] if row["amount"]
        ],
    )
    return (
        "\n".join(facts.lines).strip(),
        facts.warnings,
        facts.must_mention,
        list(dict.fromkeys(facts.parties)),
    )
