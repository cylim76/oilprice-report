from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from html import escape


EMAIL_HISTORY_WEEKS = 5
TIANJIN_DIESEL_COLOR = "#1565c0"
TIANJIN_DIESEL_PRIOR_COLOR = "#90caf9"

SERIES_LABELS = {
    "brent": "Brent",
    "wti": "WTI",
    "dubai": "Dubai",
}
SERIES_COLORS = {
    "brent": "#7b1fa2",
    "wti": "#d84315",
    "dubai": "#2e7d32",
}
PRIOR_SERIES_COLORS = {
    "brent": "#b99ad0",
    "wti": "#eca18a",
    "dubai": "#97be99",
}
UP_COLOR = "#c62828"
DOWN_COLOR = "#2e7d32"
FLAT_COLOR = "#607080"


def _money(value) -> str:
    return "-" if value is None else f"{Decimal(value):,.2f}"


def _yoy_percent(row: dict, column: str) -> Decimal | None:
    current = row.get(column)
    prior = (row.get("prior_week") or {}).get(column)
    if current is None or prior is None:
        return None
    prior_value = Decimal(prior)
    if prior_value == 0:
        return None
    return (Decimal(current) - prior_value) / abs(prior_value) * Decimal("100")


def _change_indicator(percent: Decimal | None) -> tuple[str, str]:
    if percent is None:
        return "-", FLAT_COLOR
    if percent > 0:
        return f"▲ {abs(percent):.1f}%", UP_COLOR
    if percent < 0:
        return f"▼ {abs(percent):.1f}%", DOWN_COLOR
    return "0.0%", FLAT_COLOR


def _period_label(value: date) -> str:
    return f"W{value.isocalendar().week:02d}({value:%m/%d})"


def _uses_prior_day(row: dict, column: str) -> bool:
    actual_date = row.get(f"{column}_price_date")
    return (
        row.get(column) is not None
        and actual_date is not None
        and actual_date != row.get("week_end_date")
    )


def _fallback_notes(history: list[dict]) -> list[str]:
    notes = []
    for row in history:
        fallback_columns = [column for column in SERIES_LABELS if _uses_prior_day(row, column)]
        if not fallback_columns:
            continue
        statuses = {row.get(f"{column}_status") for column in fallback_columns}
        if statuses == {"CLOSED_FALLBACK"}:
            reason = "금요일 휴장"
        elif "CLOSED_FALLBACK" in statuses:
            reason = "금요일 휴장/가격 미발표"
        else:
            reason = "금요일 휴장/가격 미발표"
        by_date: dict[date, list[str]] = {}
        for column in fallback_columns:
            by_date.setdefault(row[f"{column}_price_date"], []).append(SERIES_LABELS[column])
        details = ", ".join(
            f"{'·'.join(labels)}는 {actual_date:%m/%d}"
            for actual_date, labels in sorted(by_date.items(), reverse=True)
        )
        notes.append(
            f"{_period_label(row['week_end_date'])}: {reason}, {details} 가격으로 표시"
        )
    return notes


def match_prior_weeks(history: list[dict], prior_candidates: list[dict]) -> list[dict]:
    prior_by_iso = {
        (row["iso_year"], row["iso_week"]): row
        for row in prior_candidates
    }
    return [
        {
            **row,
            "prior_week": prior_by_iso.get((row["iso_year"] - 1, row["iso_week"])),
        }
        for row in history
    ]


def common_daily_rows(fetched_daily: list[dict]) -> list[dict]:
    latest_dates = []
    for column in ("brent", "wti", "dubai"):
        available = [row["price_date"] for row in fetched_daily if row.get(column) is not None]
        if not available:
            return []
        latest_dates.append(max(available))
    common_end = min(latest_dates)
    return [
        {
            "price_date": row["price_date"],
            "weekday": row["price_date"].isoweekday(),
            "brent": row.get("brent"),
            "wti": row.get("wti"),
            "dubai": row.get("dubai"),
        }
        for row in fetched_daily
        if row["price_date"] <= common_end
        and row["price_date"].isoweekday() <= 5
        and any(row.get(column) is not None for column in ("brent", "wti", "dubai"))
    ]


def _prior_iso_friday(value: date) -> date:
    iso = value.isocalendar()
    try:
        return date.fromisocalendar(iso.year - 1, iso.week, 5)
    except ValueError:
        return date.fromisocalendar(iso.year - 1, 52, 5)


def _prior_iso_date(value: date) -> date:
    iso = value.isocalendar()
    try:
        return date.fromisocalendar(iso.year - 1, iso.week, value.isoweekday())
    except ValueError:
        return date.fromisocalendar(iso.year - 1, 52, value.isoweekday())


def diesel_report_dates(history: list[dict], *, as_of: date | None) -> list[tuple[date, date]]:
    pairs: list[tuple[date, date]] = []
    for row in history:
        current_date = row["week_end_date"]
        prior = row.get("prior_week") or {}
        prior_date = prior.get("week_end_date") or _prior_iso_friday(current_date)
        pairs.append((current_date, prior_date))
    if as_of is not None and (not pairs or as_of > pairs[-1][0]):
        prior_date = _prior_iso_date(as_of)
        pairs.append((as_of, prior_date))
    return pairs


def diesel_rows_from_values(pairs: list[tuple[date, date]], values: dict[date, dict]) -> list[dict]:
    result = []
    for current_date, prior_date in pairs:
        current = values.get(current_date)
        prior = values.get(prior_date)
        result.append(
            {
                "week_end_date": current_date,
                "value": current.get("price_cny_l") if current else None,
                "effective_date": current.get("effective_date") if current else None,
                "prior_date": prior_date,
                "prior_value": prior.get("price_cny_l") if prior else None,
                "prior_effective_date": prior.get("effective_date") if prior else None,
            }
        )
    return result


def _chart_segments(points: list[dict], column: str, x, y) -> list[list[tuple[int, int]]]:
    segments: list[list[tuple[int, int]]] = []
    current: list[tuple[int, int]] = []
    for row in points:
        value = row.get(column)
        if value is None:
            if current:
                segments.append(current)
                current = []
            continue
        current.append((x(row["chart_date"]), y(Decimal(value))))
    if current:
        segments.append(current)
    return segments


def _mobile_chart(left, plot_width, height, grid, series, ticks, labels):
    """Scale the lines horizontally while keeping labels in CSS pixels."""
    parts = [
        '<div class="mobile-chart" style="display:none">',
        f'<svg width="100%" height="{height}" font-size="11" text-anchor="middle">',
    ]
    for y, value in grid:
        parts.append(f'<line x1="0" x2="100%" y1="{y}" y2="{y}" stroke="#e4ebf0"/>'
                     f'<text x="-22" y="{y+4}" text-anchor="end" fill="#607080">{value}</text>')
    parts.append(f'<svg width="100%" height="{height}" viewBox="{left} 0 {plot_width} {height}" '
                 f'preserveAspectRatio="none" overflow="visible">{"".join(series)}</svg>')
    for index, (x, day) in enumerate(ticks):
        pos = f"{(x-left)*100/plot_width:.3f}%"
        y = height - 22
        if len(ticks) > 7:
            y += 7 if index % 2 else -7
            label = f"{day:%m/%d}"
        else:
            label = f'W{day:%V}<tspan x="{pos}" dy="13">{day:%m/%d}</tspan>'
        parts.append(f'<text x="{pos}" y="{y}" fill="#49657a">{label}</text>')
    # Allow 220px of plot width on a 320px phone. Stagger nearby weekly
    # quotes when daily points leave too little room between columns.
    placed = []
    for x, y, color, price, change in labels:
        if len(ticks) >= 8:
            neighbors = [py for px, py in placed if abs(x - px) * 220 / plot_width < 37]
            offsets = (0, -13, 13, -26, 26, -39, 39, -52, 52, -65, 65)
            y = next((y + dy for dy in offsets if 12 <= y + dy <= height - 45
                      and all(abs(y + dy - py) >= 13 for py in neighbors)), y)
            placed.append((x, y))
        pos = f"{(x-left)*100/plot_width:.3f}%"
        parts.append(f'<text x="{pos}" y="{y}" fill="{color}" font-weight="bold">{price}')
        if change:
            indicator, tint = change
            parts.append(f'<tspan x="{pos}" dy="13" fill="{tint}">{indicator.replace(" ", "")}</tspan>')
        parts.append('</text>')
    return "".join(parts) + "</svg></div>"


def build_trend_chart_html(history: list[dict], daily: list[dict]) -> str:
    weekly_points = [
        {**row, "chart_date": row["week_end_date"]}
        for row in history
    ]
    daily_points = [
        {**row, "chart_date": row["price_date"]}
        for row in daily
    ]
    prior_points = [
        {
            "chart_date": row["week_end_date"],
            "brent": (row.get("prior_week") or {}).get("brent"),
            "wti": (row.get("prior_week") or {}).get("wti"),
            "dubai": (row.get("prior_week") or {}).get("dubai"),
        }
        for row in history
    ]
    points = weekly_points + daily_points
    values = [
        Decimal(row[column])
        for row in points + prior_points
        for column in ("brent", "wti", "dubai")
        if row.get(column) is not None
    ]
    if not points or not values:
        return '<div style="padding:24px;text-align:center;color:#607080">표시할 추세 데이터가 없습니다.</div>'

    reference_year = history[-1]["week_end_date"].isocalendar().year if history else daily[-1]["price_date"].isocalendar().year
    current_year_label = f"{reference_year % 100:02d}년"
    prior_year_label = f"{(reference_year - 1) % 100:02d}년"

    width, height = 860, 320
    left, right, top, bottom = 58, 18, 18, 42
    plot_width = width - left - right
    plot_height = height - top - bottom
    chart_dates = list(dict.fromkeys(row["chart_date"] for row in points))
    daily_dates = {row["chart_date"] for row in daily_points}
    cumulative_weights = [0]
    for previous, current in zip(chart_dates, chart_dates[1:]):
        if previous in daily_dates and current in daily_dates:
            interval_weight = 85
        elif current in daily_dates:
            interval_weight = 95
        else:
            interval_weight = 108
        cumulative_weights.append(cumulative_weights[-1] + interval_weight)
    total_weight = cumulative_weights[-1] if len(chart_dates) > 1 else 1
    x_by_date = {
        value: left + (round(weight / total_weight * plot_width) if len(chart_dates) > 1 else plot_width // 2)
        for value, weight in zip(chart_dates, cumulative_weights)
    }
    low, high = min(values), max(values)
    padding = max((high - low) * Decimal("0.12"), Decimal("1"))
    low -= padding
    high += padding

    def x(value: date) -> int:
        return x_by_date[value]

    def y(value: Decimal) -> int:
        return top + round((high - value) / (high - low) * plot_height)

    grid_svg = []
    mobile_grid = []
    mobile_labels = []
    grid_vml = []
    for index in range(6):
        grid_value = high - (high - low) * Decimal(index) / Decimal(5)
        grid_y = top + round(index * plot_height / 5)
        mobile_grid.append((grid_y, f"{grid_value:.1f}"))
        grid_svg.append(
            f'<line x1="{left}" y1="{grid_y}" x2="{width-right}" y2="{grid_y}" stroke="#e4ebf0"/>'
            f'<text x="{left-7}" y="{grid_y+4}" text-anchor="end" font-size="11" fill="#607080">{grid_value:.1f}</text>'
        )
        grid_vml.append(
            f'<v:line from="{left},{grid_y}" to="{width-right},{grid_y}" strokecolor="#e4ebf0" strokeweight="1px"/>'
        )

    series_svg = []
    series_vml = []
    colors = SERIES_COLORS
    prior_colors = PRIOR_SERIES_COLORS
    for column, color in colors.items():
        prior_color = prior_colors[column]
        for segment in _chart_segments(prior_points, column, x, y):
            coordinates = " ".join(f"{px},{py}" for px, py in segment)
            if len(segment) > 1:
                series_svg.append(
                    f'<polyline points="{coordinates}" fill="none" stroke="{prior_color}" stroke-width="1.44"/>'
                )
                series_vml.append(
                    f'<v:polyline points="{coordinates}" filled="false" strokecolor="{prior_color}" '
                    'strokeweight="1.44px"></v:polyline>'
                )
            for point_x, point_y in segment:
                series_svg.append(
                    f'<circle cx="{point_x}" cy="{point_y}" r="2.4" fill="#ffffff" '
                    f'stroke="{prior_color}" stroke-width="1.44"/>'
                )
                series_vml.append(
                    f'<v:oval style="position:absolute;left:{point_x-2}px;top:{point_y-2}px;width:4px;height:4px" '
                    f'fillcolor="#ffffff" strokecolor="{prior_color}" strokeweight="1.44px"/>'
                )
        weekly_segments = _chart_segments(weekly_points, column, x, y)
        daily_source = (([weekly_points[-1]] if weekly_points else []) + daily_points) if daily_points else []
        daily_segments = _chart_segments(daily_source, column, x, y)
        for segments, dashed in ((weekly_segments, False), (daily_segments, True)):
            for segment in segments:
                coordinates = " ".join(f"{px},{py}" for px, py in segment)
                if len(segment) > 1:
                    dash_svg = ' stroke-dasharray="7 5"' if dashed else ""
                    series_svg.append(
                        f'<polyline points="{coordinates}" fill="none" stroke="{color}" '
                        f'stroke-width="2.4"{dash_svg}/>'
                    )
                    dash_vml = '<v:stroke dashstyle="dash"/>' if dashed else ""
                    series_vml.append(
                        f'<v:polyline points="{coordinates}" filled="false" strokecolor="{color}" '
                        f'strokeweight="2px">{dash_vml}</v:polyline>'
                    )
                for point_x, point_y in segment:
                    series_svg.append(
                        f'<circle cx="{point_x}" cy="{point_y}" r="3.2" fill="{color}"/>'
                    )
                    series_vml.append(
                        f'<v:oval style="position:absolute;left:{point_x-3}px;top:{point_y-3}px;width:6px;height:6px" '
                        f'fillcolor="{color}" stroked="false"/>'
                    )
        for row in weekly_points:
            if not _uses_prior_day(row, column):
                continue
            point_x = x(row["chart_date"])
            point_y = y(Decimal(row[column]))
            series_svg.append(
                f'<polygon points="{point_x},{point_y-5} {point_x+5},{point_y} '
                f'{point_x},{point_y+5} {point_x-5},{point_y}" fill="#ffffff" '
                f'stroke="{color}" stroke-width="2" data-fallback="true"/>'
            )
            series_vml.append(
                f'<v:rect style="position:absolute;left:{point_x-4}px;top:{point_y-4}px;width:8px;height:8px" '
                f'fillcolor="#ffffff" strokecolor="{color}" strokeweight="2px"/>'
            )

    weekly_labels_svg = []
    weekly_labels_vml = []
    for row in weekly_points:
        label_points = [
            {
                "column": column,
                "point_y": y(Decimal(row[column])),
            }
            for column in colors
            if row.get(column) is not None
        ]
        label_points.sort(key=lambda item: item["point_y"])
        clusters: list[list[dict]] = []
        for item in label_points:
            if clusters and item["point_y"] - clusters[-1][-1]["point_y"] < 30:
                clusters[-1].append(item)
            else:
                clusters.append([item])
        placements: dict[str, tuple[int, str]] = {}
        for cluster in clusters:
            if len(cluster) == 1:
                item = cluster[0]
                placements[item["column"]] = (item["point_y"] - 10, "above")
                continue
            for index, item in enumerate(cluster):
                if index == 0:
                    placements[item["column"]] = (item["point_y"] - 10, "above")
                elif index == len(cluster) - 1:
                    placements[item["column"]] = (item["point_y"] + 16, "below")
                else:
                    placements[item["column"]] = (item["point_y"] + 4, "middle")

        point_x = x(row["chart_date"])
        anchor = "start" if point_x == left else "end" if point_x == width - right else "middle"
        vml_left = point_x if anchor == "start" else point_x - 100 if anchor == "end" else point_x - 50
        vml_align = "left" if anchor == "start" else "right" if anchor == "end" else "center"
        for column, color in colors.items():
            if row.get(column) is None:
                continue
            label_y, position = placements[column]
            price_text = _money(row[column])
            indicator, indicator_color = _change_indicator(_yoy_percent(row, column))
            if indicator == "-":
                svg_content = price_text
                vml_content = price_text
            else:
                svg_content = (
                    f'<tspan>{price_text}(</tspan>'
                    f'<tspan fill="{indicator_color}">{indicator}</tspan>'
                    '<tspan fill="#263238">)</tspan>'
                )
                vml_content = (
                    f'{price_text}(<span style="color:{indicator_color}">{indicator}</span>)'
                )
            mobile_labels.append((point_x, label_y, color, price_text, None))
            weekly_labels_svg.append(
                f'<text x="{point_x}" y="{label_y}" text-anchor="{anchor}" font-size="9" '
                f'font-weight="bold" fill="#263238" data-series="{column}" '
                f'data-label-position="{position}">{svg_content}</text>'
            )
            weekly_labels_vml.append(
                f'<v:rect style="position:absolute;left:{vml_left}px;top:{label_y-10}px;'
                'width:100px;height:14px" filled="false" stroked="false">'
                '<v:textbox inset="0,0,0,0">'
                f'<div style="text-align:{vml_align};font-family:Arial,sans-serif;font-size:9px;'
                f'font-weight:bold;color:#263238;white-space:nowrap">{vml_content}</div>'
                '</v:textbox></v:rect>'
            )

    x_labels = []
    for row in history:
        tick_date = row["week_end_date"]
        label_anchor = "start" if x(tick_date) == left else "end" if x(tick_date) == width - right else "middle"
        x_labels.append(
            f'<text x="{x(tick_date)}" y="{height-15}" text-anchor="{label_anchor}" font-size="10" '
            f'fill="#607080">{_period_label(tick_date)}</text>'
        )
    for row in daily:
        tick_date = row["price_date"]
        label_anchor = "start" if x(tick_date) == left else "end" if x(tick_date) == width - right else "middle"
        x_labels.append(
            f'<text x="{x(tick_date)}" y="{height-15}" text-anchor="{label_anchor}" font-size="10" '
            f'fill="#315b7c">{_period_label(tick_date)}</text>'
        )

    legend = f"""
      <table role="presentation" style="border-collapse:collapse;width:100%;max-width:860px;font-size:13px;margin-bottom:6px">
        <tr>
          <td style="padding-left:58px;white-space:nowrap">
            <span style="color:#7b1fa2;font-weight:bold">● Brent 현물</span>&nbsp;&nbsp;&nbsp;
            <span style="color:#d84315;font-weight:bold">● WTI 현물</span>&nbsp;&nbsp;&nbsp;
            <span style="color:#2e7d32;font-weight:bold">● Dubai 현물</span>
          </td>
          <td style="text-align:right;color:#607080;white-space:nowrap">USD/bbl</td>
        </tr>
        <tr>
          <td colspan="2" style="padding:4px 0 0 58px;color:#607080;font-size:11px;white-space:nowrap">
            <span style="color:#455a64;font-weight:bold;letter-spacing:-1px">━━●━━</span>&nbsp; {current_year_label}
            &nbsp;&nbsp;&nbsp;
            <span style="color:#b99ad0;letter-spacing:-1px">━━○━━</span>&nbsp; {prior_year_label}
            &nbsp;&nbsp;&nbsp;
            <span style="color:#455a64;letter-spacing:-1px">┄┄●┄┄</span>&nbsp; 최신 일별
          </td>
        </tr>
      </table>
    """
    svg = (
        '<!--[if !mso]><!-->'
        f'<svg xmlns="http://www.w3.org/2000/svg" width="100%" height="320" viewBox="0 0 {width} {height}" '
        'style="display:block;width:100%;max-width:860px" '
        'role="img" aria-label="원유 현물가격 추세">'
        f'<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" '
        'fill="#ffffff" stroke="#cfd4da" stroke-width="1"/>'
        f'{"".join(grid_svg)}{"".join(series_svg)}{"".join(weekly_labels_svg)}{"".join(x_labels)}'
        '</svg><!--<![endif]-->'
    )
    vml = (
        '<!--[if mso]>'
        f'<v:group xmlns:v="urn:schemas-microsoft-com:vml" style="width:{width}px;height:{height}px" '
        f'coordorigin="0,0" coordsize="{width},{height}">'
        f'<v:rect style="width:{width}px;height:{height}px" fillcolor="#ffffff" '
        'strokecolor="#cfd4da" strokeweight="1px"/>'
        f'{"".join(grid_vml)}{"".join(series_vml)}{"".join(weekly_labels_vml)}'
        '</v:group><![endif]-->'
    )
    notes = _fallback_notes(history)
    notes_html = ""
    if notes:
        notes_html = (
            '<div style="margin:5px 0 0 58px;color:#607080;font-size:11px;line-height:1.6">'
            + "<br>".join(f"◇ {note}" for note in notes)
            + "</div>"
        )
    ticks = [(x(day), day) for day in chart_dates]
    mobile = _mobile_chart(left, plot_width, height, mobile_grid, series_svg, ticks, mobile_labels)
    return f'<div style="margin:12px 0 22px;width:100%;max-width:860px">{legend}{vml}<div class="desktop-chart">{svg}</div>{mobile}{notes_html}</div>'


def _diesel_yoy_percent(row: dict) -> Decimal | None:
    current = row.get("value")
    prior = row.get("prior_value")
    if current is None or prior is None or Decimal(prior) == 0:
        return None
    return (Decimal(current) - Decimal(prior)) / abs(Decimal(prior)) * Decimal("100")


def build_tianjin_diesel_chart_html(rows: list[dict]) -> str:
    if not rows or not any(row.get("value") is not None for row in rows):
        return ""
    current_year = rows[-1]["week_end_date"].isocalendar().year
    width, height = 860, 270
    # Reserve enough room for the final price/YoY label and ISO-week date.
    left, right, top, bottom = 58, 72, 46, 42
    plot_width = width - left - right
    plot_height = height - top - bottom
    values = [
        Decimal(value)
        for row in rows
        for value in (row.get("value"), row.get("prior_value"))
        if value is not None
    ]
    low, high = min(values), max(values)
    padding = max((high - low) * Decimal("0.18"), Decimal("0.10"))
    low -= padding
    high += padding

    def x(index: int) -> int:
        return left + (round(index * plot_width / (len(rows) - 1)) if len(rows) > 1 else plot_width // 2)

    def y(value: Decimal) -> int:
        return top + round((high - value) / (high - low) * plot_height)

    grid_svg: list[str] = []
    mobile_grid = []
    mobile_labels = []
    grid_vml: list[str] = []
    for index in range(5):
        grid_value = high - (high - low) * Decimal(index) / Decimal(4)
        grid_y = top + round(index * plot_height / 4)
        mobile_grid.append((grid_y, f"{grid_value:.2f}"))
        grid_svg.append(
            f'<line x1="{left}" y1="{grid_y}" x2="{width-right}" y2="{grid_y}" stroke="#e4ebf0"/>'
            f'<text x="{left-7}" y="{grid_y+4}" text-anchor="end" font-size="11" '
            f'fill="#607080">{grid_value:.2f}</text>'
        )
        grid_vml.append(
            f'<v:line from="{left},{grid_y}" to="{width-right},{grid_y}" '
            'strokecolor="#e4ebf0" strokeweight="1px"/>'
        )

    series_svg: list[str] = []
    series_vml: list[str] = []
    for key, color, stroke_width, hollow in (
        ("prior_value", TIANJIN_DIESEL_PRIOR_COLOR, "1.44", True),
        ("value", TIANJIN_DIESEL_COLOR, "2.4", False),
    ):
        segments: list[list[tuple[int, int]]] = []
        segment: list[tuple[int, int]] = []
        for index, row in enumerate(rows):
            value = row.get(key)
            if value is None:
                if segment:
                    segments.append(segment)
                    segment = []
                continue
            segment.append((x(index), y(Decimal(value))))
        if segment:
            segments.append(segment)
        for points in segments:
            coordinates = " ".join(f"{px},{py}" for px, py in points)
            if len(points) > 1:
                series_svg.append(
                    f'<polyline points="{coordinates}" fill="none" stroke="{color}" '
                    f'stroke-width="{stroke_width}"/>'
                )
                series_vml.append(
                    f'<v:polyline points="{coordinates}" filled="false" strokecolor="{color}" '
                    f'strokeweight="{stroke_width}px"></v:polyline>'
                )
            for point_x, point_y in points:
                fill = "#ffffff" if hollow else color
                series_svg.append(
                    f'<circle cx="{point_x}" cy="{point_y}" r="3" fill="{fill}" '
                    f'stroke="{color}" stroke-width="1.5"/>'
                )
                series_vml.append(
                    f'<v:oval style="position:absolute;left:{point_x-3}px;top:{point_y-3}px;'
                    f'width:6px;height:6px" fillcolor="{fill}" strokecolor="{color}" '
                    'strokeweight="1.5px"/>'
                )

    labels_svg: list[str] = []
    labels_vml: list[str] = []
    x_labels: list[str] = []
    x_labels_vml: list[str] = []
    for index, row in enumerate(rows):
        point_x = x(index)
        x_labels.append(
            f'<text x="{point_x}" y="{height-14}" text-anchor="middle" font-size="11" '
            f'fill="#49657a">{_period_label(row["week_end_date"])}</text>'
        )
        x_labels_vml.append(
            f'<v:rect style="position:absolute;left:{point_x-45}px;top:{height-29}px;'
            'width:90px;height:15px" filled="false" stroked="false"><v:textbox inset="0,0,0,0">'
            f'<div style="text-align:center;font:11px Arial;color:#49657a">'
            f'{_period_label(row["week_end_date"])}</div></v:textbox></v:rect>'
        )
        if row.get("value") is None:
            continue
        point_y = y(Decimal(row["value"]))
        percent = _diesel_yoy_percent(row)
        indicator, indicator_color = _change_indicator(percent)
        price_text = _money(row["value"])
        label_y = point_y - 12 if index % 2 == 0 else point_y + 18
        vml_label = (
            price_text
            if indicator == "-"
            else f'{price_text}(<span style="color:{indicator_color}">{indicator}</span>)'
        )
        mobile_y = point_y - 21 if index % 2 == 0 else point_y + 16
        change = (indicator, indicator_color) if indicator != "-" else None
        mobile_labels.append((point_x, mobile_y, TIANJIN_DIESEL_COLOR, price_text, change))
        labels_svg.append(
            f'<text x="{point_x}" y="{label_y}" text-anchor="middle" font-size="10" '
            f'font-weight="bold" fill="#263238"><tspan>{price_text}</tspan>'
            + (
                ""
                if indicator == "-"
                else f'<tspan>(</tspan><tspan fill="{indicator_color}">{indicator}</tspan>'
                '<tspan fill="#263238">)</tspan>'
            )
            + "</text>"
        )
        labels_vml.append(
            f'<v:rect style="position:absolute;left:{point_x-55}px;top:{label_y-11}px;'
            'width:110px;height:15px" filled="false" stroked="false"><v:textbox inset="0,0,0,0">'
            f'<div style="text-align:center;font:10px Arial;font-weight:bold;color:#263238">{vml_label}</div>'
            '</v:textbox></v:rect>'
        )

    legend = (
        '<table role="presentation" style="border-collapse:collapse;width:100%;max-width:860px;'
        'margin:52px 0 5px"><tr>'
        f'<td style="color:{TIANJIN_DIESEL_COLOR};font-weight:bold">● 톈진 0호 경유</td>'
        f'<td style="color:{TIANJIN_DIESEL_COLOR};text-align:center">━━●━━ {current_year % 100:02d}년</td>'
        f'<td style="color:{TIANJIN_DIESEL_PRIOR_COLOR};text-align:center">━━○━━ {(current_year-1) % 100:02d}년</td>'
        '<td style="color:#607080;text-align:right">CNY/L</td>'
        '</tr></table>'
    )
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="100%" height="{height}" '
        f'viewBox="0 0 {width} {height}" style="display:block;border:1px solid #cfd4da;box-sizing:border-box">'
        f'{"".join(grid_svg)}{"".join(series_svg)}{"".join(labels_svg)}{"".join(x_labels)}</svg>'
    )
    vml = (
        '<!--[if mso]><v:group xmlns:v="urn:schemas-microsoft-com:vml" coordsize="860,270" '
        'style="position:relative;width:645pt;height:203pt;border:1px solid #cfd4da">'
        f'{"".join(grid_vml)}{"".join(series_vml)}{"".join(labels_vml)}{"".join(x_labels_vml)}'
        '</v:group><![endif]-->'
    )
    ticks = [(x(i), row["week_end_date"]) for i, row in enumerate(rows)]
    mobile = _mobile_chart(left, plot_width, height, mobile_grid, series_svg, ticks, mobile_labels)
    return f'<div style="width:100%;max-width:860px">{legend}{vml}<div class="desktop-chart">{svg}</div>{mobile}</div>'


def build_html_body(
    week: dict,
    history: list[dict],
    daily: list[dict],
    released_date: date | None,
    diesel_history: list[dict] | None = None,
    *,
    browser_layout: bool = False,
    diesel_source_label: str = "油价通 (톈진 0호 경유 소매가격)",
) -> str:
    value_cell = 'padding:6px 5px;border:1px solid #d7e0e7;text-align:right;white-space:nowrap'
    label_cell = 'padding:6px 7px;border:1px solid #d7e0e7;text-align:left;white-space:nowrap;font-weight:bold'
    group_header = 'padding:5px;border:1px solid #315b7c;color:#ffffff;text-align:center;white-space:nowrap'
    weekly_header = 'padding:5px 4px;border:1px solid #315b7c;background:#173f5f;color:#ffffff;text-align:center;white-space:nowrap;font-size:10px'
    daily_header = 'padding:5px 4px;border:1px solid #527893;background:#315b7c;color:#ffffff;text-align:center;white-space:nowrap;font-size:10px'
    group_cells = []
    date_cells = []
    if history:
        group_cells.append(
            f'<th colspan="{len(history)}" style="{group_header};background:#173f5f">'
            f'최근 {len(history)}주 종가</th>'
        )
        date_cells.extend(
            f'<th style="{weekly_header}">{_period_label(row["week_end_date"])}</th>'
            for row in history
        )
    if daily:
        group_cells.append(
            f'<th colspan="{len(daily)}" style="{group_header};background:#315b7c">'
            '최신 주간 일별 가격</th>'
        )
        date_cells.extend(
            f'<th style="{daily_header}">{_period_label(row["price_date"])}</th>'
            for row in daily
        )
    series_rows = []
    for column, label, color, prior_color in (
        ("brent", "Brent 현물", "#7b1fa2", "#9b72b0"),
        ("wti", "WTI 현물", "#d84315", "#c98570"),
        ("dubai", "Dubai 현물", "#2e7d32", "#729d75"),
    ):
        weekly_values = []
        for row in history:
            prior_value = (row.get("prior_week") or {}).get(column)
            prior_year_label = f"{(row['week_end_date'].isocalendar().year - 1) % 100:02d}년"
            fallback_marker = ""
            if _uses_prior_day(row, column):
                actual_date = row[f"{column}_price_date"]
                fallback_marker = (
                    f' <span style="color:{color};font-size:10px" '
                    f'title="실제 가격일 {actual_date:%m/%d}">◇</span>'
                )
            indicator, indicator_color = _change_indicator(_yoy_percent(row, column))
            weekly_values.append(
                f'<td style="{value_cell};padding:4px">'
                '<table role="presentation" style="border-collapse:collapse;width:100%">'
                '<tr>'
                f'<td style="padding:0 4px 0 0;text-align:left;white-space:nowrap;font-size:9px;'
                f'font-weight:bold;color:{indicator_color}">{indicator}</td>'
                f'<td style="padding:0;text-align:right;white-space:nowrap">'
                f'{_money(row.get(column))}{fallback_marker}</td>'
                '</tr>'
                f'<tr><td colspan="2" style="padding:1px 0 0;text-align:right;white-space:nowrap;'
                f'font-size:9px;line-height:1.2;color:{prior_color}">'
                f'{prior_year_label} {_money(prior_value)}</td></tr>'
                '</table></td>'
            )
        daily_values = [
            f'<td style="{value_cell}">{_money(row.get(column))}</td>'
            for row in daily
        ]
        label_html = f'<td style="{label_cell}"><span style="color:{color}">●</span> {label}</td>'
        series_rows.append((label_html, weekly_values + daily_values))

    def summary_table(groups: list[str], start: int, stop: int, class_name: str = "") -> str:
        rows = [f"<tr>{label}{''.join(values[start:stop])}</tr>" for label, values in series_rows]
        class_attr = f' class="{class_name}"' if class_name else ""
        return f"""
      <table{class_attr} style="border-collapse:collapse;width:100%;max-width:860px;font-size:11px">
        <thead>
          <tr>
            <th rowspan="2" style="{group_header};background:#173f5f;min-width:100px">유종</th>
            {''.join(groups)}
          </tr>
          <tr>{''.join(date_cells[start:stop])}</tr>
        </thead>
        <tbody>{''.join(rows)}</tbody>
      </table>
        """

    summary = summary_table(group_cells, 0, len(date_cells), "summary-wide" if browser_layout else "")
    if browser_layout:
        spans = [len(group) for group in (history, daily) if group]
        start = 0
        for group, span in zip(group_cells, spans):
            summary += summary_table([group], start, start + span, "summary-mobile")
            start += span
    chart = build_trend_chart_html(history, daily)
    diesel_chart = build_tianjin_diesel_chart_html(diesel_history or [])
    return f"""
    <div style="font-family:Arial,'Malgun Gothic',sans-serif;color:#172b4d;max-width:900px">
      <p style="margin-top:0;color:#607080">Released Date: {released_date.strftime('%Y/%m/%d') if released_date else '-'}</p>
      {chart}
      <h3>가격 요약</h3>
      {summary}
      <p style="color:#607080;font-size:12px;line-height:1.6">
        출처: EIA (Brent 및 WTI 현물), Opinet (Dubai 현물 평가가격){', ' + escape(diesel_source_label) if diesel_source_label else ''}.
      </p>
      {diesel_chart}
    </div>
    """
