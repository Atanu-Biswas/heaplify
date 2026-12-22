from __future__ import annotations

import csv
import io
import json
import re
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
    generate_shareholding_pattern_link,
    parse_nse_timestamp,
)
from .facts import build_facts, compute_changes
from .summarizer import ShareholdingSummarizer
from .xbrl_parser import PROMOTERS, ShareholdingXMLError, parse_shareholding_xml

# How far before from_date to look for the filing the oldest row is compared with.
PREVIOUS_FILING_LOOKBACK = timedelta(days=400)


class ShareholdingPatternCSVError(RuntimeError):
    pass


class NoShareholdingFilingsError(ShareholdingPatternCSVError, NoFilingsError):
    """NSE answered, but lists no filing for the symbol and date range."""


class ShareholdingPatternDataHandler:
    """Collect and summarize the shareholding-pattern filings of one NSE symbol.

    Each CSV row is one filing; its ACTION column links to the XBRL XML.
    handle() saves to the database from settings. Pass store=None to not save.
    """

    SOURCE_CODE = "nse/shareholding_pattern"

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
            / "nse_shareholding_pattern"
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
        self.summarizer = ShareholdingSummarizer(llm_instance)

    def _download_csv(self, url: str, destination: Path) -> bytes:
        try:
            response = self.session.get(url, timeout=self.timeout)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise ShareholdingPatternCSVError(
                f"Failed to download shareholding-pattern CSV: {exc}"
            ) from exc
        if not response.content:
            raise ShareholdingPatternCSVError(
                "Shareholding-pattern CSV download returned empty content"
            )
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
        if not {"COMPANY", "AS ON DATE", "ACTION"} <= {
            re.sub(r"\s+", " ", name).strip() for name in reader.fieldnames or []
        }:
            raise ShareholdingPatternCSVError(
                "Response is not a shareholding-pattern CSV"
            )
        if not rows:
            raise NoShareholdingFilingsError(
                "No shareholding-pattern filings found for this symbol and date range"
            )
        return rows

    def download_filings(
        self,
        symbol: str,
        from_date: date | datetime | str,
        to_date: date | datetime | str,
        output_dir: Path | None = None,
    ) -> dict:
        """Download the CSV; dates filter on when the filing was submitted."""
        normalized_symbol = NSELinkUtility.normalize_symbol(symbol)
        start, end = NSELinkUtility.normalize_date_range(from_date, to_date)
        csv_url = generate_shareholding_pattern_link(normalized_symbol, start, end)
        safe_symbol = re.sub(r"[^A-Za-z0-9._-]+", "_", normalized_symbol)
        directory = output_dir or self.output_dir / safe_symbol / f"{start}_{end}"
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
    def _as_on_date(row: dict[str, str]) -> date | None:
        try:
            return datetime.strptime(row.get("AS ON DATE", ""), "%d-%b-%Y").date()
        except ValueError:
            return None

    def _to_filing(
        self, row: dict[str, str], previous_row: dict[str, str] | None
    ) -> Filing:
        as_on = self._as_on_date(row)
        return Filing(
            key=as_on.isoformat() if as_on else row.get("AS ON DATE") or "unknown",
            metadata=row,
            # The summary also depends on the filing it is compared with.
            fingerprint=fingerprint(
                [row, previous_row.get("ACTION") if previous_row else None]
            ),
            record_date=as_on,
            published_at=parse_nse_timestamp(
                row.get("EXCHANGE DISSEMINATION TIME", ""),
                row.get("BROADCAST DATE/TIME", ""),
            ),
        )

    def _find_previous(
        self,
        row: dict[str, str],
        candidates: list[dict[str, str]],
    ) -> dict[str, str] | None:
        """Return the latest filing for an earlier holding date than row's."""
        current = self._as_on_date(row)
        if current is None:
            return None
        earlier = [
            candidate
            for candidate in candidates
            if (as_on := self._as_on_date(candidate)) and as_on < current
        ]
        # NSE lists the newest submission first; max() keeps the first on a tie.
        return max(earlier, key=self._as_on_date, default=None)

    def _load_xml(self, row: dict[str, str], directory: Path) -> dict:
        """Download and parse one filing; a failure is recorded, not raised."""
        url = row.get("ACTION", "")
        result = {"url": url, "download_path": None, "parsed": None, "error": None}
        if not url.startswith(("http://", "https://")):
            result["error"] = f"XML link is missing or invalid: {url!r}"
            return result
        path = directory / re.sub(r"[^A-Za-z0-9._-]+", "_", url.rsplit("/", 1)[-1])
        try:
            response = self.session.get(url, timeout=self.timeout)
            response.raise_for_status()
            directory.mkdir(parents=True, exist_ok=True)
            path.write_bytes(response.content)
            result["download_path"] = str(path)
            result["parsed"] = parse_shareholding_xml(response.content)
        except (requests.RequestException, ShareholdingXMLError) as exc:
            result["error"] = f"Could not read the XML filing: {exc}"
        return result

    @staticmethod
    def _check_against_csv(row: dict[str, str], parsed: dict) -> list[str]:
        """Compare the promoter % NSE shows in the CSV with the parsed XML."""
        try:
            expected = float(row["PROMOTER & PROMOTER GROUP (A)"])
        except (KeyError, ValueError):
            return []
        actual = parsed["categories"].get(PROMOTERS, {}).get("percent", 0.0)
        if abs(expected - actual) <= 0.02:
            return []
        return [f"Promoter holding is {expected}% in the CSV but {actual:.2f}% in the XML"]

    def handle(
        self,
        symbol: str,
        from_date: date | datetime | str,
        to_date: date | datetime | str,
    ) -> dict:
        """Download every filing in the date range and summarize each one."""
        result = self.download_filings(symbol, from_date, to_date)
        rows = result.pop("rows")
        run_dir = Path(result["csv_path"]).parent

        # The oldest row needs a filing from before the requested range.
        start, _ = NSELinkUtility.normalize_date(from_date)
        try:
            earlier_rows = self.download_filings(
                symbol,
                start - PREVIOUS_FILING_LOOKBACK,
                start - timedelta(days=1),
                output_dir=run_dir / "previous",
            )["rows"]
        except NoShareholdingFilingsError:
            earlier_rows = []  # For example a newly listed company.

        filings: dict[str, dict] = {}

        def load(row: dict[str, str]) -> dict:
            url = row.get("ACTION", "")
            if url not in filings:
                filings[url] = self._load_xml(row, run_dir / "xml")
            return filings[url]

        previous_rows = [
            self._find_previous(row, rows + earlier_rows) for row in rows
        ]

        def process(position: int) -> dict:
            row, previous_row = rows[position], previous_rows[position]
            xml = load(row)
            entry = {
                "csv_row": row,
                "xml": {key: xml[key] for key in ("url", "download_path", "error")},
                "holding": xml["parsed"],
                "compared_with": None,
                "changes": None,
                "warnings": [],
                "facts": None,
                "incomplete": False,
            }
            if xml["parsed"] is None:
                entry["llm_summary"] = self.summarizer.failed("error", xml["error"])
                return entry

            entry["warnings"] = self._check_against_csv(row, xml["parsed"])
            previous = None
            if previous_row is not None:
                previous_xml = load(previous_row)
                previous = previous_xml["parsed"]
                if previous is None:
                    entry["incomplete"] = True
                    entry["warnings"].append(
                        "No comparison: the previous filing could not be read. "
                        f"{previous_xml['error']}"
                    )
                else:
                    entry["compared_with"] = previous_row["AS ON DATE"]
            entry["changes"] = compute_changes(xml["parsed"], previous)
            entry["facts"] = build_facts(
                xml["parsed"], previous, entry["changes"], entry["compared_with"]
            )
            holder_names = [
                holder["name"]
                for parsed in (xml["parsed"], previous)
                if parsed is not None
                for holder in parsed["holders"]
            ]
            entry["llm_summary"] = self.summarizer.summarize(
                row, entry["facts"], holder_names=holder_names
            )
            return entry

        output_rows, result["sync"] = sync_filings(
            self.store,
            self.SOURCE_CODE,
            result["symbol"],
            [self._to_filing(*pair) for pair in zip(rows, previous_rows)],
            process,
            from_date=start,
            to_date=NSELinkUtility.normalize_date(to_date)[0],
        )
        result["rows"] = output_rows
        json_path = Path(result["csv_path"]).with_suffix(".json")
        json_text = json.dumps(result, ensure_ascii=False, indent=1)
        json_path.write_text(json_text, encoding="utf-8")
        yaml_path = json_path.with_suffix(".yaml")
        yaml_path.write_text(
            # Reload so YAML does not write anchors for objects shared between rows.
            yaml.safe_dump(
                json.loads(json_text),
                allow_unicode=True,
                sort_keys=False,
                width=4096,
            ),
            encoding="utf-8",
        )
        result["json_path"] = str(json_path)
        result["yaml_path"] = str(yaml_path)
        return result
