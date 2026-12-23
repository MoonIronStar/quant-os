"""数据进库前的把关：营收取总额、垃圾 K 线丢掉、过期的数字当缺数据。"""
import unittest
from datetime import datetime, timezone

from qos import fundamentals
from qos.data import prices, sec


def payload(**concepts):
    """concepts: 标签名=[(start, end, filed, val)]。"""
    return {"facts": {"us-gaap": {name: {"units": {"USD": [
        {"form": "10-Q", "start": s, "end": e, "filed": f, "val": v} for s, e, f, v in rows]}}
        for name, rows in concepts.items()}}}


Q = ("2018-01-01", "2018-03-31", "2018-04-30")


def revenue(**concepts):
    facts = sec.parse_facts(payload(**{k: [Q + (v,)] for k, v in concepts.items()}))
    return [f["val"] for f in facts if f["metric"] == "revenue"]


class Revenue(unittest.TestCase):
    def test_contract_revenue_is_only_part_of_a_bank_or_insurer(self):
        self.assertEqual(revenue(RevenueFromContractWithCustomerExcludingAssessedTax=30,
                                 Revenues=100), [100])

    def test_mistagged_subtotal_does_not_beat_the_total(self):
        self.assertEqual(revenue(RevenueFromContractWithCustomerExcludingAssessedTax=100,
                                 Revenues=10), [100])

    def test_bank_and_utility_totals_are_recognised(self):
        self.assertEqual(revenue(RevenuesNetOfInterestExpense=7), [7])
        self.assertEqual(revenue(RegulatedAndUnregulatedOperatingRevenue=8), [8])

    def test_old_goods_and_services_tags_are_added_up(self):
        self.assertEqual(revenue(SalesRevenueGoodsNet=60, SalesRevenueServicesNet=40), [100])
        self.assertEqual(revenue(SalesRevenueGoodsNet=60), [60])
        self.assertEqual(revenue(SalesRevenueGoodsNet=60, Revenues=110), [110])

    def test_other_metrics_keep_tag_priority(self):
        facts = sec.parse_facts(payload(NetIncomeLoss=[Q + (5,)], ProfitLoss=[Q + (9,)]))
        self.assertEqual([f["val"] for f in facts], [5])


class Balance(unittest.TestCase):
    FACTS = [{"metric": "equity", "start": "", "end": "2018-12-31", "filed": "2019-02-01", "val": 1}]

    def test_stale_balance_sheet_is_missing_data(self):
        self.assertEqual(fundamentals.latest(self.FACTS, "equity", "2020-04-04"), 1)
        self.assertIsNone(fundamentals.latest(self.FACTS, "equity", "2020-04-05"))
        self.assertIn("2020-04-05", fundamentals.change_dates(self.FACTS))


class Bars(unittest.TestCase):
    def test_zero_prices_are_dropped(self):
        quote = {"open": [0.0, 10.0], "high": [11.0, 11.0], "low": [9.0, 9.0],
                 "close": [10.0, 10.0], "volume": [40, 0]}
        result = {"meta": {}, "timestamp": [1704205800, 1704292200], "indicators": {
            "quote": [quote], "adjclose": [{"adjclose": [10.0, 10.0]}]}}
        bars, _ = prices.parse_yahoo({"chart": {"result": [result]}},
                                     datetime(2024, 2, 1, tzinfo=timezone.utc))
        self.assertEqual([b.date for b in bars], ["2024-01-03"])


if __name__ == "__main__":
    unittest.main()
