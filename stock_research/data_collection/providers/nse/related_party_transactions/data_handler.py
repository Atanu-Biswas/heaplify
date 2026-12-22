from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Callable
from datetime import date, datetime, timedelta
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
    generate_related_party_transactions_link,
    parse_nse_timestamp,
)
from .facts import build_facts, half_year_revenue
from .summarizer import RelatedPartySummarizer
from .xbrl_parser import (
    RelatedPartyFileError,
    parse_related_party_page,
    parse_related_party_xml,
)

# Part of the fingerprint. Raise it after changing the facts, the checks or the prompt:
# the next refresh then replaces the stored summaries with new versions.
PROCESSING_VERSION = 1

_COLUMNS = {"SYMBOL", "QUARTER END DATE", "CONSOLIDATED / STANDALONE", "XBRL"}
# Far enough back to find the filing of one year earlier.
_LOOK_BACK = timedelta(days=550)


class RelatedPartyCSVError(RuntimeError):
    pass


class NoRelatedPartyFilingsError(RelatedPartyCSVError, NoFilingsError):
    """NSE answered, but lists no financial results in this format."""


class RelatedPartyTransactionsDataHandler:
    """Collect and summarize the half-yearly related-party transactions of one symbol.

    The CSV lists the quarterly financial results. Useful in it are the standalone rows:
    their XML (XBRL) contains every related-party transaction, but only at the end of a
    half-year. The other quarters are left out of the result. Consolidated rows never
    have them. The DETAILS link is a web page with the same data; it is used only when
    the XML is missing at NSE.

    Each result row is one half-year, taken from its latest submission.
    handle() saves to the database from settings. Pass store=None to not save.
    """

    SOURCE_CODE = "nse/related_party_transactions"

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
            / "nse_related_party_transactions"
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
        self.summarizer = RelatedPartySummarizer(llm_instance)

    def _download_csv(self, url: str, destination: Path) -> bytes:
        try:
            response = self.session.get(url, timeout=self.timeout)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise RelatedPartyCSVError(
                f"Failed to download financial-results CSV: {exc}"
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
            raise RelatedPartyCSVError(
                "Response is not a financial-results CSV"
            )
        if not rows:
            raise NoRelatedPartyFilingsError(
                "No financial results found for this symbol and date range"
            )
        return rows

    def download_filings(
        self,
        symbol: str,
        from_date: date | datetime | str,
        to_date: date | datetime | str,
    ) -> dict:
        """Download the CSV; dates filter on when the results were submitted."""
        normalized_symbol = NSELinkUtility.normalize_symbol(symbol)
        start, end = NSELinkUtility.normalize_date_range(from_date, to_date)
        csv_url = generate_related_party_transactions_link(normalized_symbol, start, end)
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

    def _earlier_rows(self, symbol: str, from_date: date, run_dir: Path) -> list[dict[str, str]]:
        """Rows submitted before the date range, needed to compare with a year earlier."""
        start, end = from_date - _LOOK_BACK, from_date - timedelta(days=1)
        url = generate_related_party_transactions_link(symbol, start, end)
        try:
            return self._parse_csv(self._download_csv(url, run_dir / "earlier_filings.csv"))
        except NoRelatedPartyFilingsError:
            return []

    @staticmethod
    def _submitted_at(row: dict[str, str]) -> datetime | None:
        return parse_nse_timestamp(
            row.get("EXCHANGE DISSEMINATION TIME", ""),
            row.get("REVISED DATE/TIME", ""),
            row.get("BROADCAST DATE/TIME", ""),
        )

    @classmethod
    def _by_quarter(cls, rows: list[dict[str, str]]) -> dict[date, list[dict[str, str]]]:
        """Standalone rows of every quarter, latest submission first."""
        quarters: dict[date, list[dict[str, str]]] = {}
        for row in rows:
            ended = parse_nse_timestamp(row["QUARTER END DATE"])
            if ended is None or row["CONSOLIDATED / STANDALONE"].casefold() != "standalone":
                continue
            submissions = quarters.setdefault(ended.date(), [])
            if row not in submissions:
                submissions.append(row)
        for submissions in quarters.values():
            submissions.sort(
                key=lambda row: submitted.timestamp()
                if (submitted := cls._submitted_at(row)) else 0.0,
                reverse=True,
            )
        return quarters

    @staticmethod
    def _nearby(quarters: dict, quarter_end: date, days: int) -> list[dict[str, str]]:
        """Submissions for the quarter that ended about this many days earlier."""
        for other, submissions in quarters.items():
            if abs((quarter_end - other).days - days) <= 5:
                return submissions
        return []

    def _to_filing(self, quarters: dict, quarter_end: date) -> Filing:
        submissions = quarters[quarter_end]
        used_for_comparison = [
            row["XBRL"]
            for days in (365, 91)
            for row in self._nearby(quarters, quarter_end, days)
        ]
        return Filing(
            key=quarter_end.isoformat(),
            metadata=submissions[0],
            fingerprint=fingerprint([submissions, used_for_comparison, PROCESSING_VERSION]),
            record_date=quarter_end,
            published_at=self._submitted_at(submissions[0]),
        )

    def _read(self, url: str, directory: Path, parse: Callable[[bytes], dict]) -> dict:
        """Download and read one file; a failure is recorded, not raised."""
        result = {"url": url, "download_path": None, "error": None, "parsed": None,
                  "retry": False}
        name = url.rsplit("/", 1)[-1]
        if not url.startswith(("http://", "https://")) or name in ("", "null", "-"):
            result["error"] = "NSE lists no file"
            return result
        try:
            response = self.session.get(url, timeout=self.timeout)
            response.raise_for_status()
        except requests.RequestException as exc:
            result["error"] = f"Could not download the file: {exc}"
            # NSE never had some of the files; only other failures can be temporary.
            result["retry"] = getattr(exc.response, "status_code", None) != 404
            return result
        path = directory / re.sub(r"[^A-Za-z0-9._-]+", "_", name)
        directory.mkdir(parents=True, exist_ok=True)
        path.write_bytes(response.content)
        result["download_path"] = str(path)
        try:
            result["parsed"] = parse(response.content)
        except RelatedPartyFileError as exc:
            result["error"] = str(exc)
        return result

    def _load(self, row: dict[str, str], directory: Path, cache: dict[str, dict]) -> dict:
        """Read the XML of a submission, or its web page if NSE does not have the XML."""
        key = row["XBRL"] + row.get("DETAILS", "")
        if key not in cache:
            file = self._read(row["XBRL"], directory, parse_related_party_xml)
            if file["error"]:
                page = self._read(row.get("DETAILS", ""), directory, parse_related_party_page)
                if page["error"]:
                    file["error"] += f"; web page {page['url']}: {page['error']}"
                    file["retry"] |= page["retry"]
                else:
                    file = page
            cache[key] = file
        return cache[key]

    def _latest_with_section(
        self, submissions: list[dict[str, str]], directory: Path, cache: dict[str, dict]
    ) -> tuple[dict[str, str] | None, dict | None, list[dict]]:
        """The latest submission with related-party data, and later ones that failed."""
        failed = []
        for row in submissions:
            file = self._load(row, directory, cache)
            if file["error"]:
                failed.append(file)
            elif file["parsed"]["transactions"] or file["parsed"]["entered_into_transactions"]:
                return row, file, failed
        return None, None, failed

    def _process(
        self, quarters: dict, quarter_end: date, run_dir: Path, cache: dict[str, dict]
    ) -> dict | None:
        """Return the output of one half-year, or None for a quarter without the data."""
        directory = run_dir / "filings"
        submissions = quarters[quarter_end]
        row, file, failed = self._latest_with_section(submissions, directory, cache)
        if file is None and not failed:
            return None
        entry = {
            "quarter_end": quarter_end.isoformat(),
            "csv_row": row or submissions[0],
            "file": {
                key: value
                for key, value in (
                    file or self._load(submissions[0], directory, cache)
                ).items()
                if key not in ("parsed", "retry")
            },
            "warnings": [],
            "facts": None,
            "must_mention": [],
            "transactions": [],
        }
        if file is None:
            entry["llm_summary"] = self.summarizer.failed(
                "error", "Could not read the filing: "
                + "; ".join(f"{item['url']}: {item['error']}" for item in failed)
            )
            return entry
        if row is not submissions[0]:
            entry["warnings"].append(
                "The latest submission has no readable related-party data; an earlier one "
                "for the same quarter was used"
            )
        # After a temporary failure the next refresh tries again.
        entry["incomplete"] = any(item["retry"] for item in failed)

        parsed = file["parsed"]
        entry["transactions"] = parsed["transactions"]
        company = row.get("COMPANY NAME") or parsed["company"] or row["SYMBOL"]
        if not parsed["transactions"]:
            line = (
                f"{company} reported no related-party transactions for the six months "
                f"ended {quarter_end.isoformat()}."
            )
            entry["llm_summary"] = {
                **self.summarizer.failed("completed", ""),
                "reason": None, "summary": line, "summary_lines": [line],
                "summary_line_count": 1,
            }
            return entry

        _, year_ago, year_ago_failed = self._latest_with_section(
            self._nearby(quarters, quarter_end, 365), directory, cache
        )
        if year_ago is None and year_ago_failed:
            entry["warnings"].append("The filing of one year earlier could not be read")
            entry["incomplete"] |= any(item["retry"] for item in year_ago_failed)
        revenue = half_year_revenue(parsed, quarter_end, None)
        if not revenue:
            for other in self._nearby(quarters, quarter_end, 91):
                quarter = self._load(other, directory, cache)["parsed"]
                revenue = quarter and half_year_revenue(parsed, quarter_end, quarter)
                if revenue:
                    break
        entry["facts"], warnings, entry["must_mention"], parties = build_facts(
            parsed, company, quarter_end, revenue, year_ago and year_ago["parsed"]
        )
        entry["warnings"] += warnings
        entry["llm_summary"] = self.summarizer.summarize(
            row, entry["facts"], must_mention=entry["must_mention"], parties=parties
        )
        return entry

    def handle(
        self,
        symbol: str,
        from_date: date | datetime | str,
        to_date: date | datetime | str,
    ) -> dict:
        """Summarize every half-year whose results were submitted in the date range."""
        result = self.download_filings(symbol, from_date, to_date)
        rows = result.pop("rows")
        run_dir = Path(result["csv_path"]).parent
        start = NSELinkUtility.normalize_date(from_date)[0]
        selected = sorted(self._by_quarter(rows), reverse=True)
        quarters = self._by_quarter(
            rows + self._earlier_rows(result["symbol"], start, run_dir)
        )
        cache: dict[str, dict] = {}
        result["rows"], result["sync"] = sync_filings(
            self.store,
            self.SOURCE_CODE,
            result["symbol"],
            [self._to_filing(quarters, quarter_end) for quarter_end in selected],
            lambda index: self._process(quarters, selected[index], run_dir, cache),
            from_date=start,
            to_date=NSELinkUtility.normalize_date(to_date)[0],
        )
        json_path = Path(result["csv_path"]).with_suffix(".json")
        json_path.write_text(
            json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        yaml_path = json_path.with_suffix(".yaml")
        # The full list of transactions is only in the JSON; it would make the YAML
        # unreadable.
        readable = {
            **result,
            "rows": [
                {key: value for key, value in row.items() if key != "transactions"}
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
