"""Read a Business Responsibility and Sustainability Report (BRSR) XBRL file."""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ElementTree
from datetime import date

# Years before the reported one that a filing may also contain.
CURRENT, PREVIOUS, TWO_YEARS_AGO = "current", "previous", "two_years_ago"
_YEARS = (CURRENT, PREVIOUS, TWO_YEARS_AGO)

# Filings for 2021-22 and 2022-23 use these names for what is now called otherwise.
_OLD_NAMES = {
    "NumberOfCompliantsFiledDuringTheYear": "NumberOfComplaintsFiledDuringTheYear",
    "NumberOfCompliantsPendingResolutionAtTheEndOfYear":
        "NumberOfComplaintsPendingResolutionAtTheEndOfYear",
    "NumberOfComplaintsPendingFomStakeHolderGroupResolutionAtTheEndOfYear":
        "NumberOfComplaintsPendingFromStakeHolderGroupResolutionAtTheEndOfYear",
    "TotalEnergyConsumption": "TotalEnergyConsumedFromRenewableAndNonRenewableSources",
    "WhetherTheCompanyHasUndertakenReasonableAssuranceOfTheBRSRCore":
        "WhetherTheCompanyHasUndertakenAssessmentOrAssuranceOfTheBRSRCore",
    "NameOfTheCompanyOrLLPOrFirmOfAssuranceProvider":
        "NameOfTheCompanyOrLLPOrFirmOfAssessmentOrAssuranceProvider",
    "CompliantsAxis": "ComplaintsAxis",
    "WorkingConditionsCompliants": "WorkingConditionsComplaints",
    "HealthSafetyCompliants": "HealthSafetyComplaints",
}
# About a third of the facts only say which other facts were assured.
_ASSURANCE_FLAG = re.compile(
    r"IsAssuredByAssurer|AssuranceSubType|TypeOfAssuranceFor|RemarksForAssurance"
    r"|^AssurerHasAssured"
)


class BRSRXMLError(ValueError):
    pass


def _local(name: str) -> str:
    return name.rsplit("}", 1)[-1].rsplit(":", 1)[-1]


def _clean(text: str) -> str:
    """Plain text of a value; explanatory blocks contain escaped HTML."""
    if "<" in text or "&" in text:
        text = html.unescape(re.sub(r"<[^>]{0,2000}>", " ", html.unescape(text)))
    return re.sub(r"\s+", " ", text).strip()


def _year_of(end: date, year_end: date) -> str | None:
    index = round((year_end - end).days / 365.25)
    return _YEARS[index] if 0 <= index < len(_YEARS) else None


def _read_context(element: ElementTree.Element) -> tuple[dict[str, str], date | None]:
    members: dict[str, str] = {}
    end = None
    for child in element.iter():
        tag = _local(child.tag)
        if tag in ("explicitMember", "typedMember"):
            value = "".join(child.itertext()).strip()
            axis = _local(child.attrib.get("dimension", ""))
            member = re.sub(r"Member$", "", _local(value))
            members[_OLD_NAMES.get(axis, axis)] = _OLD_NAMES.get(member, member)
        elif tag in ("endDate", "instant"):
            try:
                end = date.fromisoformat((child.text or "").strip()[:10])
            except ValueError:
                pass
    return members, end


def parse_brsr_xml(content: bytes) -> dict:
    """Return the reported values, without the per-question assurance flags.

    values: {name: {"unit": unit, "current": text, "previous": text}}
    tables: {"AxisA+AxisB": [{"members": {axis: member}, "year": year,
                              "values": {name: text}}]}
    Values stay text: the filing mixes numbers, yes/no answers and notes.
    """
    if content[:200].lstrip().lower().startswith((b"<!doctype html", b"<html")):
        raise BRSRXMLError("NSE returned a web page; the XML file does not exist there")
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError as exc:
        raise BRSRXMLError(f"Invalid XML: {exc}") from exc

    contexts: dict[str, tuple[dict[str, str], date | None]] = {}
    facts: list[tuple[str, str, str | None, str]] = []
    for element in root.iter():
        name = _local(element.tag)
        if name == "context":
            contexts[element.attrib.get("id", "")] = _read_context(element)
        elif "contextRef" in element.attrib and not _ASSURANCE_FLAG.search(name):
            text = _clean(element.text or "")
            if text:
                facts.append((
                    _OLD_NAMES.get(name, name),
                    element.attrib["contextRef"],
                    element.attrib.get("unitRef"),
                    text,
                ))

    ends = [text for name, _, _, text in facts if name == "DateOfEndOfFinancialYear"]
    try:
        year_end = date.fromisoformat(ends[0][:10])
    except (IndexError, ValueError) as exc:
        raise BRSRXMLError("The XML has no readable financial-year end") from exc

    values: dict[str, dict[str, str | None]] = {}
    rows: dict[tuple, dict] = {}
    for name, context_id, unit, text in facts:
        members, end = contexts.get(context_id, ({}, None))
        year = _year_of(end, year_end) if end else None
        if year is None:
            continue
        if not members:
            values.setdefault(name, {"unit": unit})[year] = text
            continue
        key = (tuple(sorted(members.items())), year)
        row = rows.setdefault(key, {"members": members, "year": year, "values": {}})
        row["values"][name] = text

    tables: dict[str, list[dict]] = {}
    for row in rows.values():
        tables.setdefault("+".join(sorted(row["members"])), []).append(row)
    return {
        "company": values.get("NameOfTheCompany", {}).get(CURRENT),
        "year_end": year_end.isoformat(),
        "values": values,
        "tables": tables,
    }


class BRSRReport:
    """Look up values in the result of parse_brsr_xml."""

    def __init__(self, parsed: dict) -> None:
        self.values = parsed["values"]
        self.tables = parsed["tables"]

    def text(self, name: str, year: str = CURRENT) -> str | None:
        return self.values.get(name, {}).get(year)

    def number(self, name: str, year: str = CURRENT) -> float | None:
        return to_number(self.text(name, year))

    def unit(self, name: str) -> str | None:
        return self.values.get(name, {}).get("unit")

    def rows(self, *axes: str, year: str = CURRENT) -> list[dict]:
        """The rows of one table for one year, in the order of the filing."""
        return [
            row
            for row in self.tables.get("+".join(sorted(axes)), [])
            if row["year"] == year
        ]

    def cell(self, name: str, members: dict[str, str], year: str = CURRENT) -> str | None:
        for row in self.rows(*members, year=year):
            if row["members"] == members:
                return row["values"].get(name)
        return None


def to_number(text: str | None) -> float | None:
    try:
        return float(str(text).replace(",", ""))
    except ValueError:
        return None
