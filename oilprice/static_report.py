from __future__ import annotations

import argparse
import os
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from html import unescape
from pathlib import Path
from zoneinfo import ZoneInfo

from .http_client import HttpClient, HttpRequestError
from .models import BENCHMARK_COLUMNS, DailyPrice, DieselPriceEvent
from .report import (
    EMAIL_HISTORY_WEEKS,
    build_html_body,
    common_daily_rows,
    diesel_report_dates,
    diesel_rows_from_values,
    match_prior_weeks,
)
from .sources import EiaSource, OpinetSource, TianjinDieselSource
from .sources.eia import SERIES_MAP, parse_eia_release_date


EIA_HISTORY_URL = "https://www.eia.gov/dnav/pet/hist/{series}D.htm"
TIANJIN_HISTORY_URL = "https://9662.net/tianjin/n0.html"
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
SHANGHAI = ZoneInfo("Asia/Shanghai")


def fridays_between(start: date, end: date) -> list[date]:
    first = start + timedelta(days=(4 - start.weekday()) % 7)
    return [first + timedelta(days=offset) for offset in range(0, (end - first).days + 1, 7)]


def parse_eia_history(raw: bytes, series: str, start: date, end: date) -> list[DailyPrice]:
    text = raw.decode("utf-8", errors="replace")
    benchmark, source = SERIES_MAP[series]
    records = []
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", text, re.I | re.S):
        cells = re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.I | re.S)
        if len(cells) != 6:
            continue
        values = [unescape(re.sub(r"<[^>]*>", "", cell)).strip() for cell in cells]
        week = re.fullmatch(r"(\d{4}) ([A-Z][a-z]{2})-\s*(\d{1,2}) to [A-Z][a-z]{2}-\s*\d{1,2}", values[0])
        if not week:
            continue
        monday = date(int(week[1]), MONTHS.index(week[2]) + 1, int(week[3]))
        for offset, value in enumerate(values[1:]):
            day = monday + timedelta(days=offset)
            if start <= day <= end and re.fullmatch(r"-?\d+(?:\.\d+)?", value):
                records.append(DailyPrice(day, benchmark, Decimal(value), source))
    if not records:
        raise ValueError(f"EIA {benchmark} history returned no quotes for {start} to {end}")
    return records


def _get_eia_history(client: HttpClient, start: date, end: date) -> tuple[list[DailyPrice], date | None]:
    results = []
    release_dates = []
    for series in SERIES_MAP:
        response = client.get(EIA_HISTORY_URL.format(series=series))
        if response.status != 200:
            raise ValueError(f"EIA history returned HTTP {response.status} for {series}")
        results.extend(parse_eia_history(response.body, series, start, end))
        try:
            release_dates.append(parse_eia_release_date(response.body))
        except ValueError:
            pass
    release = release_dates[0] if len(release_dates) == len(SERIES_MAP) and len(set(release_dates)) == 1 else None
    return results, release


def _collect_international(start: date, today: date, api_key: str) -> tuple[list[DailyPrice], date | None]:
    client = HttpClient(timeout=25, attempts=2)
    if api_key:
        result = EiaSource(api_key, client).fetch(start, today)
        records, release = list(result.records), result.release_date
        if release is None:
            try:
                history, history_release = _get_eia_history(client, start, today)
                eia_latest = {record.benchmark: record.price_date for record in sorted(records, key=lambda r: r.price_date)}
                if all(any(row.benchmark == name and row.price_date >= day for row in history)
                       for name, day in eia_latest.items()):
                    release = history_release
            except (HttpRequestError, ValueError) as exc:
                print(f"EIA release-date lookup unavailable: {exc}")
    else:
        records, release = _get_eia_history(client, start, today)

    opinet = OpinetSource(HttpClient(timeout=25, attempts=2))
    # Only two short windows are needed. Opinet's existing downloader requests
    # at most one month at a time, including when a window crosses New Year's Day.
    for first, last in ((start, start + timedelta(days=83)), (today - timedelta(days=69), today)):
        while first <= last:
            next_month = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
            end = min(last, next_month - timedelta(days=1))
            records.extend(opinet.fetch(first, end).records)
            first = next_month
    return records, release


def select_report_rows(records: list[DailyPrice], today: date) -> tuple[dict, list[dict], list[dict]]:
    daily: dict[date, dict] = {}
    latest: dict[str, date] = {}
    for record in records:
        if record.price_date > today:
            continue
        column = BENCHMARK_COLUMNS[record.benchmark]
        daily.setdefault(record.price_date, {"price_date": record.price_date})[column] = record.value
        latest[column] = max(latest.get(column, date.min), record.price_date)

    weeks = []
    columns = tuple(BENCHMARK_COLUMNS.values())
    for friday in fridays_between(today - timedelta(days=440), today):
        iso_year, iso_week, _ = friday.isocalendar()
        row = {"week_end_date": friday, "iso_year": iso_year, "iso_week": iso_week}
        for column in columns:
            day = friday
            value = daily.get(day, {}).get(column)
            if value is None and latest.get(column, date.min) > friday:
                for offset in range(1, 5):
                    day = friday - timedelta(days=offset)
                    value = daily.get(day, {}).get(column)
                    if value is not None:
                        break
            row[column] = value
            row[f"{column}_price_date"] = day if value is not None else None
            row[f"{column}_status"] = (
                ("FRIDAY" if day == friday else "PRIOR_DAY_FALLBACK") if value is not None else None
            )
        weeks.append(row)

    # An older week shouldn't silently pass as the latest after a bad feed response.
    week = next((row for row in reversed(weeks) if (today - row["week_end_date"]).days <= 14
                 and all(row[column] is not None for column in columns)), None)
    if week is None:
        dates = ", ".join(f"{column}={latest.get(column, '-')}" for column in columns)
        raise ValueError(f"No complete international-price week within the last 14 days ({dates})")
    cutoff = week["week_end_date"]
    history = match_prior_weeks([row for row in weeks if row["week_end_date"] <= cutoff][-EMAIL_HISTORY_WEEKS:], weeks)
    next_week = [daily[day] for day in sorted(daily) if cutoff + timedelta(days=3) <= day <= cutoff + timedelta(days=7)]
    return week, history, common_daily_rows(next_week)


def parse_public_diesel_history(raw: bytes) -> list[DieselPriceEvent]:
    # This is the underlying series of the publicly displayed No. 0 diesel
    # chart. Read the paired values as text, without executing the site's JS.
    values = re.findall(
        r"dates\.push\('([0-9]{4}-[0-9]{2}-[0-9]{2})'\);\s*"
        r"prices\.push\(([0-9]+(?:\.[0-9]+)?)\);\s*changes\.push\((-?[0-9]+(?:\.[0-9]+)?)\);",
        raw.decode("utf-8"),
    )
    if not values:
        raise ValueError("Tianjin public diesel history is missing")
    return sorted(
        (DieselPriceEvent(date.fromisoformat(day), Decimal(price), Decimal(change))
         for day, price, change in values),
        key=lambda event: event.effective_date,
    )


def _diesel_rows(history: list[dict], today: date) -> tuple[list[dict], str]:
    pairs = diesel_report_dates(history, as_of=today)
    dates = [day for pair in pairs for day in pair]
    last_week = today - timedelta(weeks=1)
    if last_week not in dates:
        dates.append(last_week)
    client = HttpClient(timeout=12, attempts=2)
    source_label = "톈진시 발전개혁위원회 (0호 경유 최고 소매가격)"
    try:
        events = TianjinDieselSource(client).fetch_history(dates)
    except (HttpRequestError, ValueError) as exc:
        print(f"Tianjin official history unavailable, using public history: {exc}")
        events = {}
    if set(events) != set(dates):
        try:
            response = client.get(TIANJIN_HISTORY_URL)
            if response.status != 200:
                raise ValueError(f"Tianjin public diesel history returned HTTP {response.status}")
            public = [event for event in parse_public_diesel_history(response.body) if event.effective_date <= today]
            if not public or (today - public[-1].effective_date).days > 30:
                raise ValueError("Tianjin public diesel history has not been updated in 30 days")
        except (HttpRequestError, ValueError) as exc:
            if not events:
                raise
            print(f"Could not fill gaps in the Tianjin official history: {exc}")
        else:
            public_values = {}
            for day in set(dates) - events.keys():
                event = next((item for item in reversed(public) if item.effective_date <= day), None)
                if event is not None:
                    public_values[day] = event
            if public_values:
                public_label = "油价通 (톈진 0호 경유 공개 조정 이력)"
                source_label = f"{source_label}, {public_label}" if events else public_label
                events.update(public_values)
    rows = diesel_rows_from_values(pairs, {
        day: {"price_cny_l": event.price_cny_l, "effective_date": event.effective_date}
        for day, event in events.items()
    })
    # The chart uses Fridays and today. Keep the extra comparison date off the chart.
    rows[-1]["previous_week_value"] = events[last_week].price_cny_l if last_week in events else None
    return rows, source_label


def _weekly_change(current: Decimal | None, previous: Decimal | None) -> str:
    if current is None or previous is None or previous == 0:
        return "전주 대비 비교 불가"
    difference = current - previous
    if difference == 0:
        return "변동없음"
    percentage = abs(difference / previous) * 100
    direction = "상승" if difference > 0 else "하락"
    return f"전주 대비 {percentage:.1f}% ({abs(difference):.2f}) {direction}"


def _price_summary(current: Decimal | None, previous: Decimal | None, unit: str) -> str:
    trend = "neutral"
    if current is not None and previous and current != previous:
        trend = "up" if current > previous else "down"
    price = f"{current:.2f}{unit}" if current is not None else "가격 확인 불가"
    return (f'<span class="quote {trend}"><strong>{price}</strong>, '
            f'<span>{_weekly_change(current, previous)}</span></span>')


def render_page(week: dict, history: list[dict], daily: list[dict], released: date | None,
                diesel: list[dict], generated: datetime, *, diesel_source_label: str, incomplete_diesel: bool) -> str:
    friday = week["week_end_date"]
    previous_friday = friday - timedelta(weeks=1)
    previous_week = next((row for row in history if row["week_end_date"] == previous_friday), {})
    previous_brent = None
    if week.get("brent_price_date") == friday and previous_week.get("brent_price_date") == previous_friday:
        previous_brent = previous_week.get("brent")
    brent_summary = _price_summary(week.get("brent"), previous_brent, " USD/BBL")
    today_diesel = diesel[-1] if diesel else {}
    diesel_summary = _price_summary(today_diesel.get("value"), today_diesel.get("previous_week_value"), "RMB/L")
    body = build_html_body(
        week, history, daily, released, diesel, browser_layout=True,
        diesel_source_label=diesel_source_label,
    )
    diesel_note = '<p class="meta">톈진 경유 일부 가격을 확인할 수 없습니다.</p>' if incomplete_diesel else ""
    return f"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="robots" content="noindex, nofollow">
  <title>원유 현물가격 주간보고</title>
  <style>
    body {{ margin: 0; background: #fff; font: 1rem Arial, 'Malgun Gothic', sans-serif; color: #172b4d; }}
    main {{ margin: 0 auto; max-width: 860px; padding: 14px clamp(8px, 3vw, 20px) 20px; }}
    main svg {{ width: 100%; height: auto; }}
    .weekly-changes {{ margin: 0 0 14px; line-height: 1.55; }}
    .weekly-changes p {{ margin: 0; }}
    .quote {{ color: #000; word-break: keep-all; }}
    .quote strong, .quote span {{ white-space: nowrap; }}
    .quote.up {{ color: #c5221f; }}
    .quote.down {{ color: #08783e; }}
    .summary-mobile {{ display: none; }}
    .meta {{ color: #607080; font-size: .875rem; }}
    @media (max-width: 810px) {{
      /* Start at the newest points on the right without reversing SVG text. */
      .trend-scroll {{ overflow-x: auto; direction: rtl; }}
      .trend-scroll::before {{ content: "↔ 좌우로 밀어서 보기"; display: block; direction: ltr;
        text-align: right; font-size: 12px; color: #607080; margin-bottom: 4px; }}
      .trend-scroll svg {{ min-width: 860px; direction: ltr; }}
      .trend-scroll .diesel-price[data-index="0"] {{ text-anchor: start; }}
      .trend-scroll text {{ font-size: 11px; }}
      .trend-scroll text[font-weight="bold"] {{ paint-order: stroke; stroke: white; stroke-width: 2px; }}
      .summary-wide {{ display: none; }}
      .summary-mobile {{ display: table; table-layout: fixed; margin-block: 0 10px; }}
      .summary-mobile > thead > tr:first-child > th:first-child {{ width: 20%; min-width: 0 !important; }}
      .summary-mobile > thead > tr > th {{ padding-inline: 1px !important; white-space: normal !important; overflow-wrap: anywhere; }}
      .summary-mobile > tbody > tr > td > table {{ table-layout: fixed; }}
      .summary-mobile > tbody > tr > td {{ padding-inline: 2px !important; }}
      .summary-mobile > tbody > tr > td:first-child {{ white-space: normal !important; }}
      .summary-mobile td td {{ display: block; text-align: right !important; padding-inline: 0 !important; }}
      .summary-mobile td td:empty {{ display: none; }}
      main div > table[role="presentation"] td {{ font-size: .75rem; white-space: normal !important; }}
      main div > table[role="presentation"] td:first-child {{ padding-left: 0 !important; }}
    }}
  </style>
</head>
<body>
  <main>
    <div class="weekly-changes">
      <p><strong>국제유가(Brent) :</strong> {brent_summary}</p>
      <p><strong>천진경유(0#경유):</strong> {diesel_summary}</p>
    </div>
    {body}{diesel_note}
    <p class="meta">보고 기준 {week['week_end_date']:%Y/%m/%d} · 업데이트 {generated:%Y/%m/%d %H:%M} (UTC+8)</p>
  </main>
</body>
</html>
"""


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate the latest oil-price report from public sources")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    generated = datetime.now(SHANGHAI)
    today = generated.date()
    records, release = _collect_international(today - timedelta(days=440), today, os.getenv("EIA_API_KEY", "").strip())
    week, history, daily = select_report_rows(records, today)
    try:
        diesel, diesel_source = _diesel_rows(history, today)
    except (HttpRequestError, ValueError) as exc:
        print(f"Tianjin diesel unavailable: {exc}")
        diesel, diesel_source = [], ""
    incomplete_diesel = not diesel or any(row["value"] is None or row["prior_value"] is None for row in diesel)
    html = render_page(week, history, daily, release, diesel, generated, diesel_source_label=diesel_source,
                       incomplete_diesel=incomplete_diesel)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(html, encoding="utf-8")
    print(f"Report week {week['week_end_date']} | latest daily quote {daily[-1]['price_date'] if daily else '-'}")
    print(f"Diesel points: {len(diesel)} | complete: {not incomplete_diesel}")


if __name__ == "__main__":
    main()
