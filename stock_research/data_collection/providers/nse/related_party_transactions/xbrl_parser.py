"""Read the related-party transactions from an NSE financial-results filing.

Every filing exists as XBRL XML and as a web page with the same data. The page is only
needed when the XML file is missing at NSE.
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ElementTree
from datetime import date

from ..business_responsibility_and_sustainability.xbrl_parser import to_number

_AXIS = "RelatedPartyTransactionAxis"
_FUNDS = "LoansOrInterCorporateDepositsOrAdvancesOrInvestments"
# The fields of one transaction that are kept, and what they are called here.
_TEXT_FIELDS = {
    "NameOfListedEntityOrSubsidiaryEnteringIntoTheTransaction": "entity",
    "NameOfCounterParty": "counterparty",
    "RelationshipOfTheCounterpartyWithTheListedEntityOrItsSubsidiary": "relationship",
    "TypeOfRelatedPartyTransaction": "type",
    "DetailsOfOtherRelatedPartyTransaction": "detail",
    "RemarksOnApprovalByAuditCommittee": "approval_remark",
    "RelatedPartyTransactionExplanatory": "note",
    # Filled only for funds the company or a subsidiary gave.
    f"NatureOfThe{_FUNDS}": "funds_nature",
    f"InterestRateOf{_FUNDS}": "interest_rate",
    f"TenureOf{_FUNDS}": "tenure",
    f"TypeOf{_FUNDS}SecuredOrUnsecured": "security",
    "PurposeForWhichTheFundsWillBeUtilisedByTheUltimateRecipientOfFundsForEndusage":
        "purpose",
}
_AMOUNT_FIELDS = {
    "ValueOfTheRelatedPartyTransactionAsApprovedByTheAuditCommittee": "approved",
    "AmountOfRelatedPartyTransactionDuringTheReportingPeriod": "amount",
}
_ENTERED = "WhetherTheCompanyHasEnteredIntoAnyRelatedPartyTransactionDuringThePeriod"
_BALANCE = "AmountOfRelatedPartyTransaction"


class RelatedPartyFileError(ValueError):
    pass


def _local(name: str) -> str:
    return name.rsplit("}", 1)[-1].rsplit(":", 1)[-1]


def _as_date(text: str | None) -> date | None:
    try:
        return date.fromisoformat((text or "").strip()[:10])
    except ValueError:
        return None


def parse_related_party_xml(content: bytes) -> dict:
    """Return the transactions of one filing; the list is empty if it has none.

    Amounts are in rupees. NSE labels them with the last quarter, but they cover the
    half-year: two filings add up to the yearly figures in the annual report, and the
    opening balance is the closing balance of the filing six months earlier.
    """
    if content[:200].lstrip().lower().startswith((b"<!doctype html", b"<html")):
        raise RelatedPartyFileError("NSE returned a web page; the XML file does not exist there")
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError as exc:
        raise RelatedPartyFileError(f"Invalid XML: {exc}") from exc

    # id: (member of the transaction axis or None, has any dimension, start, end)
    contexts: dict[str, tuple[str | None, bool, date | None, date | None]] = {}
    for context in root.iter():
        if _local(context.tag) != "context":
            continue
        member, has_dimension, start, end = None, False, None, None
        for child in context.iter():
            tag = _local(child.tag)
            if tag in ("explicitMember", "typedMember"):
                has_dimension = True
                if _local(child.attrib.get("dimension", "")) == _AXIS:
                    member = "".join(child.itertext()).strip()
            elif tag == "startDate":
                start = _as_date(child.text)
            elif tag in ("endDate", "instant"):
                end = _as_date(child.text)
        contexts[context.attrib.get("id", "")] = (member, has_dimension, start, end)

    transactions: dict[str, dict] = {}
    balances: dict[str, list[tuple[date, float]]] = {}
    general: dict[str, str] = {}
    revenue: list[dict] = []
    for fact in root.iter():
        if "contextRef" not in fact.attrib:
            continue
        name = _local(fact.tag)
        text = re.sub(r"\s+", " ", fact.text or "").strip()
        member, has_dimension, start, end = contexts.get(
            fact.attrib["contextRef"], (None, False, None, None)
        )
        if not text:
            continue
        if member is None:
            if has_dimension:
                continue
            if name in ("RevenueFromOperations", "Income") and start and end:
                revenue.append({
                    "name": name, "start": start.isoformat(), "end": end.isoformat(),
                    "amount": to_number(text),
                })
            elif name in (
                "NameOfTheCompany", "NameOfBank", _ENTERED,
                "LatestDateOnWhichRelatedPartyTransactionsPolicyIsUpdated",
            ):
                general.setdefault(name, text)
            continue
        row = transactions.setdefault(member, {})
        if name in _TEXT_FIELDS:
            row[_TEXT_FIELDS[name]] = text
        elif name in _AMOUNT_FIELDS:
            row[_AMOUNT_FIELDS[name]] = to_number(text)
        elif name == _BALANCE and end and (value := to_number(text)) is not None:
            balances.setdefault(member, []).append((end, value))

    for member, values in balances.items():
        values.sort()
        transactions[member]["closing"] = values[-1][1]
        if len(values) > 1:
            transactions[member]["opening"] = values[0][1]
    rows = [row for row in transactions.values() if row.get("counterparty")]
    return {
        # Present only in the filings that contain the related-party section.
        "entered_into_transactions": general.get(_ENTERED),
        "company": general.get("NameOfTheCompany") or general.get("NameOfBank"),
        "policy_updated": general.get(
            "LatestDateOnWhichRelatedPartyTransactionsPolicyIsUpdated"
        ),
        "revenue": revenue,
        "transactions": rows,
    }


# Cells of one transaction in the table of the web page.
_PAGE_COLUMNS = {
    1: "entity", 3: "counterparty", 5: "relationship", 6: "type", 7: "detail",
    8: "approved", 9: "approval_remark", 12: "amount", 13: "opening", 14: "closing",
    19: "funds_nature", 20: "interest_rate", 21: "tenure", 22: "security", 23: "purpose",
}
_PAGE_COLUMN_COUNT = 25
_PAGE_AMOUNTS = ("approved", "amount", "opening", "closing")
_PAGE_UNITS = {"lakhs": 100_000, "crores": 10_000_000, "millions": 1_000_000,
               "thousands": 1_000, "rupees": 1, "rs": 1}
_PAGE_TITLE = "Format for Disclosure of Related Party Transactions"


def _page_rows(text: str) -> list[list[str]]:
    rows = []
    for row in re.findall(r"<tr.*?</tr>", re.sub(r"<!--.*?-->", "", text, flags=re.S), re.S):
        cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)
        rows.append([
            re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", cell))).strip()
            for cell in cells
        ])
    return rows


def _page_number(text: str, scale: int) -> float | None:
    """Amounts look like "1,82,600.00"; a negative one is in brackets."""
    value = to_number(text.strip("() ").replace(",", ""))
    if value is None:
        return None
    return round(-value * scale if text.startswith("(") else value * scale, 2)


def parse_related_party_page(content: bytes) -> dict:
    """Read the same data as parse_related_party_xml() from the web page of a filing."""
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        text = content.decode("cp1252", errors="replace")
    if "Date of end of reporting period" not in text:
        raise RelatedPartyFileError("This is not the web page of a financial-results filing")
    results, _, section = text.partition(_PAGE_TITLE)

    def unit(part: str) -> int:
        units = re.findall(r"Amount in \((?:Rs\.? ?)?(\w+)", part, re.IGNORECASE)
        # The heading of a table stands before its title.
        if not units or units[-1].casefold() not in _PAGE_UNITS:
            raise RelatedPartyFileError("The page does not state the unit of its amounts")
        return _PAGE_UNITS[units[-1].casefold()]

    general: dict[str, str] = {}
    revenue: list[dict] = []
    starts: list[str] = []
    ends: list[str] = []
    for cells in _page_rows(results):
        label = next((cell for cell in cells if len(cell) > 2), "")
        values = cells[cells.index(label) + 1:] if label else []
        if label.startswith("Whether the company has entered into any Related Party"):
            general["entered"] = "true" if "Yes" in values else "false"
        elif label == "Latest Date on which RPT policy is updated" and values:
            general["policy"] = "-".join(reversed(values[0].split("-")))
        elif label == "Date of start of reporting period":
            starts = values
        elif label == "Date of end of reporting period":
            ends = values
        elif label in ("Revenue from operations", "Total income") and any(values):
            for start, end, value in zip(starts, ends, values):
                first, last = (
                    _as_date("-".join(reversed(day.split("-")))) for day in (start, end)
                )
                if first and last:
                    revenue.append({
                        "name": "Income" if label == "Total income" else "RevenueFromOperations",
                        "start": first.isoformat(), "end": last.isoformat(),
                        "amount": _page_number(value, unit(results[:results.index(label)])),
                    })

    transactions = []
    if section:
        scale = unit(results)
        for cells in _page_rows(section):
            if not cells or not cells[0].isdigit():
                continue
            if len(cells) == _PAGE_COLUMN_COUNT - 2:
                # Older pages have no cells for an amount ratified later and its date.
                cells[10:10] = ["", ""]
            if len(cells) != _PAGE_COLUMN_COUNT:
                raise RelatedPartyFileError("The related-party table has unexpected columns")
            row = {
                field: cells[index] for index, field in _PAGE_COLUMNS.items() if cells[index]
            }
            for field in _PAGE_AMOUNTS:
                if field in row:
                    row[field] = _page_number(row[field], scale)
            # The page shows the rate of the XML multiplied by 100.
            if (rate := to_number(row.get("interest_rate", ""))) is not None:
                row["interest_rate"] = f"{rate / 100:g}"
            if row.get("counterparty"):
                transactions.append(row)
        if not transactions and general.get("entered") == "true":
            raise RelatedPartyFileError("The related-party table of the page could not be read")
    return {
        "entered_into_transactions": general.get("entered"),
        "company": None,
        "policy_updated": general.get("policy"),
        "revenue": revenue,
        "transactions": transactions,
    }
