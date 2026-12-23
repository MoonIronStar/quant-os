import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from qos import backtest, cli, compare, report
from qos.data import demo
from qos.market import Stock
from qos.store import Bar, Store
from tests.test_core import demo_cfg, demo_market

TWO = {"快": compare.PRESETS["周线EMA3/5不看大盘"], "慢": compare.PRESETS["周线EMA10/20"]}


class Metrics(unittest.TestCase):
    def test_yearly_compounds_to_total(self):
        curve = [["2020-12-30", 100], ["2020-12-31", 110], ["2021-01-04", 99], ["2021-12-31", 121]]
        years = backtest.yearly(curve)
        self.assertEqual([y for y, _ in years], ["2020", "2021"])
        self.assertAlmostEqual(years[0][1], 0.10)
        self.assertAlmostEqual(years[1][1], 0.10)

    def test_exposure_is_between_zero_and_one(self):
        result = backtest.run(*demo_market(), demo_cfg())
        self.assertTrue(0 < result["stats"]["exposure"] < 1)
        self.assertEqual(result["benchmark_stats"]["exposure"], 1.0)

    def test_exposure_is_zero_without_trades(self):
        cfg = demo_cfg()
        cfg["screen"]["filters"] = [{"field": "revenue_ttm", "op": ">", "value": 1e18}]
        self.assertEqual(backtest.run(*demo_market(), cfg)["stats"]["exposure"], 0)


class Variants(unittest.TestCase):
    def test_current_config_first_and_not_duplicated(self):
        names = [n for n, _ in compare.variants(demo_cfg())]
        self.assertEqual(names[0], compare.CURRENT)
        self.assertNotIn("周线EMA3/5", names)  # 和默认配置一模一样

    def test_risk_cannot_be_changed(self):
        with self.assertRaises(ValueError):
            compare.variants(demo_cfg(), {"赌": {"risk": {"stop_pct": 0.4}}})

    def test_optional_stricter_switches_can_be_compared(self):
        rules = dict(compare.variants(demo_cfg(), {"严": {"risk": {
            "atr_multiple": 2.0, "max_per_industry": 2, "earnings_blackout_days": 10}}}))
        self.assertEqual(rules["严"]["risk"]["atr_multiple"], 2.0)
        self.assertEqual(rules["严"]["risk"]["stop_pct"], demo_cfg()["risk"]["stop_pct"])
        self.assertIsNone(rules[compare.CURRENT]["risk"]["atr_multiple"])

    def test_no_other_risk_or_cost_key_can_be_changed(self):
        for override in ({"risk": {"atr_multiple": 2, "max_position": 1}},
                         {"risk": {"atr_period": 2}}, {"costs": {"per_share": 0}},
                         {"risk": None}):
            with self.assertRaises(ValueError, msg=override):
                compare.variants(demo_cfg(), {"赌": override})

    def test_regime_is_replaced_not_merged(self):
        rules = dict(compare.variants(demo_cfg(), {"周": {"regime": {
            "type": "ema_cross", "fast": 3, "slow": 5, "timeframe": "W"}}}))
        self.assertNotIn("period", rules["周"]["regime"])


class OutOfSample(unittest.TestCase):
    def test_segments_do_not_overlap(self):
        stocks, bench = demo_market()
        parts = compare.segments(bench.dates, splits=["2022-01-01", "2020-07-01"])
        self.assertEqual([(p[1], p[2], p[3]) for p in parts],
                         [("2020-06-30", "2020-07-01", "2021-12-31"),
                          ("2021-12-31", "2022-01-01", bench.dates[-1])])
        with self.assertRaises(ValueError):
            compare.segments(bench.dates, splits=["2035-01-01"])

    def test_each_row_equals_a_single_backtest(self):
        rules = compare.variants(demo_cfg(), TWO)
        whole = compare.full(*demo_market(), rules)
        for (name, cfg), (_, stats) in zip(rules, whole["rows"]):
            self.assertEqual(stats, backtest.run(*demo_market(), cfg)["stats"], name)

    def test_choice_ignores_data_after_split(self):
        """把分段日之后的行情改得面目全非，训练段指标和挑中的规则必须不变。"""
        stocks, bench = demo_market()
        split = "2021-06-01"
        rules = compare.variants(demo_cfg(), TWO)

        def wreck(s):
            bars = [b if b.date < split else Bar(b.date, 1, 1, 1, 1, b.volume, 1) for b in s.bars]
            return Stock(s.symbol, bars, s.facts, s.splits)

        normal = compare.walk_forward(stocks, bench, rules, [split])[0]
        broken = compare.walk_forward({k: wreck(v) for k, v in stocks.items()}, wreck(bench),
                                      rules, [split])[0]
        self.assertEqual(normal["train"], broken["train"])
        self.assertEqual(normal["chosen"], broken["chosen"])
        self.assertNotEqual(normal["test"], broken["test"])
        best = max(normal["train"]["rows"], key=lambda r: r[1]["sharpe"])[0]
        self.assertEqual(normal["chosen"], best)

    def test_stitched_multiplies_chosen_only(self):
        def fold(ours, bench):
            return {"chosen": "a", "test": {"rows": [("a", {"total_return": ours})],
                                            "benchmark": {"total_return": bench}}}
        ours, bench = report.stitched([fold(0.1, 0.2), fold(0.1, -0.5)])
        self.assertAlmostEqual(ours, 0.21)
        self.assertAlmostEqual(bench, -0.4)


class Command(unittest.TestCase):
    def test_compare_writes_report(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"QOS_HOME": tmp}):
            demo.load(Store(Path(tmp) / "qos.db"))
            conf = Path(tmp) / "c.json"
            conf.write_text(json.dumps({"universe": demo.SYMBOLS}), encoding="utf-8")
            rules = Path(tmp) / "v.json"
            rules.write_text(json.dumps(TWO), encoding="utf-8")
            base = ["--config", str(conf), "compare", "--variants", str(rules)]
            for extra in ([], ["--split", "2020-07-01", "--split", "2022-01-01"]):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(cli.main(base + extra), 0)
                for word in ("只持有SPY", "占用率", "分年收益", "幸存者偏差"):
                    self.assertIn(word, out.getvalue())
                self.assertIn("只持有SPY", (Path(tmp) / "compare.html").read_text(encoding="utf-8"))
            self.assertIn("各检验段连起来", out.getvalue())


if __name__ == "__main__":
    unittest.main()
