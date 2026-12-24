"""现金利息和税只是另算一份，不改默认口径和买卖。"""
import unittest

from qos import backtest
from tests.test_core import demo_cfg, demo_market


def result(curve, idle, trades=(), unrealized=0.0, bench=None):
    return {"account": {"equity": curve, "trades": list(trades)}, "idle": idle,
            "unrealized": unrealized, "benchmark": bench or [[d, v] for d, v in curve]}


FLAT = [["2020-12-30", 1000.0], ["2020-12-31", 1000.0], ["2021-01-04", 1000.0]]


class Adjusted(unittest.TestCase):
    def test_nothing_asked_nothing_changes(self):
        run = backtest.run(*demo_market(), demo_cfg())
        ours, theirs = backtest.adjusted(run)
        for key in ("cagr", "max_drawdown", "sharpe", "total_return"):
            self.assertAlmostEqual(ours[key], run["stats"][key])
            self.assertAlmostEqual(theirs[key], run["benchmark_stats"][key])

    def test_idle_cash_earns_interest_and_negative_rates_do_not_charge(self):
        ours, _ = backtest.adjusted(result(FLAT, [1.0, 0.5, 0.0]), [("2020-01-01", 25.2)])
        self.assertAlmostEqual(ours["total_return"], (1 + 0.001) * (1 + 0.0005) - 1, places=9)
        ours, _ = backtest.adjusted(result(FLAT, [1.0, 1.0, 1.0]), [("2020-01-01", -1.0)])
        self.assertEqual(ours["total_return"], 0)

    def test_tax_is_yearly_with_loss_carry_and_benchmark_pays_once(self):
        trades = [{"exit_date": "2020-12-31", "pnl": -100.0},
                  {"exit_date": "2021-01-04", "pnl": 150.0}]
        bench = [[FLAT[0][0], 1000.0], [FLAT[1][0], 1100.0], [FLAT[2][0], 1200.0]]
        ours, theirs = backtest.adjusted(result(FLAT, [0, 0, 0], trades, bench=bench), tax=0.2)
        self.assertAlmostEqual(ours["total_return"], -0.2 * 50 / 1000)
        self.assertAlmostEqual(theirs["total_return"], 0.2 - 0.2 * 200 / 1000)

    def test_open_gains_are_taxed_at_the_end(self):
        ours, _ = backtest.adjusted(result(FLAT, [0, 0, 0], unrealized=100.0), tax=0.5)
        self.assertAlmostEqual(ours["total_return"], -0.05)


if __name__ == "__main__":
    unittest.main()
