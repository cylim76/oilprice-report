from __future__ import annotations

import json
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from html import unescape

from ..http_client import HttpClient
from ..models import DailyPrice, FetchResult


EIA_URL = "https://api.eia.gov/v2/petroleum/pri/spt/data/"
EIA_RELEASE_PAGE_URL = "https://www.eia.gov/dnav/pet/pet_pri_spt_s1_d.htm"
SERIES_MAP = {
    "RBRTE": ("BRENT", "EIA_RBRTE_D"),
    "RWTC": ("WTI", "EIA_RWTC_D"),
}
ALLOWED_UNITS = {"$/BBL", "$PERBBL", "USD/BBL", "USD/BBL."}


def _unit_key(value: object) -> str:
    return str(value or "").replace("\\", "").replace(" ", "").upper()


def _redact_api_key(value):
    if isinstance(value, dict):
        return {
            key: ("***REDACTED***" if str(key).lower() == "api_key" else _redact_api_key(item))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_api_key(item) for item in value]
    return value


def parse_eia_release_date(raw: bytes) -> date:
    text = raw.decode("utf-8", errors="replace")
    visible_text = unescape(re.sub(r"<[^>]+>", " ", text))
    normalized = " ".join(visible_text.split())
    match = re.search(r"(?:^|\s)Release Date:\s*(\d{1,2}/\d{1,2}/\d{4})(?:\s|$)", normalized)
    if not match:
        raise ValueError("EIA website release date is missing")
    return datetime.strptime(match.group(1), "%m/%d/%Y").date()


def parse_eia_payload(payload: dict, start: date, end: date) -> tuple[list[DailyPrice], int]:
    if payload.get("error"):
        raise ValueError(f"EIA error: {payload['error']}")
    response = payload.get("response")
    if not isinstance(response, dict):
        raise ValueError("EIA response object is missing")
    frequency = str(response.get("frequency") or "").lower()
    if frequency and frequency != "daily":
        raise ValueError(f"Unexpected EIA frequency: {frequency}")
    if response.get("warnings"):
        raise ValueError(f"EIA response contains warnings: {response['warnings']}")
    raw_rows = response.get("data")
    if not isinstance(raw_rows, list):
        raise ValueError("EIA response.data is missing")
    records: list[DailyPrice] = []
    seen: set[tuple[date, str]] = set()
    for raw in raw_rows:
        if not isinstance(raw, dict):
            raise ValueError("EIA row is not an object")
        series = str(raw.get("series") or "").strip().upper()
        if series not in SERIES_MAP:
            raise ValueError(f"Unexpected EIA series: {series or '<blank>'}")
        period = date.fromisoformat(str(raw.get("period") or ""))
        if not start <= period <= end:
            raise ValueError(f"EIA date {period} is outside requested range {start}..{end}")
        unit = _unit_key(raw.get("units") or raw.get("unit"))
        if unit not in ALLOWED_UNITS:
            raise ValueError(f"Unexpected EIA unit: {raw.get('units') or raw.get('unit')}")
        process = str(raw.get("process") or "").strip().upper()
        if process and process != "PF4":
            raise ValueError(f"Unexpected EIA process: {process}")
        try:
            value = Decimal(str(raw.get("value"))).quantize(Decimal("0.0001"))
        except (InvalidOperation, TypeError) as exc:
            raise ValueError(f"Invalid EIA value: {raw.get('value')}") from exc
        benchmark, source_code = SERIES_MAP[series]
        key = (period, benchmark)
        if key in seen:
            continue
        seen.add(key)
        records.append(DailyPrice(period, benchmark, value, source_code))
    total = int(response.get("total") or len(raw_rows))
    records.sort(key=lambda row: (row.price_date, row.benchmark))
    return records, total


class EiaSource:
    source_code = "EIA_SPOT"

    def __init__(self, api_key: str, client: HttpClient | None = None):
        self.api_key = api_key
        self.client = client or HttpClient()
        self.last_raw_bytes = b""
        self.last_raw_extension = "json"

    def fetch(self, start: date, end: date) -> FetchResult:
        if not self.api_key:
            raise ValueError("EIA_API_KEY is not configured")
        offset = 0
        length = 5000
        records: dict[tuple[date, str], DailyPrice] = {}
        raw_pages: list[dict] = []
        expected_total: int | None = None
        while expected_total is None or offset < expected_total:
            try:
                response = self.client.get(
                    EIA_URL,
                    params=[
                        ("api_key", self.api_key),
                        ("frequency", "daily"),
                        ("data[0]", "value"),
                        ("facets[series][]", "RBRTE"),
                        ("facets[series][]", "RWTC"),
                        ("start", start.isoformat()),
                        ("end", end.isoformat()),
                        ("sort[0][column]", "period"),
                        ("sort[0][direction]", "asc"),
                        ("sort[1][column]", "series"),
                        ("sort[1][direction]", "asc"),
                        ("offset", str(offset)),
                        ("length", str(length)),
                    ],
                    headers={"Accept": "application/json"},
                )
            except Exception as exc:
                raise RuntimeError(str(exc).replace(self.api_key, "***REDACTED***")) from exc
            if response.status != 200:
                raise ValueError(f"EIA returned HTTP {response.status}")
            try:
                payload = json.loads(response.body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError("EIA returned invalid JSON") from exc
            sanitized_payload = _redact_api_key(payload)
            self.last_raw_bytes = json.dumps(
                sanitized_payload, ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
            page_records, page_total = parse_eia_payload(payload, start, end)
            raw_pages.append(sanitized_payload)
            expected_total = page_total
            for row in page_records:
                records[(row.price_date, row.benchmark)] = row
            returned = len(payload.get("response", {}).get("data", []))
            if returned == 0:
                if offset < expected_total:
                    raise ValueError("EIA pagination ended before response.total")
                break
            offset += returned
        # The release page is auxiliary metadata, not the price source. EIA may
        # redirect or redesign that HTML page independently of the stable data
        # API, so a missing release marker must not discard valid price rows.
        release_date: date | None = None
        release_warning = ""
        try:
            release_response = self.client.get(
                EIA_RELEASE_PAGE_URL,
                headers={"Accept": "text/html"},
            )
            if release_response.status != 200:
                raise ValueError(f"EIA release page returned HTTP {release_response.status}")
            release_date = parse_eia_release_date(release_response.body)
        except Exception as exc:
            release_warning = str(exc).replace(self.api_key, "***REDACTED***")

        raw_payload = {
            "source": self.source_code,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "release_date": release_date.isoformat() if release_date else None,
            "release_page_url": EIA_RELEASE_PAGE_URL,
            "pages": raw_pages,
        }
        if release_warning:
            raw_payload["release_warning"] = release_warning
        raw = json.dumps(
            raw_payload,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        return FetchResult(
            source_code=self.source_code,
            records=tuple(sorted(records.values(), key=lambda row: (row.price_date, row.benchmark))),
            raw_bytes=raw,
            raw_extension="json",
            release_date=release_date,
        )
