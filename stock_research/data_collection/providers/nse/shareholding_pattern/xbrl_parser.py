"""Turn an NSE shareholding-pattern XBRL file into a small set of useful facts."""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ElementTree

PROMOTERS = "shareholdingofpromoterandpromotergroup"
PUBLIC = "publicshareholding"
TOTAL = "shareholdingpattern"
CUSTODIAN = "custodianordrholder"

# Normalized XBRL category -> readable label, in report order.
CATEGORY_LABELS = {
    PROMOTERS: "Promoters and promoter group (total)",
    "indian": "Promoters - Indian",
    "foreign": "Promoters - foreign",
    PUBLIC: "Public (total)",
    "institutionsdomestic": "Domestic institutions (total)",
    "mutualfundsoruti": "Mutual funds",
    "insurancecompanies": "Insurance companies",
    "providentfundsorpensionfunds": "Provident and pension funds",
    "alternativeinvestmentfunds": "Alternative investment funds",
    "banks": "Banks",
    "financialinstitutionorbanks": "Financial institutions and banks",
    "nbfcsregisteredwithrbi": "NBFCs",
    "sovereignwealthfundsdomestic": "Sovereign wealth funds (domestic)",
    "assetreconstructioncompanies": "Asset reconstruction companies",
    "otherfinancialinstitutions": "Other financial institutions",
    "otherinstitutionsdomestic": "Other domestic institutions",
    "institutionsforeign": "Foreign institutions (total)",
    "institutionsforeignportfolioinvestor": "Foreign portfolio investors",
    "institutionsforeignportfolioinvestorcategoryone": "Foreign portfolio investors - category I",
    "institutionsforeignportfolioinvestorcategorytwo": "Foreign portfolio investors - category II",
    "foreigndirectinvestment": "Foreign direct investment",
    "foreignventurecapitalinvestors": "Foreign venture capital investors",
    "sovereignwealthfundsforeign": "Sovereign wealth funds (foreign)",
    "overseasdepositories": "Overseas depositories",
    "otherinstitutionsforeign": "Other foreign institutions",
    "institutions": "Institutions (total)",
    "otherinstitutions": "Other institutions",
    "governments": "Government bodies (non-promoter)",
    "noninstitutions": "Non-institutions (total of retail, companies, NRIs and others)",
    "residentindividualshareholdersholdingnominalsharecapitaluptorstwolakh":
        "Small retail individuals (nominal capital up to Rs. 2 lakh)",
    "residentindividualshareholdersholdingnominalsharecapitalinexcessofrstwolakh":
        "Large individuals (nominal capital above Rs. 2 lakh)",
    "individualshareholdersholdingnominalsharecapitaluptorstwolakh":
        "Small retail individuals (nominal capital up to Rs. 2 lakh)",
    "individualshareholdersholdingnominalsharecapitalinexcessofrstwolakh":
        "Large individuals (nominal capital above Rs. 2 lakh)",
    "bodiescorporate": "Bodies corporate",
    "nonresidentindians": "Non-resident Indians",
    "foreigncompanies": "Foreign companies",
    "foreignnationals": "Foreign nationals",
    "directorsanddirectorsrelatives": "Directors and their relatives",
    "keymanagerialpersonnel": "Key managerial personnel",
    "associatecompaniesorsubsidiaries": "Associate companies or subsidiaries",
    "investoreducationandprotectionfund": "Investor Education and Protection Fund",
    "othernoninstitutions": "Other non-institutions",
    "employeebenefitstrusts": "Employee benefit trusts",
}

_PROMOTER_HOLDER = re.compile(
    r"IndividualsOrHUF|OthersIndianShareholders|OtherForeignShareholders"
    r"|CentralGovernmentOrStateGovernment|NonResidentIndividuals"
)
_MAX_NOTE_CHARS = 1500


class ShareholdingXMLError(RuntimeError):
    pass


def _context_key(context_id: str) -> str:
    """Join the two contexts ("as of" and "duration") describing one item.

    Since June 2025 they are "X" and "D_X"; before that "XI" and "XD".
    """
    key = context_id.removeprefix("D_")
    if key.endswith("_ContextI"):
        return key.removesuffix("_ContextI")
    return re.sub(r"(?<=[A-Za-z0-9])[ID]$", "", key)


def _category_key(key: str) -> str:
    # Older filings contain the misspellings "Catergory" and "Goverments".
    return key.lower().replace("catergory", "category").replace(
        "goverments", "governments"
    )


def _number(group: dict[str, str], *names: str) -> int:
    """First non-zero value among names; a blank or missing value counts as 0."""
    for name in names:
        try:
            value = int(float(group.get(name) or 0))
        except ValueError:
            continue
        if value:
            return value
    return 0


def _pledged(group: dict[str, str]) -> int:
    return _number(
        group,
        "NumberOfSharesEncumbered",
        "NumberOfSharesEncumberedUnderPledged",
        "PledgedOrEncumberedNumberOfShares",
    )


def _clean_text(value: str) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", value))
    return re.sub(r"\s+", " ", text).strip()


def parse_shareholding_xml(content: bytes) -> dict:
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError as exc:
        raise ShareholdingXMLError(f"Not a valid XML file: {exc}") from exc

    groups: dict[str, dict[str, str]] = {}
    for element in root.iter():
        context = element.attrib.get("contextRef")
        value = (element.text or "").strip()
        # NSE masks private values (PAN etc.) as asterisks.
        if context and value and value.strip("*"):
            name = element.tag.rsplit("}", 1)[-1]
            groups.setdefault(_context_key(context), {})[name] = value

    totals = {
        _category_key(key): group
        for key, group in groups.items()
        if "NumberOfShares" in group and not key[-1].isdigit()
    }
    total_shares = _number(totals.get(TOTAL, {}), "NumberOfShares")
    if not total_shares:
        raise ShareholdingXMLError("No total share count found in the XML")
    custodian_shares = _number(totals.get(CUSTODIAN, {}), "NumberOfShares")
    # SEBI percentages exclude shares held by the custodian for ADRs/GDRs.
    base = total_shares - custodian_shares

    def percent(shares: int) -> float:
        return shares / base * 100 if base else 0.0

    categories = {}
    for key, label in CATEGORY_LABELS.items():
        shares = _number(totals.get(key, {}), "NumberOfShares")
        if shares:
            categories[key] = {
                "label": label,
                "shares": shares,
                "percent": percent(shares),
                "holders": _number(totals[key], "NumberOfShareholders"),
            }

    holders: dict[tuple[str, str], dict] = {}
    beneficial_owners: list[str] = []
    for key, group in groups.items():
        owner = group.get("NameOfSignificantBeneficialOwners")
        if owner and _clean_text(owner) not in beneficial_owners:
            beneficial_owners.append(_clean_text(owner))
        name = _clean_text(group.get("NameOfTheShareholder", ""))
        shares = _number(group, "NumberOfShares")
        is_category = "Category" in (
            group.get("WhetherACategoryOrMoreThan1PercentageOfShareholding"),
            group.get("WhetherACategoryOrMoreThan1PercentageOfShareHolding"),
        )
        if not name or not shares or is_category or not key[-1].isdigit():
            continue
        if _PROMOTER_HOLDER.search(key):
            section = "promoter"
        elif re.search(r"CustodianOrDRHolder|EmployeeBenefit", key):
            section = "other"
        else:
            section = "public"
        holder = holders.setdefault((section, name.casefold()), {
            "name": name,
            "section": section,
            "shares": 0,
            "pledged_shares": 0,
        })
        holder["shares"] += shares
        holder["pledged_shares"] += _pledged(group)
    holder_list = sorted(holders.values(), key=lambda item: -item["shares"])
    for holder in holder_list:
        # Custodian shares are outside the percentage base.
        holder["percent"] = (
            None if holder["section"] == "other" else percent(holder["shares"])
        )

    total = totals[TOTAL]
    notes = [
        _clean_text(value)[:_MAX_NOTE_CHARS]
        for group in groups.values()
        for name, value in group.items()
        if name == "DisclosureOfNotesOnShareholdingPatternExplanatoryTextBlock"
    ]
    return {
        "as_on_date": next(
            (g["DateOfReport"] for g in groups.values() if "DateOfReport" in g), None
        ),
        "total_shares": total_shares,
        "total_holders": _number(total, "NumberOfShareholders"),
        "depository_receipt_shares": custodian_shares,
        "categories": categories,
        "holders": holder_list,
        "promoter_pledged_shares": _pledged(totals.get(PROMOTERS, {})),
        "convertible_warrant_esop_shares": _number(
            total,
            "NumberOfSharesUnderlyingOutstandingConvertibleSecuritiesWarrantsAndESOP",
            "NumberOfSharesUnderlyingOutstandingConvertibleSecurities",
            "NumberOfConvertibleSecuritiesAndWarrants",
        ),
        "esop_shares": _number(total, "NumberOfSharesOutstandingESOPGranted"),
        "locked_in_shares": _number(total, "NumberOfTheLockedInShares"),
        "partly_paid_shares": _number(total, "NumberOfPartlyPaidUpEquityShares"),
        "beneficial_owners": beneficial_owners,
        "notes": notes,
    }
