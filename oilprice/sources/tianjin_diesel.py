from __future__ import annotations

import html
import re
import shutil
import subprocess
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from html.parser import HTMLParser
from urllib.parse import urljoin

from ..http_client import HttpClient, HttpRequestError, HttpResponse
from ..models import DieselFetchResult, DieselPriceEvent


SOURCE_CODE = "TJ_DIESEL_TJ_FG"
SOURCE_URL = "https://fzgg.tj.gov.cn/xxfb/tzggx/"
ARTICLE_TITLE = "天津市发展改革委关于调整我市成品油价格的公告"
NDRC_LIST_URL = "https://www.ndrc.gov.cn/xwdt/xwfb/"
NDRC_SOURCE_CODE = "TJ_DIESEL_NDRC_DERIVED"
DIESEL_TON_TO_LITRE = Decimal("0.000864")
BROWSER_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
    "Cache-Control": "no-cache",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0 Safari/537.36"
    ),
}
_STATUS_MARKER = b"\n__GERP_HTTP_STATUS__:"
_URL_MARKER = b"\n__GERP_EFFECTIVE_URL__:"


def _plain(value: str) -> str:
    return " ".join(html.unescape(value).split())


def _decimal(value: str, field: str) -> Decimal:
    match = re.search(r"[+-]?\d+(?:\.\d+)?", value.replace(",", ""))
    if not match:
        raise ValueError(f"Missing {field}: {value!r}")
    try:
        return Decimal(match.group(0)).quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid {field}: {value!r}") from exc


class _NoticeListingParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.article_urls: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag.lower() != "a":
            return
        values = dict(attrs)
        if _plain(values.get("title", "")) != ARTICLE_TITLE:
            return
        onclick = values.get("onclick", "")
        match = re.search(r"isDownLoad\s*\(\s*this\s*,\s*['\"]([^'\"]+)", onclick)
        candidate = match.group(1) if match else values.get("href", "")
        if candidate:
            self.article_urls.append(urljoin(SOURCE_URL, candidate))


class _OfficialNoticeParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.text: list[str] = []
        self.rows: list[list[str]] = []
        self.article_title = ""
        self.publication_date: date | None = None
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs) -> None:
        name = tag.lower()
        if name == "meta":
            values = {str(key).lower(): value for key, value in attrs}
            meta_name = str(values.get("name") or "").lower()
            content = _plain(values.get("content") or "")
            if meta_name == "articletitle":
                self.article_title = content
            elif meta_name == "pubdate":
                match = re.search(r"\d{4}/\d{1,2}/\d{1,2}", content)
                if match:
                    self.publication_date = date.fromisoformat(match.group(0).replace("/", "-"))
        elif name == "tr":
            self._row = []
        elif name in {"td", "th"} and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        name = tag.lower()
        if name in {"td", "th"} and self._cell is not None and self._row is not None:
            self._row.append(_plain("".join(self._cell)))
            self._cell = None
        elif name == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None
            self._cell = None

    def handle_data(self, data: str) -> None:
        self.text.append(data)
        if self._cell is not None:
            self._cell.append(data)


class _NdrcListingParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.article_urls: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag.lower() != "a":
            return
        values = dict(attrs)
        title = _plain(values.get("title", ""))
        href = values.get("href", "")
        if "成品油价格" in title and href:
            self.article_urls.append(urljoin(NDRC_LIST_URL, href))


class _TextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.text: list[str] = []

    def handle_data(self, data: str) -> None:
        self.text.append(data)


def parse_tianjin_diesel_listing(raw: bytes) -> str:
    return parse_tianjin_diesel_notice_urls(raw)[0]


def parse_tianjin_diesel_notice_urls(raw: bytes) -> list[str]:
    parser = _NoticeListingParser()
    parser.feed(raw.decode("utf-8-sig", errors="strict"))
    if not parser.article_urls:
        raise ValueError("Tianjin official oil-price notice was not found")
    return list(dict.fromkeys(parser.article_urls))


def parse_tianjin_diesel_html(raw: bytes) -> tuple[DieselPriceEvent, ...]:
    parser = _OfficialNoticeParser()
    parser.feed(raw.decode("utf-8-sig", errors="strict"))

    visible_text = _plain(" ".join(parser.text))
    effective_match = re.search(
        r"自\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*24\s*时起执行",
        visible_text,
    )
    if effective_match:
        announced_day = date(*(int(value) for value in effective_match.groups()))
    elif parser.article_title == ARTICLE_TITLE and parser.publication_date is not None:
        # The government CMS occasionally serves replacement characters in the
        # article body while keeping its metadata and numeric table intact.
        announced_day = parser.publication_date
    else:
        raise ValueError("Tianjin diesel effective date was not found")
    effective_date = announced_day + timedelta(days=1)

    diesel_row = None
    for row in parser.rows:
        label = re.sub(r"\s+", "", row[0]) if row else ""
        if ("0号柴油" in label and "负" not in label) or label.startswith("0"):
            diesel_row = row
            break
    if diesel_row is None:
        raise ValueError("Tianjin official No. 0 diesel row was not found")

    numeric_cells = [
        _decimal(cell, "diesel price")
        for cell in diesel_row[1:]
        if re.search(r"\d", cell)
    ]
    if len(numeric_cells) < 2:
        raise ValueError(f"Tianjin official diesel row is incomplete: {diesel_row!r}")
    price_cny_l = numeric_cells[1]
    if price_cny_l < Decimal("3.00") or price_cny_l > Decimal("15.00"):
        raise ValueError(f"Diesel price is outside the validation range: {price_cny_l}")
    return (DieselPriceEvent(effective_date, price_cny_l, None),)


def parse_ndrc_listing(raw: bytes) -> str:
    parser = _NdrcListingParser()
    parser.feed(raw.decode("utf-8-sig", errors="strict"))
    if not parser.article_urls:
        raise ValueError("NDRC oil-price announcement was not found")
    return parser.article_urls[0]


def parse_ndrc_diesel_adjustment(
    raw: bytes,
    *,
    baseline_date: date,
    baseline_price: Decimal,
) -> tuple[DieselPriceEvent, ...]:
    parser = _TextParser()
    parser.feed(raw.decode("utf-8-sig", errors="strict"))
    text = _plain(" ".join(parser.text))
    publication = re.search(r"(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", text)
    if not publication:
        raise ValueError("NDRC oil-price publication date was not found")
    publication_date = date(*(int(value) for value in publication.groups()))
    if "不作调整" in text:
        return ()

    adjustment = re.search(
        r"调控后实际\s*(上调|下调)\s*\d+\s*元\s*[、,，]\s*(\d+)\s*元",
        text,
    )
    if not adjustment:
        adjustment = re.search(
            r"汽、柴油[^。]{0,160}?每吨分别\s*(上调|下调|提高|降低)"
            r"\s*\d+\s*元\s*(?:和|及|、|,|，)\s*(\d+)\s*元",
            text,
        )
    if not adjustment:
        raise ValueError("NDRC diesel adjustment amount was not found")

    effective_match = re.search(r"自\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*24\s*时起", text)
    announced_day = (
        date(publication_date.year, int(effective_match.group(1)), int(effective_match.group(2)))
        if effective_match
        else publication_date
    )
    effective_date = announced_day + timedelta(days=1)
    if effective_date <= baseline_date:
        return ()

    direction = Decimal("-1") if adjustment.group(1) in {"下调", "降低"} else Decimal("1")
    change_cny_l = (
        direction * Decimal(adjustment.group(2)) * DIESEL_TON_TO_LITRE
    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    price_cny_l = (baseline_price + change_cny_l).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )
    if price_cny_l < Decimal("3.00") or price_cny_l > Decimal("15.00"):
        raise ValueError(f"Derived Tianjin diesel price is outside the validation range: {price_cny_l}")
    return (DieselPriceEvent(effective_date, price_cny_l, change_cny_l),)


def _native_curl_get(
    url: str,
    *,
    timeout: int,
    attempts: int,
    referer: str | None = None,
) -> HttpResponse:
    executable = shutil.which("curl.exe") or shutil.which("curl")
    if not executable:
        raise HttpRequestError("Native curl is unavailable for the Tianjin website fallback")
    command = [
        executable,
        "--silent",
        "--show-error",
        "--location",
        "--max-time",
        str(timeout),
        "--retry",
        str(max(0, attempts - 1)),
        "--user-agent",
        BROWSER_HEADERS["User-Agent"],
        "--header",
        f"Accept: {BROWSER_HEADERS['Accept']}",
        "--header",
        f"Accept-Language: {BROWSER_HEADERS['Accept-Language']}",
        "--write-out",
        "\n__GERP_HTTP_STATUS__:%{http_code}\n__GERP_EFFECTIVE_URL__:%{url_effective}",
    ]
    if referer:
        command.extend(("--referer", referer))
    command.append(url)
    completed = subprocess.run(command, capture_output=True, check=False)
    if completed.returncode:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise HttpRequestError(f"Native curl failed with exit code {completed.returncode}: {detail}")
    try:
        body, trailer = completed.stdout.rsplit(_STATUS_MARKER, 1)
        status_raw, effective_url = trailer.split(_URL_MARKER, 1)
        status = int(status_raw.strip())
    except (ValueError, TypeError) as exc:
        raise HttpRequestError("Native curl returned an invalid response trailer") from exc
    if status >= 400:
        message = body[:500].decode("utf-8", errors="replace")
        raise HttpRequestError(f"HTTP {status}: {message}")
    return HttpResponse(
        status=status,
        headers={},
        body=body,
        url=effective_url.decode("utf-8", errors="replace").strip() or url,
    )


def _get_official_page(client: HttpClient, url: str, *, referer: str | None = None) -> HttpResponse:
    headers = dict(BROWSER_HEADERS)
    if referer:
        headers["Referer"] = referer
    try:
        return client.get(url, headers=headers)
    except HttpRequestError as exc:
        if "HTTP 403:" not in str(exc):
            raise
        try:
            return _native_curl_get(
                url,
                timeout=client.timeout,
                attempts=client.attempts,
                referer=referer,
            )
        except HttpRequestError as fallback_exc:
            raise HttpRequestError(
                f"Tianjin website rejected Python and native curl requests: {fallback_exc}"
            ) from fallback_exc


class TianjinDieselSource:
    source_code = SOURCE_CODE
    source_url = SOURCE_URL

    def __init__(
        self,
        client: HttpClient | None = None,
        *,
        baseline_date: date | None = None,
        baseline_price: Decimal | None = None,
    ):
        self.client = client or HttpClient(attempts=2)
        self.baseline_date = baseline_date
        self.baseline_price = baseline_price
        self.last_raw_bytes = b""
        self.last_raw_extension = "html"
        self.source_url = SOURCE_URL

    def _fetch_tianjin(self) -> DieselFetchResult:
        listing_response = _get_official_page(self.client, SOURCE_URL)
        if listing_response.status != 200:
            raise ValueError(f"Tianjin official notice list returned HTTP {listing_response.status}")
        article_url = parse_tianjin_diesel_listing(listing_response.body)
        return self._fetch_notice(article_url)

    def _fetch_notice(self, article_url: str) -> DieselFetchResult:
        article_response = _get_official_page(
            self.client,
            article_url,
            referer=SOURCE_URL,
        )
        self.last_raw_bytes = article_response.body
        self.source_url = article_url
        if article_response.status != 200:
            raise ValueError(f"Tianjin official notice returned HTTP {article_response.status}")
        records = parse_tianjin_diesel_html(article_response.body)
        return DieselFetchResult(
            source_code=self.source_code,
            records=records,
            raw_bytes=article_response.body,
            raw_extension="html",
            http_status=article_response.status,
        )

    def fetch_history(self, dates: list[date]) -> dict[date, DieselPriceEvent]:
        if not dates:
            return {}
        notices: dict[date, str] = {}
        for page in range(10):
            url = SOURCE_URL if page == 0 else urljoin(SOURCE_URL, f"index_{page}.html")
            listing = _get_official_page(self.client, url)
            if listing.status != 200:
                raise ValueError(f"Tianjin notice archive returned HTTP {listing.status}")
            try:
                article_urls = parse_tianjin_diesel_notice_urls(listing.body)
            except ValueError:
                if page == 0:
                    raise
                continue
            for article_url in article_urls:
                match = re.fullmatch(re.escape(SOURCE_URL) + r"\d{6}/t(\d{8})_\d+\.html", article_url)
                if match:
                    publication = date.fromisoformat(match[1])
                    notices[publication] = article_url
            if notices and min(notices) < min(dates):
                break

        publications = sorted(notices)
        events: dict[date, DieselPriceEvent] = {}
        values: dict[date, DieselPriceEvent] = {}
        for day in sorted(set(dates), reverse=True):
            for publication in reversed(publications):
                if publication > day:
                    continue
                if publication not in events:
                    (events[publication],) = self._fetch_notice(notices[publication]).records
                event = events[publication]
                if event.effective_date <= day:
                    values[day] = event
                    break
        return values

    def _fetch_ndrc(self) -> DieselFetchResult:
        if self.baseline_date is None or self.baseline_price is None:
            raise ValueError("A previous Tianjin diesel price is required for the NDRC fallback")
        listing_response = self.client.get(NDRC_LIST_URL, headers=BROWSER_HEADERS)
        if listing_response.status != 200:
            raise ValueError(f"NDRC announcement list returned HTTP {listing_response.status}")
        article_url = parse_ndrc_listing(listing_response.body)
        article_response = self.client.get(
            article_url,
            headers={**BROWSER_HEADERS, "Referer": NDRC_LIST_URL},
        )
        self.last_raw_bytes = article_response.body
        self.source_url = article_url
        if article_response.status != 200:
            raise ValueError(f"NDRC oil-price announcement returned HTTP {article_response.status}")
        records = parse_ndrc_diesel_adjustment(
            article_response.body,
            baseline_date=self.baseline_date,
            baseline_price=self.baseline_price,
        )
        return DieselFetchResult(
            source_code=NDRC_SOURCE_CODE,
            records=records,
            raw_bytes=article_response.body,
            raw_extension="html",
            http_status=article_response.status,
        )

    def fetch(self, _start: date, _end: date) -> DieselFetchResult:
        try:
            return self._fetch_tianjin()
        except (HttpRequestError, ValueError) as tianjin_error:
            try:
                return self._fetch_ndrc()
            except (HttpRequestError, ValueError) as ndrc_error:
                raise ValueError(
                    f"Tianjin official source failed ({tianjin_error}); "
                    f"NDRC fallback failed ({ndrc_error})"
                ) from ndrc_error
