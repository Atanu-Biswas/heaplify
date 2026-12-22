from __future__ import annotations

import csv
import io
import json
import re
from datetime import date, datetime
from pathlib import Path

import requests
import yaml

from stock_research.data_collection.errors import NoFilingsError
from stock_research.database import (
    Filing,
    SourceStore,
    default_store,
    fingerprint,
    sync_filings,
)

from ..links import (
    NSELinkUtility,
    generate_business_responsibility_link,
    parse_nse_timestamp,
)
from .facts import build_facts
from .summarizer import BRSRSummarizer
from .xbrl_parser import BRSRXMLError, parse_brsr_xml

# Part of the fingerprint. Raise it after changing the facts, the checks or the prompt:
# the next refresh then replaces the stored summaries with new versions.
PROCESSING_VERSION = 1

_COLUMNS = {"SYMBOL", "FROM YEAR", "TO YEAR", "**XBRL"}


class BusinessResponsibilityCSVError(RuntimeError):
    pass


class NoBusinessResponsibilityFilingsError(
    BusinessResponsibilityCSVError, NoFilingsError
):
    """NSE answered, but lists no report; only the largest companies must file one."""


class BusinessResponsibilityDataHandler:
    """Collect and summarize the yearly sustainability reports (BRSR) of one NSE symbol.

    Each CSV row is one financial year, with a PDF (ATTACHMENT) and the same report as
    XBRL XML (**XBRL). The summary is written from the XML.
    handle() saves to the database from settings. Pass store=None to not save.
    """

    SOURCE_CODE = "nse/business_responsibility_and_sustainability"

    def __init__(
        self,
        timeout: int = 60,
        output_dir: str | Path | None = None,
        session: requests.Session | None = None,
        llm_instance: object | None = None,
        store: SourceStore | None | str = "default",
    ) -> None:
        self.store = default_store() if store == "default" else store
        self.timeout = timeout
        self.output_dir = (
            Path(output_dir)
            if output_dir is not None
            else Path(__file__).resolve().parents[5]
            / "virtual_filesystem"
            / "runs"
            / "nse_business_responsibility_and_sustainability"
        )
        self.session = session or requests.Session()
        self.session.headers.update({
            "Accept": "*/*",
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) "
                "AppleWebKit/537.36 Chrome/131 Safari/537.36"
            ),
            "Referer": "https://www.nseindia.com/",
        })
        self.summarizer = BRSRSummarizer(llm_instance)

    def _download_csv(self, url: str, destination: Path) -> bytes:
        try:
            response = self.session.get(url, timeout=self.timeout)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise BusinessResponsibilityCSVError(
                f"Failed to download business-responsibility CSV: {exc}"
            ) from exc
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(response.content)
        return response.content

    @staticmethod
    def _parse_csv(content: bytes) -> list[dict[str, str]]:
        reader = csv.DictReader(
            io.StringIO(content.decode("utf-8-sig", errors="replace"))
        )
        rows = [
            {
                re.sub(r"\s+", " ", key).strip(): str(value or "").strip()
                for key, value in row.items()
                if key is not None
            }
            for row in reader
        ]
        # NSE answers an unknown symbol with a header-only CSV, and may answer a
        # blocked request with an HTML page, so check for the expected columns.
        if not _COLUMNS <= {
            re.sub(r"\s+", " ", name).strip() for name in reader.fieldnames or []
        }:
            raise BusinessResponsibilityCSVError(
                "Response is not a business-responsibility CSV"
            )
        if not rows:
            raise NoBusinessResponsibilityFilingsError(
                "No business-responsibility reports found for this symbol and date range"
            )
        return rows

    def download_filings(
        self,
        symbol: str,
        from_date: date | datetime | str,
        to_date: date | datetime | str,
    ) -> dict:
        """Download the CSV; dates filter on when the report was submitted."""
        normalized_symbol = NSELinkUtility.normalize_symbol(symbol)
        start, end = NSELinkUtility.normalize_date_range(from_date, to_date)
        csv_url = generate_business_responsibility_link(normalized_symbol, start, end)
        safe_symbol = re.sub(r"[^A-Za-z0-9._-]+", "_", normalized_symbol)
        directory = self.output_dir / safe_symbol / f"{start}_{end}"
        csv_path = directory / f"{safe_symbol}_{start}_{end}.csv"
        rows = self._parse_csv(self._download_csv(csv_url, csv_path))
        return {
            "symbol": normalized_symbol,
            "from_date": start,
            "to_date": end,
            "csv_url": csv_url,
            "csv_path": str(csv_path),
            "row_count": len(rows),
            "rows": rows,
        }

    @staticmethod
    def _to_filing(row: dict[str, str]) -> Filing:
        from_year, to_year = row["FROM YEAR"], row["TO YEAR"]
        return Filing(
            key=f"{from_year}-{to_year[-2:]}",
            metadata=row,
            fingerprint=fingerprint([row, PROCESSING_VERSION]),
            # Only used to sort the years; the exact year end is in the XML.
            record_date=date(int(to_year), 3, 31) if re.fullmatch(r"\d{4}", to_year) else None,
            published_at=parse_nse_timestamp(
                row.get("LATEST REVISION DATE", ""),
                row.get("ORIGINAL SUBMISSION DATE", ""),
            ),
        )

    def _download_file(self, url: str, directory: Path) -> dict:
        """Download one attachment; a failure is recorded, not raised."""
        result = {"url": url, "download_path": None, "error": None}
        name = url.rsplit("/", 1)[-1]
        if not url.startswith(("http://", "https://")) or name in ("", "null", "-"):
            result["error"] = "NSE lists no file for this report"
            return result
        path = directory / re.sub(r"[^A-Za-z0-9._-]+", "_", name)
        try:
            # Streamed: the PDF can be a whole annual report of over 30 MB.
            with self.session.get(url, timeout=self.timeout, stream=True) as response:
                response.raise_for_status()
                directory.mkdir(parents=True, exist_ok=True)
                with path.open("wb") as file:
                    for chunk in response.iter_content(1 << 20):
                        file.write(chunk)
        except requests.RequestException as exc:
            path.unlink(missing_ok=True)
            result["error"] = f"Could not download the file: {exc}"
            return result
        result["download_path"] = str(path)
        return result

    def _process(self, row: dict[str, str], run_dir: Path) -> dict:
        xml = self._download_file(row["**XBRL"], run_dir / "xml")
        parsed = None
        if xml["download_path"]:
            try:
                parsed = parse_brsr_xml(Path(xml["download_path"]).read_bytes())
            except BRSRXMLError as exc:
                xml["error"] = str(exc)
        entry = {
            "csv_row": row,
            "xml": xml,
            # Kept for reading by people. Its failure does not affect the summary.
            "pdf": self._download_file(row.get("ATTACHMENT", ""), run_dir / "pdf"),
            "report": parsed,
            "warnings": [],
            "facts": None,
            "must_mention": [],
        }
        if parsed is None:
            entry["llm_summary"] = self.summarizer.failed(
                "error", f"Could not read the XML report: {xml['error']}"
            )
            return entry
        entry["facts"], entry["warnings"], entry["must_mention"] = build_facts(parsed)
        if parsed["year_end"][:4] != row["TO YEAR"]:
            entry["warnings"].append(
                f"The CSV says the year ends in {row['TO YEAR']}, "
                f"the XML says {parsed['year_end']}"
            )
        entry["llm_summary"] = self.summarizer.summarize(
            row, entry["facts"], must_mention=entry["must_mention"]
        )
        return entry

    def handle(
        self,
        symbol: str,
        from_date: date | datetime | str,
        to_date: date | datetime | str,
    ) -> dict:
        """Download every report submitted in the date range and summarize each one."""
        result = self.download_filings(symbol, from_date, to_date)
        rows = result.pop("rows")
        run_dir = Path(result["csv_path"]).parent
        result["rows"], result["sync"] = sync_filings(
            self.store,
            self.SOURCE_CODE,
            result["symbol"],
            [self._to_filing(row) for row in rows],
            lambda index: self._process(rows[index], run_dir),
            from_date=NSELinkUtility.normalize_date(from_date)[0],
            to_date=NSELinkUtility.normalize_date(to_date)[0],
        )
        json_path = Path(result["csv_path"]).with_suffix(".json")
        json_path.write_text(
            json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        yaml_path = json_path.with_suffix(".yaml")
        # The full report is only in the JSON; it would make the YAML unreadable.
        readable = {
            **result,
            "rows": [
                {key: value for key, value in row.items() if key != "report"}
                for row in result["rows"]
            ],
        }
        yaml_path.write_text(
            yaml.safe_dump(
                json.loads(json.dumps(readable, ensure_ascii=False)),
                allow_unicode=True,
                sort_keys=False,
                width=4096,
            ),
            encoding="utf-8",
        )
        result["json_path"] = str(json_path)
        result["yaml_path"] = str(yaml_path)
        return result
