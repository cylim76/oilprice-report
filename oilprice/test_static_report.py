from datetime import date, timedelta
from decimal import Decimal
from unittest import TestCase

from .models import BENCHMARKS, DailyPrice
from .static_report import parse_eia_history, parse_public_diesel_history, select_report_rows


class StaticReportTest(TestCase):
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
