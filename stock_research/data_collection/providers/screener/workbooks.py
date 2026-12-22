"""Checks of the Screener Excel files that the user uploads.

The user exports a file on screener.in with their own account and uploads it in the app. The file
is checked before it is kept in the database: it must be readable, contain figures, and be of the
chosen company.
"""

from __future__ import annotations

import io
import re
import zipfile
from typing import Any
from urllib.parse import quote

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from .symbols import Stock

MAX_FILE_BYTES = 5 * 1024 * 1024
# Words that differ between the lists of the exchange and of Screener
_LEGAL_FORM = {"ltd", "limited", "lt", "l", "the", "co", "company", "corp", "corporation"}


class WorkbookError(ValueError):
    pass


def export_page(symbol: str) -> str:
    """Page of the company on Screener, with the "Export to Excel" button."""
    return f"https://www.screener.in/company/{quote(symbol, safe='')}/consolidated/"


def _name_words(name: str) -> list[str]:
    return [word for word in re.findall(r"[a-z0-9&]+", name.casefold()) if word not in _LEGAL_FORM]


def same_company(a: str, b: str) -> bool:
    """Whether two names of a listed company match, such as "TATA CONSULTANCY SERV LT" and
    "TATA CONSULTANCY SERVICES LTD". The first two words must agree; one may be shortened."""
    first, second = _name_words(a), _name_words(b)
    count = min(2, len(first), len(second))
    return count > 0 and all(
        x.startswith(y) or y.startswith(x) for x, y in zip(first[:count], second[:count])
    )


def read_workbook(content: bytes) -> dict[str, Any]:
    """Company name, newest year and sales of a Screener export, or WorkbookError."""
    if len(content) > MAX_FILE_BYTES:
        raise WorkbookError("The file is larger than a Screener export can be")
    try:
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        try:
            rows = list(workbook["Data Sheet"].iter_rows(max_col=12, values_only=True))
        finally:
            workbook.close()
    except KeyError as exc:
        raise WorkbookError("This is not a Screener export: it has no 'Data Sheet'") from exc
    except (OSError, ValueError, zipfile.BadZipFile, InvalidFileException) as exc:
        raise WorkbookError("The file is not an Excel file that can be read") from exc
    name = str(rows[0][1] or "").strip() if rows and len(rows[0]) > 1 else ""
    sales = next((row for row in rows if str(row[0] or "").strip() == "Sales"), None)
    years = next((row for row in rows if str(row[0] or "").strip() == "Report Date"), None)
    if not name:
        raise WorkbookError("The file contains no company name")
    if not sales or not any(isinstance(value, (int, float)) for value in sales[1:]):
        raise WorkbookError("The file contains no sales figures")
    dated = [value for value in (years or [])[1:] if hasattr(value, "year")]
    return {"company": name, "latest_year": max(dated).year if dated else None}


def check(stock: Stock, content: bytes) -> dict[str, Any]:
    """Company name and newest year of an export of this stock, or WorkbookError."""
    found = read_workbook(content)
    if not same_company(found["company"], stock.name):
        raise WorkbookError(
            f"This file is of {found['company'].title()}, not of {stock.name.title()}"
        )
    return found
