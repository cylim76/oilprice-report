from __future__ import annotations

import csv
import io
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser

from ..http_client import HttpClient
from ..models import DailyPrice, FetchResult


PAGE_URL = "https://www.opinet.co.kr/glopcoilSelect.do"
CSV_URL = "https://www.opinet.co.kr/glopcoil_csv.do"
SOURCE_CODE = "OPINET_DUBAI_SPOT"


def decode_opinet_csv(raw: bytes) -> tuple[str, str]:
    errors: list[str] = []
    for encoding in ("utf-8-sig", "cp949", "euc-kr"):
        try:
            return raw.decode(encoding, errors="strict"), encoding
        except UnicodeDecodeError as exc:
            errors.append(f"{encoding}:{exc.start}")
    raise ValueError(f"Opinet CSV encoding is unsupported ({', '.join(errors)})")


def _parse_date(value: str, requested_year: int) -> date:
    text = value.strip()
    match = re.fullmatch(r"(?:(\d{2,4})\s*년\s*)?(\d{1,2})\s*월\s*(\d{1,2})\s*일", text)
    if match:
        raw_year, month, day = match.groups()
        if not raw_year:
            year = requested_year
        elif len(raw_year) == 2:
            century = requested_year - (requested_year % 100)
            year = century + int(raw_year)
            if abs(year - requested_year) > 50:
                year += -100 if year > requested_year else 100
        else:
            year = int(raw_year)
        return date(year, int(month), int(day))
    normalized = text.replace(".", "-").replace("/", "-").strip("-")
    parts = normalized.split("-")
    if len(parts) == 3:
        year = int(parts[0])
        if year < 100:
            year = requested_year - (requested_year % 100) + year
        return date(year, int(parts[1]), int(parts[2]))
    raise ValueError(f"Unsupported Opinet date: {value}")


def _parse_decimal(value: str) -> Decimal | None:
    text = str(value or "").strip()
    if not text or text.upper() in {"-", "NA", "N/A", "NULL"}:
        return None
    try:
        return Decimal(text.replace(",", "")).quantize(Decimal("0.0001"))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid Opinet Dubai value: {value}") from exc


def parse_opinet_csv(raw: bytes, start: date, end: date) -> list[DailyPrice]:
    text, _encoding = decode_opinet_csv(raw)
    if "<html" in text[:1000].lower() or "<!doctype" in text[:1000].lower():
        raise ValueError("Opinet CSV endpoint returned HTML")
    reader = csv.DictReader(io.StringIO(text))
    headers = [str(name or "").strip() for name in (reader.fieldnames or [])]
    if "기간" not in headers or "Dubai" not in headers:
        raise ValueError(f"Opinet CSV required headers are missing: {headers}")
    records: dict[date, DailyPrice] = {}
    for raw_row in reader:
        day = _parse_date(str(raw_row.get("기간") or ""), start.year)
        if not start <= day <= end:
            raise ValueError(f"Opinet date {day} is outside requested range {start}..{end}")
        value = _parse_decimal(str(raw_row.get("Dubai") or ""))
        if value is not None:
            records[day] = DailyPrice(day, "DUBAI", value, SOURCE_CODE)
    return [records[key] for key in sorted(records)]


class _UsdTableParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_table = False
        self.target_table = False
        self.in_cell = False
        self.cell_parts: list[str] = []
        self.current_row: list[str] = []
        self.rows: list[list[str]] = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "table":
            self.in_table = True
            self.target_table = False
            self.current_row = []
            self._table_rows: list[list[str]] = []
            return
        if tag == "tbody" and attributes.get("id") == "tbody2":
            self.target_table = True
            return
        if not self.in_table:
            return
        if tag == "tr":
            self.current_row = []
        elif tag in {"td", "th"}:
            self.in_cell = True
            self.cell_parts = []

    def handle_endtag(self, tag):
        if not self.in_table:
            return
        if tag in {"td", "th"} and self.in_cell:
            self.current_row.append("".join(self.cell_parts).strip())
            self.in_cell = False
        elif tag == "tr" and self.current_row:
            self._table_rows.append(self.current_row)
        elif tag == "table":
            if self.target_table:
                self.rows = list(self._table_rows)
            self.in_table = False

    def handle_data(self, data):
        if self.in_table and self.in_cell:
            self.cell_parts.append(data)


def parse_opinet_html(raw: bytes, start: date, end: date) -> list[DailyPrice]:
    text = None
    for encoding in ("utf-8", "cp949", "euc-kr"):
        try:
            text = raw.decode(encoding, errors="strict")
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("Opinet HTML encoding is unsupported")
    if "tbody2" not in text or ("달러" not in text and "$/" not in text and "USD" not in text.upper()):
        raise ValueError("Opinet USD table or unit marker is missing")
    parser = _UsdTableParser()
    parser.feed(text)
    if not parser.rows:
        raise ValueError("Opinet USD table has no rows")
    header_index = None
    date_index = None
    dubai_index = None
    for index, row in enumerate(parser.rows):
        normalized = [cell.strip() for cell in row]
        if "Dubai" in normalized and ("기간" in normalized or "일자" in normalized):
            header_index = index
            dubai_index = normalized.index("Dubai")
            date_index = normalized.index("기간") if "기간" in normalized else normalized.index("일자")
            break
    if header_index is None or date_index is None or dubai_index is None:
        raise ValueError("Opinet HTML headers could not be located")
    records: dict[date, DailyPrice] = {}
    for row in parser.rows[header_index + 1 :]:
        if len(row) <= max(date_index, dubai_index):
            continue
        day = _parse_date(row[date_index], start.year)
        if not start <= day <= end:
            raise ValueError(f"Opinet HTML date {day} is outside requested range")
        value = _parse_decimal(row[dubai_index])
        if value is not None:
            records[day] = DailyPrice(day, "DUBAI", value, SOURCE_CODE)
    return [records[key] for key in sorted(records)]


def _form_fields(start: date, end: date) -> list[tuple[str, str]]:
    return [
        ("TERM", "D"),
        ("STA_Y", f"{start.year:04d}"),
        ("STA_M", f"{start.month:02d}"),
        ("STA_D", f"{start.day:02d}"),
        ("STA_W", ""),
        ("END_Y", f"{end.year:04d}"),
        ("END_M", f"{end.month:02d}"),
        ("END_D", f"{end.day:02d}"),
        ("END_W", ""),
        ("STDDATE", start.strftime("%Y%m%d")),
        ("ENDDATE", end.strftime("%Y%m%d")),
        ("OILSRTCD1", "001"),
        ("OILSRTCD2", "002"),
        ("OILSRTCD3", "003"),
        ("OILSRTCD", "001"),
        ("OILSRTCD", "002"),
        ("OILSRTCD", "003"),
        ("SEL_DIV", "div_dar"),
    ]


class OpinetSource:
    source_code = "OPINET_DUBAI"

    def __init__(self, client: HttpClient | None = None):
        self.client = client or HttpClient()
        self.last_raw_bytes = b""
        self.last_raw_extension = "csv"

    def fetch(self, start: date, end: date) -> FetchResult:
        page = self.client.get(PAGE_URL, headers={"Accept": "text/html"})
        if page.status != 200 or b"glopcoil" not in page.body.lower():
            raise ValueError("Opinet main form is unavailable or changed")
        fields = _form_fields(start, end)
        csv_response = self.client.post_form(
            CSV_URL,
            fields=fields,
            headers={"Referer": PAGE_URL, "Accept": "text/csv,*/*"},
        )
        self.last_raw_bytes = csv_response.body
        self.last_raw_extension = "csv"
        try:
            records = parse_opinet_csv(csv_response.body, start, end)
            raw_bytes = csv_response.body
            extension = "csv"
        except ValueError as csv_error:
            html_response = self.client.post_form(
                PAGE_URL,
                fields=fields,
                headers={"Referer": PAGE_URL, "Accept": "text/html"},
            )
            self.last_raw_bytes = html_response.body
            self.last_raw_extension = "html"
            try:
                records = parse_opinet_html(html_response.body, start, end)
            except ValueError as html_error:
                raise ValueError(f"Opinet CSV failed ({csv_error}); HTML fallback failed ({html_error})") from html_error
            raw_bytes = html_response.body
            extension = "html"
        return FetchResult(
            source_code=self.source_code,
            records=tuple(records),
            raw_bytes=raw_bytes,
            raw_extension=extension,
        )
