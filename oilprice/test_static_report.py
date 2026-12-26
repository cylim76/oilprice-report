from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

from .models import BENCHMARKS, DailyPrice, DieselPriceEvent
from .static_report import _diesel_rows, _weekly_change, parse_eia_history, parse_public_diesel_history, render_page, select_report_rows


class StaticReportTest(TestCase):
    @patch("oilprice.static_report.TianjinDieselSource.fetch_history")
    def test_weekly_summary_uses_latest_diesel_independently_of_brent(self, fetch):
        friday = date(2026, 12, 18)
        previous_friday = friday - timedelta(weeks=1)
        report_day = date(2026, 12, 26)
        week = {"week_end_date": friday, "brent": Decimal("88"), "brent_price_date": friday, "wti": Decimal("200")}
        history = [
            {"week_end_date": previous_friday, "brent": Decimal("80"),
             "brent_price_date": previous_friday, "wti": Decimal("100")},
            week,
        ]
        def prices(dates):
            return {day: DieselPriceEvent(day, Decimal("7.46" if day == report_day else "7.69"), None)
                    for day in dates}

        fetch.side_effect = prices
        diesel, _ = _diesel_rows(history, report_day)
        self.assertIn(date(2026, 12, 19), fetch.call_args.args[0])
        self.assertEqual([row["week_end_date"] for row in diesel], [previous_friday, friday, report_day])
        html = render_page(week, history, [], report_day, diesel, datetime(2026, 12, 26),
                           diesel_source_label="", incomplete_diesel=False)
        brent_line = '<strong>국제유가(Brent) :</strong> <span class="quote up"><strong>88.00 USD/BBL</strong>, <span>전주 대비 10.0% (8.00) 상승'
        diesel_line = '<strong>천진경유(0#경유):</strong> <span class="quote down"><strong>7.46RMB/L</strong>, <span>전주 대비 3.0% (0.23) 하락'
        self.assertEqual(html.count('class="mobile-chart"'), 2)
        self.assertNotIn("trend-scroll", html)
        self.assertIn('height="320" font-size="11"', html)
        self.assertIn('height="270" font-size="11"', html)
        self.assertLess(html.index(brent_line), html.index(diesel_line))
        self.assertLess(html.index(diesel_line), html.index("Released Date:"))

        week["brent_price_date"] = friday - timedelta(days=1)
        html = render_page(week, history, [], report_day, diesel, datetime(2026, 12, 26),
                           diesel_source_label="", incomplete_diesel=False)
        self.assertIn('<strong>국제유가(Brent) :</strong> <span class="quote neutral"><strong>88.00 USD/BBL</strong>, <span>전주 대비 비교 불가', html)

        diesel[-1]["previous_week_value"] = Decimal("7.46")
        html = render_page(week, history, [], report_day, diesel, datetime(2026, 12, 26),
                           diesel_source_label="", incomplete_diesel=False)
        self.assertIn('천진경유(0#경유):</strong> <span class="quote neutral"><strong>7.46RMB/L</strong>, <span>변동없음', html)

        html = render_page(week, history, [], report_day, [], datetime(2026, 12, 26),
                           diesel_source_label="", incomplete_diesel=True)
        self.assertIn('천진경유(0#경유):</strong> <span class="quote neutral"><strong>가격 확인 불가</strong>, <span>전주 대비 비교 불가', html)

    def test_weekly_change_handles_flat_and_missing_prices(self):
        self.assertEqual(_weekly_change(Decimal("8"), Decimal("7.5")), "전주 대비 6.7% (0.50) 상승")
        self.assertEqual(_weekly_change(Decimal("8"), Decimal("8")), "변동없음")
        self.assertEqual(_weekly_change(Decimal("8"), None), "전주 대비 비교 불가")

    def test_public_diesel_history_pairs_values_with_effective_dates(self):
        raw = b"""dates.push('2026-12-11'); prices.push(7.69); changes.push(0);
                   dates.push('2026-11-27'); prices.push(7.69); changes.push(-0.37);
                   unrelatedDates.push('2026-12-16');"""
        events = parse_public_diesel_history(raw)
        self.assertEqual([event.effective_date for event in events], [date(2026, 11, 27), date(2026, 12, 11)])
        self.assertEqual(events[0].price_cny_l, Decimal("7.69"))
        self.assertEqual(events[0].change_cny_l, Decimal("-0.37"))

    def test_public_eia_history_keeps_dates_across_new_year(self):
        raw = b"<tr><td>&nbsp;2025 Dec-29 to Jan- 2</td><td>70.23</td><td>71.00</td>" \
              b"<td>-</td><td>NA</td><td>71.78</td></tr>"
        records = parse_eia_history(raw, "RBRTE", date(2025, 12, 30), date(2026, 1, 2))
        self.assertEqual([(row.price_date, row.value) for row in records], [
            (date(2025, 12, 30), Decimal("71.00")), (date(2026, 1, 2), Decimal("71.78")),
        ])

    def test_latest_week_waits_for_unpublished_friday_then_uses_prior_quote(self):
        friday = date(2026, 12, 11)
        records = [DailyPrice(day, name, Decimal("70"), name)
                   for day in (friday - timedelta(days=7), friday - timedelta(days=1))
                   for name in BENCHMARKS]
        week, _history, daily = select_report_rows(records, friday)
        self.assertEqual(week["week_end_date"], friday - timedelta(days=7))
        self.assertEqual(daily[-1]["price_date"], friday - timedelta(days=1))

        monday = friday + timedelta(days=3)
        records.extend(DailyPrice(monday, name, Decimal("71"), name) for name in BENCHMARKS)
        week, _history, daily = select_report_rows(records, monday)
        self.assertEqual(week["week_end_date"], friday)
        self.assertEqual(week["dubai_status"], "PRIOR_DAY_FALLBACK")
        self.assertEqual(week["dubai_price_date"], friday - timedelta(days=1))
        self.assertEqual(daily[0]["price_date"], monday)
