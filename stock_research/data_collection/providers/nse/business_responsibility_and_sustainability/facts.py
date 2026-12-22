"""Write one BRSR as ready-to-quote text for the LLM.

All arithmetic, unit conversion and year-on-year comparison happens here, so the LLM
only copies numbers. A filing contains the previous year's figures too, so no second
filing is needed for the comparison.
"""

from __future__ import annotations

import re

from ..shareholding_pattern.facts import format_count
from .xbrl_parser import CURRENT, PREVIOUS, TWO_YEARS_AGO, BRSRReport, to_number

# NSE's "MtCO2e" means metric tonnes: Reliance files 36,350,070 of them, which as
# megatonnes would be many times the emissions of the whole world.
_UNITS = {
    "tCO2e": ("tonnes CO2e", 1),
    "MtCO2e": ("tonnes CO2e", 1),
    "Megajoule": ("GJ", 0.001),
    "Gigajoule": ("GJ", 1),
    "Terajoule": ("GJ", 1000),
    "Kiloliters": ("kilolitres", 1),
    "Tonne": ("tonnes", 1),
}
# Filings up to 2022-23 carry no unit for these figures.
_NO_UNIT = ("(unit not stated in the filing)", 1)
# Some companies file related-party amounts in crore or lakh instead of rupees.
_RUPEE_SCALES = (1, 100_000, 10_000_000)

# A yearly change this large is more often a new method or scope than real.
_LARGE_CHANGE = 100
# A share above this is not a fraction, as in "22.42" filed for 22.42%. Some real
# ratios are a little above 1, so those are shown as filed.
_MAX_FRACTION = 1.5
_MAX_MATERIAL_ISSUES = 20
_MAX_REQUIRED_CASES = 3
# No authority fines a listed company less than this; the filer used another unit.
_MIN_PLAUSIBLE_FINE = 1000
# Likewise for a median yearly pay: some filers enter it in lakh.
_MIN_PLAUSIBLE_PAY = 10_000
# "US$56 million": an amount this large in a legal note must reach the investor.
_LARGE_AMOUNT = re.compile(
    r"(?:US\$|USD|\$|Rs\.?|INR|₹|EUR|€|GBP|£)\s?([\d,.]*\d)\s*(?:million|billion|crore|mn|bn)\b",
    re.IGNORECASE,
)
_NOTE_LENGTH = 700

_NOTHING = re.compile(
    r"(?:n\.?\s*/?a\.?|nil|none|no|not applicable|[-–—.0\s]*)\W*", re.IGNORECASE
)

_STAKEHOLDERS = {
    "ComplaintReceivedFromCommunities": "communities",
    "ComplaintReceivedFromInvestors": "investors other than shareholders",
    "ComplaintReceivedFromShareholders": "shareholders",
    "ComplaintReceivedFromEmployeesAndWorkers": "employees and workers",
    "ComplaintReceivedFromCustomers": "customers",
    "ComplaintReceivedFromValueChainPartners": "value chain partners",
}
_EMPLOYEE_COMPLAINTS = {
    "WorkingConditionsComplaints": "working conditions",
    "HealthSafetyComplaints": "health and safety",
    "SexualHarassment": "sexual harassment",
    "DiscriminationAtWorkPlace": "discrimination",
    "ChildLabour": "child labour",
    "ForcedLabourOrInvoluntaryLabour": "forced labour",
    "Wages": "wages",
    "Otherhumanrightsrelatedissues": "other human rights issues",
}
_CONSUMER_COMPLAINTS = {
    "DataPrivacy": "data privacy",
    "Advertising": "advertising",
    "CyberSecurity": "cyber security",
    "DeliveryOfEssentialServices": "delivery of essential services",
    "RestrictiveTradePractices": "restrictive trade practices",
    "UnfairTradePractices": "unfair trade practices",
    "Other": "other matters",
}


# --- formatting -----------------------------------------------------------------


def format_quantity(value: float) -> str:
    """1884760.27 -> "18.85 lakh"; smaller values in full with Indian grouping."""
    if abs(value) >= 10_000_000:
        crore = value / 10_000_000
        whole, decimals = f"{crore:.2f}".split(".")
        return f"{format_count(int(whole))}.{decimals} crore"
    if abs(value) >= 100_000:
        return f"{value / 100_000:.2f} lakh"
    if float(value).is_integer():
        return format_count(int(value))
    whole, decimals = f"{value:.2f}".split(".")
    return f"{format_count(int(whole))}.{decimals}"


def format_rupees(value: float) -> str:
    return f"Rs. {format_quantity(value)}"


def format_share(fraction: float) -> str:
    return f"{fraction * 100:.2f}%"


def _count(value: float) -> str:
    if float(value).is_integer():
        return format_count(int(value))
    return f"{value:.3f}".rstrip("0").rstrip(".")


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0] + " ... [cut]"


def _meaningful(text: str | None) -> bool:
    return bool(text) and not _NOTHING.fullmatch(text)


def _informative(text: str | None) -> bool:
    """False for filler such as "Yes", or a short pointer to another document."""
    if not _meaningful(text) or len(text) < 15:
        return False
    return len(text) > 250 or not re.match(r"(please |kindly )?refer\b", text, re.IGNORECASE)


def _yes(text: str | None) -> bool | None:
    if text is None:
        return None
    word = text.strip().lower()
    if word.startswith(("yes", "true")):
        return True
    return False if word.startswith(("no", "false")) else None


def _change(current: float, previous: float, text: str, absolute: bool = False) -> str:
    """"; increased by 10.42%", or an empty text if nothing can be said."""
    if current == previous:
        return "; unchanged"
    direction = "increased" if current > previous else "decreased"
    if absolute:
        return f"; {direction} by {text}"
    if previous <= 0:
        return f"; {direction}, percentage not available"
    percent = abs(current - previous) / previous * 100
    note = (
        "; LARGE CHANGE, the method, scope or data may differ between the years"
        if percent > _LARGE_CHANGE
        else ""
    )
    size = "less than 0.01%" if percent < 0.005 else f"{percent:.2f}%"
    return f"; {direction} by {size}{note}"


def _pair(label: str, current: str, previous: str | None, change: str = "") -> str:
    if previous is None:
        return f"{label}: {current} (previous year not given)"
    return f"{label}: {current} (previous year: {previous}{change})"


class _Facts:
    def __init__(self, parsed: dict) -> None:
        self.report = BRSRReport(parsed)
        self.year_end = parsed["year_end"]
        self.company = parsed["company"]
        self.warnings: list[str] = []
        # {"topic": ..., "any_of": [texts]}: the summary must contain one of the texts.
        self.must_mention: list[dict] = []
        self.lines: list[str] = []

    # --- helpers: each returns None when the filing has no value -----------------

    def measure(self, label: str, name: str) -> str | None:
        """A physical quantity in its converted unit, with the yearly change."""
        current = self.report.number(name)
        if current is None:
            return None
        unit, factor = _UNITS.get(self.report.unit(name) or "", _NO_UNIT)
        return self._measured(
            label, current * factor, self._scaled(name, factor), unit
        )

    def _scaled(self, name: str, factor: float) -> float | None:
        previous = self.report.number(name, PREVIOUS)
        return None if previous is None else previous * factor

    @staticmethod
    def _measured(
        label: str, current: float, previous: float | None, unit: str
    ) -> str:
        if not current and not previous:
            return f"{label}: filed as zero"
        if previous is None:
            return _pair(label, f"{format_quantity(current)} {unit}", None)
        return _pair(
            label,
            f"{format_quantity(current)} {unit}",
            format_quantity(previous) + ("" if unit == _NO_UNIT[0] else f" {unit}"),
            _change(current, previous, ""),
        )

    def rupees(
        self, label: str, name: str, scales: dict[str, float | None] | None = None
    ) -> str | None:
        """An amount; scales gives the factor to rupees for each year."""
        current = self.report.number(name)
        previous = self.report.number(name, PREVIOUS)
        if scales is not None:
            now, before = scales[CURRENT], scales[PREVIOUS]
            current = None if current is None or now is None else current * now
            previous = None if previous is None or before is None else previous * before
        if current is None:
            return None
        if previous is None:
            return f"{label}: {format_rupees(current)}"
        return _pair(
            label, format_rupees(current), format_rupees(previous),
            _change(current, previous, ""),
        )

    def share(
        self, label: str, current: str | None, previous: str | None = None
    ) -> str | None:
        """A percentage filed as a fraction."""
        now, before = self._fraction(label, current), self._fraction(label, previous)
        if now is None:
            return None
        if now > 1:
            label += " (above 100% as filed, so it needs checking)"
        if before is None:
            return f"{label}: {format_share(now)}"
        points = round(round(now * 100, 2) - round(before * 100, 2), 2)
        return _pair(
            label, format_share(now), format_share(before),
            _change(points, 0, f"{abs(points):.2f} percentage points", absolute=True),
        )

    def _fraction(self, label: str, text: str | None) -> float | None:
        value = to_number(text)
        if value is not None and abs(value) > _MAX_FRACTION:
            self.warnings.append(
                f"{label}: {value:.4g} is not a valid fraction; left out"
            )
            return None
        return value

    def share_of(self, label: str, name: str) -> str | None:
        return self.share(
            label, self.report.text(name), self.report.text(name, PREVIOUS)
        )

    def count(self, label: str, current: str | None, previous: str | None) -> str | None:
        now, before = to_number(current), to_number(previous)
        if now is None:
            return None
        if before is None:
            return f"{label}: {_count(now)}"
        return _pair(
            label, _count(now), _count(before),
            _change(now, before, _count(round(abs(now - before), 2)), absolute=True),
        )

    def count_of(self, label: str, name: str) -> str | None:
        return self.count(
            label, self.report.text(name), self.report.text(name, PREVIOUS)
        )

    def note(self, label: str, name: str, limit: int = _NOTE_LENGTH) -> str | None:
        text = self.report.text(name)
        return f"{label}: {_clip(text, limit)}" if _informative(text) else None

    def answer(self, label: str, name: str) -> str | None:
        value = _yes(self.report.text(name))
        return None if value is None else f"{label}: {'yes' if value else 'no'}"

    def section(self, title: str, *lines: str | None) -> None:
        kept = [line for line in lines if line]
        if kept:
            self.lines += ["", f"{title}:", *(f"- {line}" for line in kept)]

    # --- sections ----------------------------------------------------------------

    def company_section(self) -> None:
        report = self.report
        year = int(self.year_end[:4])
        assured = report.text(
            "WhetherTheCompanyHasUndertakenAssessmentOrAssuranceOfTheBRSRCore"
        )
        providers = dict.fromkeys(
            name
            for table, rows in report.tables.items()
            if table in ("AssessmentOrAssuranceProviderAxis", "AssuranceProviderAxis")
            for row in rows
            if _meaningful(name := row["values"].get(
                "NameOfTheCompanyOrLLPOrFirmOfAssessmentOrAssuranceProvider"
            ))
        )
        if _yes(assured):
            extent = report.text("TypeOfAssessmentOrAssuranceObtain")
            assurance = "External assurance of the BRSR Core data: yes" + (
                f", by {', '.join(providers)}" if providers else ""
            ) + (f" (extent filed as {extent!r})" if _meaningful(extent) else "")
        else:
            assurance = "External assurance of the BRSR Core data: " + (
                "none reported" if assured is None else assured
            )
        activities = [
            f"{row['values'].get('DescriptionOfBusinessActivity', 'unnamed')} "
            f"{format_share(share)}"
            for row in report.rows(
                "DetailsOfBusinessActivitiesAccountingForNinetyPercentOfTheTurnoverAxis"
            )
            if (share := self._fraction(
                "Business activity",
                row["values"].get("PercentageOfTotalTurnoverForBusinessActivities"),
            )) is not None
        ]
        turnover = report.number("Turnover")
        net_worth = report.number("NetWorth")
        self.section(
            f"COMPANY AND SCOPE (financial year {year - 1}-{year % 100:02d}, "
            f"ended {self.year_end})",
            f"Company: {self.company}" if self.company else None,
            f"Figures cover: {report.text('ReportingBoundary')}"
            if report.text("ReportingBoundary") else None,
            f"Turnover: {format_rupees(turnover)}" if turnover is not None else None,
            self.rupees("Revenue from operations", "RevenueFromOperations"),
            f"Net worth: {format_rupees(net_worth)}" if net_worth is not None else None,
            self.share(
                "Exports as a share of turnover",
                report.text("PercentageOfContributionOfExportsInTheTotalTurnoverOfTheEntity"),
            ),
            "Share of turnover by activity: " + "; ".join(activities)
            if activities else None,
            assurance,
        )

    def workforce_section(self) -> None:
        report = self.report

        def people(group: str, gender: str) -> float | None:
            return to_number(report.cell(
                "NumberOfEmployeesOrWorkersIncludingDifferentlyAbled",
                {
                    "DetailsOfEmployeesAndWorkersIncludingDifferentlyAbledAxis": group,
                    "GenderAxis": gender,
                },
            ))

        def headcount(label: str, group: str) -> str | None:
            total, women = people(group, "Gender"), people(group, "Female")
            if not total:
                return None
            text = f"{label}: {_count(total)}"
            if women is not None:
                text += f" (women: {_count(women)}, or {format_share(women / total)})"
            return text

        def turnover_rate(label: str, group: str, gender: str) -> str | None:
            cells = [
                report.cell(
                    "TurnoverRate",
                    {"PermanentEmployeesAndWorkersAxis": group, "GenderAxis": gender},
                    year,
                )
                for year in (CURRENT, PREVIOUS, TWO_YEARS_AGO)
            ]
            if not any(to_number(cell) for cell in cells):
                return None
            line = self.share(label, cells[0], cells[1])
            older = self._fraction(label, cells[2])
            if line and older is not None:
                line += f"; two years ago: {format_share(older)}"
            return line

        self.section(
            "WORKFORCE",
            headcount("Permanent employees", "PermanentEmployees"),
            headcount("Employees other than permanent", "OtherThanPermanentEmployees"),
            headcount("All employees", "Employees"),
            headcount("Permanent workers", "PermanentWorkers"),
            headcount(
                "Workers other than permanent, such as contract workers",
                "OtherThanPermanentWorkers",
            ),
            headcount("All workers", "Workers"),
            turnover_rate(
                "Staff leaving rate, permanent employees", "PermanentEmployees", "Gender"
            ),
            turnover_rate("Staff leaving rate, women employees", "PermanentEmployees", "Female"),
            turnover_rate("Staff leaving rate, permanent workers", "PermanentWorkers", "Gender"),
            self.share_of(
                "Spending on staff well-being as a share of revenue",
                "PercentageOfCostIncurredOnWellBeingMeasuresWithRespectToTotalRevenueOfTheCompany",
            ),
        )

    def leadership_section(self) -> None:
        report = self.report

        def women_among(label: str, total_name: str, women_name: str) -> str | None:
            total, women = report.number(total_name), report.number(women_name)
            if not total or women is None:
                return None
            return (
                f"{label}: {_count(total)} "
                f"(women: {_count(women)}, or {format_share(women / total)})"
            )

        def median(label: str, name: str) -> str | None:
            men, women = (
                to_number(report.cell(name, {"GenderAxis": gender}))
                for gender in ("Male", "Female")
            )
            filed = [value for value in (men, women) if value]
            if filed and min(filed) < _MIN_PLAUSIBLE_PAY:
                self.warnings.append(
                    f"{label}: filed as {' and '.join(f'{value:g}' for value in filed)}, "
                    "too small to be rupees; left out"
                )
                return None
            parts = [
                f"{who} {format_rupees(value)}"
                for who, value in (("men", men), ("women", women))
                if value
            ]
            if not parts:
                return None
            text = f"{label}: " + ", ".join(parts)
            if men and women:
                text += f" (women's median is {format_share(women / men)} of men's)"
            return text

        self.section(
            "LEADERSHIP AND PAY",
            women_among(
                "Board of directors", "TotalNumberOfBoardOfDirectors",
                "NumberOfFemaleBoardOfDirectors",
            ),
            women_among(
                "Key management personnel", "TotalNumberOfKeyManagementPersonnel",
                "NumberOfFemaleKeyManagementPersonnel",
            ),
            median(
                "Median yearly pay of directors",
                "MedianOfRemunerationOrSalaryOrWagesOfBoardOfDirectors",
            ),
            median(
                "Median yearly pay of key management personnel",
                "MedianOfRemunerationOrSalaryOrWagesOfKeyManagerialPersonnel",
            ),
            median(
                "Median yearly pay of other employees",
                "MedianOfRemunerationOrSalaryOrWagesOfEmployeesOtherThanBodAndKMP",
            ),
            median(
                "Median yearly pay of workers",
                "MedianOfRemunerationOrSalaryOrWagesOfWorkers",
            ),
            self.share_of(
                "Women's share of total wages",
                "PercentageOfGrossWagesPaidToFemaleToTotalWagesPaid",
            ),
        )

    def safety_section(self) -> None:
        has_workers = to_number(self.report.cell(
            "NumberOfEmployeesOrWorkersIncludingDifferentlyAbled",
            {
                "DetailsOfEmployeesAndWorkersIncludingDifferentlyAbledAxis": "Workers",
                "GenderAxis": "Gender",
            },
        ))
        lines = []
        deaths = sum(
            to_number(self.report.cell("NumberOfFatalities", {"EmployeesAndWorkersAxis": group}))
            or 0
            for group in ("Employees", "Workers")
        )
        if deaths:
            self.must_mention.append({
                "topic": "the deaths at work", "any_of": ["death", "died", "fatal"],
            })
        for label, name in (
            ("Deaths at work", "NumberOfFatalities"),
            (
                "Serious injuries or ill health, excluding deaths",
                "HighConsequenceWorkRelatedInjuryOrIllHealthExcludingFatalities",
            ),
            ("Recordable work injuries", "TotalRecordableWorkRelatedInjuries"),
            (
                "Lost-time injuries per million hours worked",
                "LostTimeInjuryFrequencyRatePerOneMillionPersonHoursWorked",
            ),
        ):
            for group in ("Employees", "Workers"):
                cells = [
                    self.report.cell(name, {"EmployeesAndWorkersAxis": group}, year)
                    for year in (CURRENT, PREVIOUS)
                ]
                if group == "Workers" and not has_workers and not any(
                    to_number(cell) for cell in cells
                ):
                    continue
                lines.append(self.count(f"{label}, {group.lower()}", *cells))
        self.section("SAFETY", *lines)

    def complaints(
        self, axis: str, filed: str, pending: str, names: dict[str, str], prefix: str
    ) -> list[str | None]:
        """One line per kind with complaints, then one line for those without."""
        lines: list[str | None] = []
        none_reported = []
        for member, label in names.items():
            cells = [
                self.report.cell(filed, {axis: member}, year)
                for year in (CURRENT, PREVIOUS)
            ]
            if to_number(cells[0]) is None:
                continue
            if not any(to_number(cell) for cell in cells):
                none_reported.append(label)
                continue
            line = self.count(f"{prefix} {label}", *cells)
            open_now = to_number(self.report.cell(pending, {axis: member}))
            if line and open_now is not None:
                line += f"; pending at year end: {_count(open_now)}"
            lines.append(line)
        if none_reported:
            lines.append(f"{prefix} {', '.join(none_reported)}: none in either year")
        return lines

    def complaints_section(self) -> None:
        posh = self.count_of(
            "Sexual harassment complaints under the POSH law",
            "TotalComplaintsReportedUnderSexualHarassmentOfWomenAtWorkplace",
        )
        upheld = self.count_of("of these upheld", "ComplaintsOnPOSHUpHeld")
        if posh and upheld:
            posh += f"; {upheld}"
        self.section(
            "COMPLAINTS",
            *self.complaints(
                "StakeHolderGroupFromWhomComplaintIsReceivedAxis",
                "NumberOfComplaintsFiledFromStakeHolderGroupDuringTheYear",
                "NumberOfComplaintsPendingFromStakeHolderGroupResolutionAtTheEndOfYear",
                _STAKEHOLDERS, "Complaints from",
            ),
            *self.complaints(
                "ComplaintsAxis",
                "NumberOfComplaintsFiledDuringTheYear",
                "NumberOfComplaintsPendingResolutionAtTheEndOfYear",
                _EMPLOYEE_COMPLAINTS, "Employee complaints about",
            ),
            posh,
            *self.complaints(
                "ConsumerComplaintsP9Axis",
                "ConsumerComplaintsReceivedDuringTheYear",
                "ConsumerComplaintsPendingResolutionAtEndOfYear",
                _CONSUMER_COMPLAINTS, "Consumer complaints about",
            ),
        )

    def legal_cases(self, label: str, axis: str, suffix: str, amount: str | None) -> list[str]:
        """Fines, settlements and similar; filers also enter rows saying "Nil"."""
        lines = []
        amounts = []
        for row in self.report.rows(axis):
            values = row["values"]
            rupees = to_number(values.get(amount)) if amount else None
            agency = values.get(
                "NameOfTheRegulatoryOrEnforcementAgenciesOrJudicialInstitutionsFor" + suffix
            )
            brief = values.get(f"BriefOfTheMonetaryCaseFor{suffix}ExplanatoryTextBlock")
            if not rupees and not _meaningful(agency) and not _meaningful(brief):
                continue
            if not rupees:
                parts = [f"{label}: no amount filed"]
            elif rupees < _MIN_PLAUSIBLE_FINE:
                parts = [
                    f"{label}: amount filed as {rupees:g}, too small to be rupees, "
                    "so the unit is unclear"
                ]
                self.must_mention.append({
                    "topic": f"the {label.lower()} with an unclear amount",
                    "any_of": ["fine", "penalt", "settle", "compound"],
                })
            else:
                parts = [f"{label}: {format_rupees(rupees)}"]
                amounts.append(rupees)
            if _meaningful(agency):
                parts.append(f"authority: {_clip(agency, 200)}")
            if _meaningful(brief):
                parts.append(f"case: {_clip(brief, 350)}")
            appeal = _yes(values.get("HasAnAppealBeenPreferredFor" + suffix))
            if appeal is not None:
                parts.append("appealed" if appeal else "not appealed")
            lines.append("; ".join(parts))
        if len(amounts) > 1:
            lines.append(
                f"{label}, total of the {len(amounts)} amounts (calculated): "
                f"{format_rupees(sum(amounts))}"
            )
        for rupees in sorted(amounts, reverse=True)[:_MAX_REQUIRED_CASES]:
            self.must_mention.append({
                "topic": f"the {label.lower()} of {format_rupees(rupees)}",
                "any_of": [format_rupees(rupees), format_rupees(sum(amounts))],
            })
        return lines

    def ethics_section(self) -> None:
        cases = [
            line
            for arguments in (
                ("Fine or penalty", "PenaltyOrFineAxis", "PenaltyOrFine",
                 "AmountOfFinesOrPenalties"),
                ("Settlement", "SettlementAxis", "Settlement", "AmountOfSettlement"),
                ("Compounding fee", "CompoundingFeeAxis", "CompoundingFee",
                 "AmountOfCompoundingFee"),
                ("Imprisonment", "ImprisonmentAxis", "Imprisonment", None),
                ("Punishment", "PunishmentAxis", "Punishment", None),
            )
            for line in self.legal_cases(*arguments)
        ]
        issues = [
            "Anti-competitive conduct: " + _clip(brief, 350)
            for row in self.report.rows("IssuesRelatedToAntiCompetitiveAxis")
            if _meaningful(brief := row["values"].get(
                "BriefOfAnyIssuesRelatedToAntiCompetitiveConductByTheEntity"
            ))
        ]
        note_name = "NotesPrinciple1ExplanatoryTextBlock"
        note = self.note("Company's own note on ethics and legal matters", note_name, 1200)
        # The largest ones, so a summary cannot give only the smaller part of an award.
        large = sorted(
            {match.group(0): to_number(match.group(1)) or 0
             for match in _LARGE_AMOUNT.finditer(note or "")}.items(),
            key=lambda item: item[1], reverse=True,
        )
        for written, _ in large[:_MAX_REQUIRED_CASES]:
            self.must_mention.append({
                "topic": f"the {written} in the company's note on legal matters",
                "any_of": [written],
            })
        self.section(
            "ETHICS, FINES AND LEGAL MATTERS",
            *(cases or ["Fines, penalties, settlements or punishments: none listed"]),
            *issues,
            note,
            self.count_of(
                "Directors facing action for bribery or corruption",
                "NumberOfDirectorsAgainstWhomDisciplinaryActionWasTaken",
            ),
            self.count_of(
                "Key managers facing action for bribery or corruption",
                "NumberOfKMPsAgainstWhomDisciplinaryActionWasTaken",
            ),
            self.count_of(
                "Employees facing action for bribery or corruption",
                "NumberOfEmployeesAgainstWhomDisciplinaryActionWasTaken",
            ),
            self.count_of(
                "Conflict-of-interest complaints against directors",
                "NumberOfComplaintsReceivedInRelationToIssuesOfConflictOfInterestOfTheDirectors",
            ),
            self.count_of(
                "Conflict-of-interest complaints against key managers",
                "NumberOfComplaintsReceivedInRelationToIssuesOfConflictOfInterestOfTheKMPs",
            ),
            self.answer(
                "Has an anti-corruption policy",
                "DoesTheEntityHaveAnAntiCorruptionOrAntiBriberyPolicy",
            ),
        )

    def _related_party_scale(self, year: str) -> float | None:
        """Factor to rupees, found by comparing the table's sales total with revenue."""
        revenue = self.report.number("RevenueFromOperations", year)
        sales = self.report.number(
            "AmountOfTotalSalesForShareOfRelatedPartyTransactions", year
        )
        if not revenue or not sales:
            return None
        return next(
            (scale for scale in _RUPEE_SCALES if 0.5 <= sales * scale / revenue <= 2), None
        )

    def business_section(self) -> None:
        def days(year: str) -> str | None:
            match = re.fullmatch(
                r"P(\d+)D", self.report.text("NumberOfDaysOfAccountsPayable", year) or ""
            )
            return match.group(1) if match and int(match.group(1)) else None

        scales = {year: self._related_party_scale(year) for year in (CURRENT, PREVIOUS)}
        if self.report.number("AmountOfSalesToRelatedParties") is not None:
            if scales[CURRENT] is None:
                self.warnings.append(
                    "Related-party amounts are left out: their unit is unclear, because "
                    "the filed sales total does not match the revenue"
                )
            elif scales[CURRENT] != 1:
                self.warnings.append(
                    "Related-party amounts were not filed in rupees; converted using "
                    "the filed sales total, which must be close to the revenue"
                )

        if self.report.number("AmountOfLoansAndAdvancesGivenToRelatedParties"):
            self.must_mention.append({
                "topic": "the loans and advances to related parties",
                "any_of": ["loans", "advances"],
            })

        def related(label: str, amount: str, percent: str) -> list[str | None]:
            return [
                self.rupees(label, amount, scales) if self.report.number(amount) else None,
                self.share_of(f"{label}, as a share of the total", percent),
            ]

        self.section(
            "RELATED PARTIES AND CONCENTRATION",
            *related(
                "Purchases from related parties", "AmountOfPurchasesFromRelatedParties",
                "PercentageOfPurchasesFromRelatedPartiesInTotalPurchasesForShareOfRelatedPartyTransactions",
            ),
            *related(
                "Sales to related parties", "AmountOfSalesToRelatedParties",
                "PercentageOfSalesToRelatedPartiesInTotalSalesForShareOfRelatedPartyTransactions",
            ),
            *related(
                "Loans and advances to related parties",
                "AmountOfLoansAndAdvancesGivenToRelatedParties",
                "PercentageOfLoansAndAdvancesGivenToRelatedPartiesInTotalLoansAndAdvances",
            ),
            *related(
                "Investments in related parties", "AmountOfInvestmentsInRelatedParties",
                "PercentageOfInvestmentsInRelatedPartiesInTotalInvestments",
            ),
            self.share_of(
                "Sales through dealers and distributors, as a share of sales",
                "PercentageOfSalesToDealersOrDistributorsInTotalSales",
            ),
            self.count("Days taken to pay suppliers", days(CURRENT), days(PREVIOUS)),
            self.share_of(
                "Purchases from small producers and MSMEs, as a share of inputs",
                "PercentageOfDirectlySourcedFromMSMEsOrSmallProducers",
            ),
        )

    def environment_section(self) -> None:
        report = self.report
        unit, factor = _UNITS.get(report.unit("TotalScope1Emissions") or "", _NO_UNIT)
        other_unit, other_factor = _UNITS.get(
            report.unit("TotalScope2Emissions") or "", _NO_UNIT
        )
        own: dict[str, float] = {}
        for year in (CURRENT, PREVIOUS):
            first = report.number("TotalScope1Emissions", year)
            second = report.number("TotalScope2Emissions", year)
            if first is not None and second is not None and unit == other_unit:
                own[year] = first * factor + second * other_factor
        intensity = {
            year: total / (revenue / 10_000_000)
            for year, total in own.items()
            if (revenue := report.number("RevenueFromOperations", year))
        }
        per_crore = None
        if CURRENT in intensity:
            # Small companies' values would all round to 0.00 with two decimals.
            digits = 2 if min(intensity.values()) >= 1 else 4
            now, before = intensity[CURRENT], intensity.get(PREVIOUS)
            suffix = f"{unit} per Rs. 1 crore of revenue"
            per_crore = _pair(
                "Scope 1 and 2 emissions intensity (calculated)",
                f"{now:.{digits}f} {suffix}",
                None if before is None else f"{before:.{digits}f}",
                "" if before is None else _change(now, before, ""),
            )

        def part(whole_name: str, part_name: str, year: str) -> str | None:
            whole, portion = report.number(whole_name, year), report.number(part_name, year)
            return str(portion / whole) if whole and portion is not None else None

        energy = "TotalEnergyConsumedFromRenewableAndNonRenewableSources"
        renewable = "TotalEnergyConsumedFromRenewableSources"
        parts = [
            report.number(name)
            for name in (renewable, "TotalEnergyConsumedFromNonRenewableSources", energy)
        ]
        # Some filings give parts that do not add up to the total, or only zeros.
        has_split = None not in parts and abs(parts[0] + parts[1] - parts[2]) <= (
            0.01 * parts[2]
        )
        unitless = any(
            report.number(name) is not None and report.unit(name) not in _UNITS
            for name in ("TotalScope1Emissions", energy, "TotalWasteGenerated")
        )
        if unitless:
            self.must_mention.append({
                "topic": "that the filing states no units for its environment figures",
                "any_of": ["unit"],
            })
        complies = _yes(report.text("IsTheEntityCompliantWithTheApplicableEnvironmentalLaw"))
        if complies is False:
            self.must_mention.append({
                "topic": "that the company answered it does NOT comply with all "
                "environmental law",
                "any_of": ["not comply", "not compliant", "not fully", "non-compli", "noncompli"],
            })
        rows = [
            self.measure("Scope 1 emissions (own fuel use)", "TotalScope1Emissions"),
            self.measure("Scope 2 emissions (purchased electricity)", "TotalScope2Emissions"),
            self._measured(
                "Scope 1 and 2 emissions together (calculated)",
                own[CURRENT], own.get(PREVIOUS), unit,
            ) if CURRENT in own else None,
            per_crore,
            self.measure(
                "Scope 3 emissions (suppliers, travel, product use and other)",
                "TotalScope3Emissions",
            ),
            self.measure("Energy used", energy),
            self.share(
                "Renewable share of energy (calculated)",
                part(energy, renewable, CURRENT), part(energy, renewable, PREVIOUS),
            ) if has_split else None,
            self.measure("Water consumed", "TotalVolumeOfWaterConsumption"),
            self.measure("Water withdrawn", "TotalVolumeOfWaterWithdrawal"),
            self.measure("Waste generated", "TotalWasteGenerated"),
            self.share(
                "Waste recycled or otherwise recovered, as a share of waste generated "
                "(calculated)",
                part("TotalWasteGenerated", "TotalWasteRecovered", CURRENT),
                part("TotalWasteGenerated", "TotalWasteRecovered", PREVIOUS),
            ),
            None if complies is None
            else "Environmental law: the company says it complies" if complies
            else "Environmental law: the company answered that it does NOT comply with "
            "all applicable law",
        ]
        rows += [
            "Environmental non-compliance: " + _clip(detail, 300)
            for row in report.rows("LawOrRegulationOrGuidelinesAxis")
            if _meaningful(detail := row["values"].get("ProvideDetailsOfTheNonCompliance"))
        ]
        self.section("ENVIRONMENT", *rows)

    def customers_section(self) -> None:
        self.section(
            "DATA SECURITY AND PRODUCTS",
            self.count_of("Data breaches", "NumberOfInstancesOfDataBreachesAlongWithImpact"),
            self.share_of(
                "Share of data breaches involving customers' personal data",
                "PercentageOfDataBreachesInvolvingPersonallyIdentifiableInformationOfCustomers",
            ) if self.report.number("NumberOfInstancesOfDataBreachesAlongWithImpact") else None,
            self.note("Impact of data breaches", "DetailsOfImpactOfDataBreachesExplanatoryTextBlock"),
            self.answer(
                "Has a cyber security and data privacy policy",
                "DoesTheEntityHaveAFrameworkOrPolicyOnCyberSecurityAndRisksRelatedToDataPrivacy",
            ),
            self.count_of("Voluntary product recalls", "NumberOfVoluntaryRecalls"),
            self.count_of("Forced product recalls", "NumberOfForcedRecalls"),
        )

    def community_section(self) -> None:
        report = self.report
        projects = sorted(
            (
                (people, row["values"].get("CSRProject", "unnamed project"))
                for row in report.rows("CSRProjectsAxis")
                if (people := to_number(
                    row["values"].get("NumberOfPersonsBenefittedFromCSRProjects")
                ))
            ),
            reverse=True,
        )
        spent = sum(
            to_number(row["values"].get("AmountSpentForCSRProjectsUndertaken")) or 0
            for row in report.rows("CSRProjectsUndertakenAxis")
        )
        self.section(
            "COMMUNITY WORK (CSR)",
            self.answer(
                "CSR spending is legally required",
                "WhetherCSRIsApplicableAsPerSection135OfCompaniesAct2013",
            ),
            "Largest CSR projects by people reached: " + "; ".join(
                f"{_clip(name, 80)} {format_quantity(people)}" for people, name in projects[:3]
            ) if projects else None,
            f"CSR spending in government-designated aspirational districts: "
            f"{format_rupees(spent)} (only part of total CSR spending)" if spent else None,
        )

    def policy_section(self) -> None:
        rows = self.report.rows("PrincipleAxis")

        def without(name: str) -> str:
            numbers = [
                row["members"]["PrincipleAxis"].removeprefix("Principle")
                for row in rows
                if _yes(row["values"].get(name)) is False
            ]
            return ", ".join(numbers)

        lines = []
        for label, name in (
            ("Responsible-business principles (of 9) with no policy",
             "WhetherYourEntitysPolicyOrPoliciesCoverEachPrincipleAndItsCoreElementsOfTheNGRBCs"),
            ("Principles whose policy is not approved by the board",
             "HasThePolicyBeenApprovedByTheBoard"),
            ("Principles whose policy does not extend to value chain partners",
             "DoTheEnlistedPoliciesExtendToYourValueChainPartners"),
        ):
            if rows:
                lines.append(f"{label}: {without(name) or 'none'}")
        targets = dict.fromkeys(
            text
            for row in rows
            if _informative(text := row["values"].get(
                "SpecificCommitmentsGoalsAndTargetsSetByTheEntityWithDefinedTimelinesExplanatoryTextBlock"
            ))
        )
        lines += [f"Stated target: {_clip(text, 400)}" for text in list(targets)[:4]]
        self.section("POLICIES AND TARGETS", *lines)

    def risks_section(self) -> None:
        # A company may list the same issue twice, as a risk and as an opportunity.
        issues: dict[str, dict] = {}
        for row in self.report.rows("EntitysMaterialResponsibleBusinessConductIssuesAxis"):
            values = row["values"]
            name = values.get("MaterialIssueIdentified")
            if not _meaningful(name):
                continue
            issue = issues.setdefault(name.casefold(), {"name": name, "kinds": "", "reason": ""})
            issue["kinds"] += values.get("IndicateWhetherRiskOrOpportunity", "")
            reason = values.get("RationaleForIdentifyingTheRiskOpportunity")
            if not issue["reason"] and _meaningful(reason):
                issue["reason"] = reason
        lines = []
        for issue in issues.values():
            kinds = [
                word for letter, word in (("R", "risk"), ("O", "opportunity"))
                if letter in issue["kinds"]
            ]
            line = f"{_clip(issue['name'], 120)} ({' and '.join(kinds) or 'type not given'})"
            if issue["reason"]:
                line += f": {_clip(issue['reason'], 180)}"
            lines.append(line)
        if len(lines) > _MAX_MATERIAL_ISSUES:
            extra = len(lines) - _MAX_MATERIAL_ISSUES
            lines = lines[:_MAX_MATERIAL_ISSUES] + [f"{extra} more issues are not shown here"]
        self.section("RISKS AND OPPORTUNITIES NAMED BY THE COMPANY", *lines)

    def notes_section(self) -> None:
        self.section(
            "COMPANY'S OWN NOTES (quoted, may be cut)",
            self.note(
                "Director's statement",
                "StatementByDirectorResponsibleForTheBusinessResponsibilityReport"
                "HighlightingESGRelatedChallengesTargetsAndAchievementsExplanatoryTextBlock",
            ),
            self.note(
                "Corrective action on fines, corruption or conflicts of interest",
                "DetailsOfAnyCorrectiveActionTakenOrUnderwayOnIssuesRelatedToFinesOrPenalties"
                "OrActionTakenByRegulatorsOrLawEnforcementAgenciesOrJudicialInstitutionsOnCases"
                "OfCorruptionAndConflictsOfInterestExplanatoryTextBlock",
            ),
            self.note(
                "Corrective action on safety",
                "DetailsOfAnyCorrectiveActionTakenOrUnderwayToAddressSafetyRelatedIncidents"
                "OfYourPlantsAndOfficesThatWereAssessedExplanatoryTextBlock", 400,
            ),
            *(
                self.note(f"Note on {topic}", f"NotesPrinciple{number}ExplanatoryTextBlock", limit)
                for number, topic, limit in (
                    (3, "employees", 400),
                    (5, "human rights", 400),
                    (6, "environment", 700),
                    (7, "public policy", 400),
                    (9, "customers", 400),
                )
            ),
        )


def build_facts(parsed: dict) -> tuple[str, list[str], list[dict]]:
    """Return the facts as text, warnings about the data, and points not to leave out."""
    facts = _Facts(parsed)
    facts.company_section()
    facts.ethics_section()
    facts.business_section()
    facts.leadership_section()
    facts.workforce_section()
    facts.safety_section()
    facts.complaints_section()
    facts.customers_section()
    facts.environment_section()
    facts.risks_section()
    facts.policy_section()
    facts.community_section()
    facts.notes_section()
    return "\n".join(facts.lines).strip(), list(dict.fromkeys(facts.warnings)), facts.must_mention
