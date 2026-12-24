"""防守开关和核心仓：开关默认关闭且只收紧；核心仓规则不偷看未来。"""
import unittest

from qos import compare, config, engine, strategy
from qos.market import Stock
from qos.store import Bar
from tests.test_core import demo_cfg
from tests.test_rules import market, on


def account_with(trades=(), peak=100000, cash=100000):
    account = engine.new_account(cash)
    account["peak"] = peak
    account["trades"] = [{"pnl": p} for p in trades]
    return account


def first_buys(conf, account):
    stocks, bench = market()
    for day in bench.dates[300:]:
        out = engine.decide(account, stocks, bench, day, demo_cfg())
        if out:
            return out, engine.decide(account, stocks, bench, day, conf)
    raise AssertionError("演示数据里没有买单")


class Switches(unittest.TestCase):
    def test_off_by_default(self):
        for key in ("regime_exit", "drawdown_scaling", "loss_streak"):
            self.assertIsNone(config.DEFAULT["risk"][key])
            self.assertIn(key, compare.RISK_SWITCHES)

    def test_loss_streak_halves_until_a_win(self):
        risk = {"loss_streak": 3}
        self.assertEqual(engine.size_factor(account_with([-1, -1]), 100000, risk), 1.0)
        self.assertEqual(engine.size_factor(account_with([5, -1, -1, -1]), 100000, risk), 0.5)
        self.assertEqual(engine.size_factor(account_with([-1, -1, -1, 5]), 100000, risk), 1.0)
        plain, cut = first_buys(on(loss_streak=3), account_with([-1, -1, -1]))
        self.assertLessEqual(cut[0]["qty"], plain[0]["qty"] // 2 + 1)

    def test_drawdown_scaling_steps_every_ten_percent(self):
        risk = {"drawdown_scaling": True}
        for value, factor in ((95000, 1.0), (90000, 0.8), (80000, 0.64)):
            self.assertAlmostEqual(engine.size_factor(account_with(), value, risk), factor)

    def test_regime_exit_sells_only_when_market_is_weak(self):
        stocks, bench = market()
        conf, states = on(regime_exit=True), set()
        symbol = sorted(stocks)[0]
        for day in bench.dates[300::5]:
            account = engine.new_account(100000)
            account["positions"][symbol] = {"qty": 1, "entry": 1, "date": day, "stop": 0,
                                            "high": 1, "risk": 1, "fee": 0}
            weak = strategy.evaluate(conf["regime"], bench, day) is False
            out = engine.decide(account, stocks, bench, day, conf)
            self.assertEqual(any(a["reason"] == "regime" for a in out), weak)
            states.add(weak)
        self.assertEqual(states, {True, False})

    def test_bad_values_are_rejected(self):
        for risk in ({"loss_streak": 0}, {"loss_streak": 1.5}, {"regime_exit": 1}):
            with self.assertRaises(ValueError):
                config.validate(on(**risk))
        with self.assertRaises(ValueError):
            config.validate(config.merge(on(regime_exit=True), {"regime": None}))


def trend(*monthly):
    """每月一根（月末日期），价格按给定序列。"""
    days = ["%d-%02d-%02d" % (2023 + i // 12, i % 12 + 1, 28) for i in range(len(monthly))]
    return Stock("X", [Bar(d, p, p, p, p, 0, p) for d, p in zip(days, monthly)])


class Core(unittest.TestCase):
    ASOF = "2024-03-15"  # 3 月没走完，用 2 月末

    def assets(self, us, intl, cash=1.0):
        line = lambda g: trend(*[100 * g ** i for i in range(14)])
        return {"us": line(us), "intl": line(intl), "bond": line(1.0), "cash": line(cash)}

    def test_all_in_us_when_us_leads(self):
        self.assertEqual(strategy.core_weights(self.assets(1.02, 1.01), self.ASOF), {"us": 1.0})

    def test_intl_leads(self):
        weights = strategy.core_weights(self.assets(1.01, 1.02), self.ASOF)
        self.assertAlmostEqual(weights["intl"], 1 / 3)
        self.assertAlmostEqual(weights["us"], 2 / 3)

    def test_downtrend_moves_two_thirds_to_bonds(self):
        weights = strategy.core_weights(self.assets(0.98, 0.99), self.ASOF)
        self.assertAlmostEqual(weights["bond"], 2 / 3)
        self.assertAlmostEqual(weights["us"], 1 / 3)

    def test_short_history_gives_nothing(self):
        self.assertIsNone(strategy.core_weights(self.assets(1.02, 1.01), "2023-06-15"))

    def test_missing_month_or_stale_asset_gives_nothing(self):
        full = self.assets(1.02, 1.01)
        gap = dict(full, intl=Stock("X", [b for b in full["intl"].bars if b.date != "2023-08-28"]))
        stale = dict(full, bond=Stock("X", full["bond"].bars[:11]))
        self.assertIsNone(strategy.core_weights(gap, self.ASOF))
        self.assertIsNone(strategy.core_weights(stale, self.ASOF))

    def test_no_lookahead(self):
        full = self.assets(1.02, 1.01)
        crashed = dict(full, us=trend(*[100 * 1.02 ** i for i in range(14)], 1.0))
        self.assertEqual(strategy.core_weights(full, self.ASOF),
                         strategy.core_weights(crashed, self.ASOF))


if __name__ == "__main__":
    unittest.main()
