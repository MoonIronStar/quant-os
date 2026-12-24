"""美股休市日：节日前的最后一个交易日就算收周、收月，且不偷看未来。"""
import unittest
from datetime import date

from qos import indicators, nyse
from qos.market import Stock
from qos.store import Bar


def stock(*days):
    return Stock("X", [Bar(d, 1, 1, 1, i + 1, 0, i + 1) for i, d in enumerate(days)])


class Holidays(unittest.TestCase):
    def test_published_2026_and_2027_calendars(self):
        expected = {
            2026: "01-01 01-19 02-16 04-03 05-25 06-19 07-03 09-07 11-26 12-25",
            2027: "01-01 01-18 02-15 03-26 05-31 06-18 07-05 09-06 11-25 12-24",
        }
        for year, days in expected.items():
            self.assertEqual(sorted(d.strftime("%m-%d") for d in nyse.holidays(year)), days.split())

    def test_saturday_new_year_is_not_moved_to_december(self):
        self.assertNotIn(date(2021, 12, 31), nyse.holidays(2021))
        self.assertNotIn(date(2022, 1, 1), nyse.holidays(2022))
        self.assertTrue(indicators.period_closed("2021-12-31", "M"))

    def test_week_and_month_close_before_a_holiday(self):
        self.assertTrue(indicators.period_closed("2026-12-24", "W"))   # 周五圣诞
        self.assertTrue(indicators.period_closed("2024-03-28", "M"))   # 耶稣受难日 + 周末
        self.assertTrue(indicators.period_closed("2021-05-28", "M"))   # 5 月 31 日休市
        self.assertFalse(indicators.period_closed("2026-12-23", "W"))
        self.assertFalse(indicators.period_closed("2024-03-27", "M"))

    def test_holiday_week_is_used_on_the_last_session(self):
        days = ["2026-12-14", "2026-12-18", "2026-12-21", "2026-12-24"]
        self.assertEqual(stock(*days).last_closed("W", "2026-12-24"), 1)
        self.assertEqual(stock(*days).last_closed("W", "2026-12-23"), 0)
        longer = stock(*days, "2026-12-28")
        self.assertEqual(longer.last_closed("W", "2026-12-24"), 1)

    def test_never_uses_a_bar_after_asof(self):
        """就算日历认为收周了，而数据里同一周后面还有 K 线，也不能用它。"""
        s = stock("2026-12-18", "2026-12-24", "2026-12-25")
        self.assertEqual(s.last_closed("W", "2026-12-24"), 0)


if __name__ == "__main__":
    unittest.main()
