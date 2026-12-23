"""可选的时机和标的规则：默认关闭，开启后只收紧，且不偷看未来。"""
import unittest
from datetime import date, timedelta

from qos import backtest, config, engine, report
from qos.data import demo, sec
from qos.market import Stock
from qos.screener import screen
from qos.store import Bar
from tests.test_core import bars, demo_cfg, demo_market

TIGHT = {"atr_multiple": 2.5, "max_per_industry": 2, "earnings_blackout_days": 10}


def market():
    stocks, bench = demo_market()
    for i, symbol in enumerate(sorted(stocks)):
        stocks[symbol].industry = str(i % 2)
    return stocks, bench


def on(**risk):
    return config.merge(demo_cfg(), {"risk": risk})


def buys(conf, every=5):
    stocks, bench = market()
    for day in bench.dates[300::every]:
        out = engine.decide(engine.new_account(100000), stocks, bench, day, conf)
        yield day, stocks, out


class Tighten(unittest.TestCase):
    def test_atr_never_widens_stop_or_grows_position(self):
        plain = {(d, a["symbol"]): a for d, _, out in buys(demo_cfg()) for a in out}
        seen = tighter = 0
        for day, _, out in buys(on(atr_multiple=2.5)):
            for a in out:
                self.assertLessEqual(a["stop_dist"], 0.08 + 1e-12)
                base = plain.get((day, a["symbol"]))
                if base:
                    seen += 1
                    self.assertLessEqual(a["qty"], base["qty"])
                    tighter += a["stop_dist"] < 0.08 - 1e-9 or a["qty"] < base["qty"]
        self.assertGreater(seen, 0)
        self.assertGreater(tighter, 0)

    def test_filled_order_keeps_the_tighter_stop(self):
        stock = Stock("X", bars([("2024-01-03", 100, 101, 99, 100)]))
        for dist, expected in ((0.03, 97), (0.30, 92)):
            account = engine.new_account(10000)
            account["orders"] = [{"side": "BUY", "symbol": "X", "qty": 1, "limit": 103,
                                  "stop_dist": dist}]
            conf = config.merge(config.DEFAULT, {"costs": {"slippage_bps": 0}})
            engine.step(account, {"X": stock}, "2024-01-03", conf)
            self.assertAlmostEqual(account["positions"]["X"]["stop"], expected)

    def test_industry_cap_holds_through_a_backtest(self):
        stocks, bench = market()
        result = backtest.run(stocks, bench, on(max_per_industry=1))
        self.assertTrue(result["account"]["trades"])
        for day, stocks, out in buys(on(max_per_industry=1)):
            industries = [stocks[a["symbol"]].industry for a in out]
            self.assertEqual(len(industries), len(set(industries)), day)

    def test_industry_cap_counts_existing_holdings(self):
        for day, stocks, out in buys(demo_cfg()):
            if len(out) >= 2:
                break
        symbol = out[0]["symbol"]
        for stock in stocks.values():
            stock.industry = "a"
        account = engine.new_account(100000)
        account["positions"][symbol] = {"qty": 1, "entry": 1, "date": day, "stop": 0.0, "high": 1,
                                        "risk": 1, "fee": 0}
        _, bench = market()
        actions = engine.decide(account, stocks, bench, day, on(max_per_industry=1))
        self.assertNotIn("BUY", [a["side"] for a in actions if a["symbol"] != symbol])

    def test_bad_values_are_refused(self):
        for risk in ({"atr_multiple": 0}, {"atr_period": 1}, {"max_per_industry": -1},
                     {"trailing_pct": 1.5}, {"max_drawdown": 1}, {"max_positions": 0}):
            with self.assertRaises(ValueError, msg=risk):
                config.validate(on(**risk))


class Earnings(unittest.TestCase):
    def stock(self):
        return Stock("X", bars([("2024-01-02", 1, 1, 1, 1)]), demo.facts(3))

    def test_blocks_around_last_years_filing_date(self):
        s = self.stock()  # 合成财报每年 2 月 15 日申报
        self.assertTrue(s.report_near("2020-02-10", 10))
        self.assertFalse(s.report_near("2020-03-10", 10))

    def test_no_history_means_do_not_buy(self):
        self.assertTrue(Stock("X", bars([("2024-01-02", 1, 1, 1, 1)])).report_near("2024-01-02", 10))

    def test_restatement_of_old_period_is_not_a_report_date(self):
        facts = demo.facts(3) + [dict(metric="revenue", start="2016-01-01", end="2016-12-31",
                                      filed="2019-06-01", val=1)]
        s = Stock("X", bars([("2024-01-02", 1, 1, 1, 1)]), facts)
        self.assertNotIn(date(2019, 6, 1), s._filing_days())


class PositionLimit(unittest.TestCase):
    def test_unfilled_sell_does_not_let_a_buy_exceed_the_limit(self):
        halted = Stock("H", bars([("2024-01-02", 100, 101, 99, 100)]))
        other = Stock("X", bars([("2024-01-03", 100, 101, 99, 100)]))
        account = engine.new_account(10000)
        account["positions"]["H"] = {"qty": 1, "entry": 100, "date": "2024-01-02", "stop": 92,
                                     "high": 100, "risk": 8, "fee": 0}
        account["orders"] = [{"side": "SELL", "symbol": "H", "qty": 1, "reason": "signal"},
                             {"side": "BUY", "symbol": "X", "qty": 1, "limit": 103}]
        engine.step(account, {"H": halted, "X": other}, "2024-01-03", on(max_positions=1))
        self.assertEqual(list(account["positions"]), ["H"])


class Fields(unittest.TestCase):
    def test_atr(self):
        s = Stock("X", bars([("2024-01-0%d" % i, 10, 11, 9, 10) for i in range(1, 6)]))
        self.assertEqual(s.atr("2024-01-05", 4), 2)
        self.assertIsNone(s.atr("2024-01-04", 4))

    def test_relative_strength_needs_benchmark(self):
        stocks, bench = market()
        rule = {"filters": [{"field": "rs_6m", "op": ">", "value": 0}], "rank": [], "top_n": 9}
        day = bench.dates[-1]
        self.assertEqual(screen(stocks, day, rule), [])
        base = bench.closes[-1] / bench.closes[-127] - 1
        for _, _, m in screen(stocks, day, rule, bench):
            self.assertAlmostEqual(m["rs_6m"], m["momentum_6m"] - base)
            self.assertGreater(m["rs_6m"], 0)

    def test_pe_percentile_is_between_zero_and_one(self):
        stocks, bench = market()
        values = [s.pe_percentile(bench.dates[-1]) for s in stocks.values()]
        self.assertTrue(all(v is not None and 0 <= v <= 1 for v in values))
        self.assertIsNone(stocks["DEMO1"].pe_percentile(bench.dates[100]))

    def test_momentum_that_skips_the_last_month(self):
        days = [b.date for b in demo.series(1, days=260)]
        stock = Stock("X", [Bar(d, 1, 1, 1, i + 1, 0, i + 1) for i, d in enumerate(days)])
        self.assertAlmostEqual(stock.metrics(days[252])["momentum_12_1"], 232 / 1 - 1)
        self.assertIsNone(stock.metrics(days[251])["momentum_12_1"])

    def test_industry_parse(self):
        self.assertEqual(sec.parse_industry({"sic": "3571"}), "35")
        self.assertEqual(sec.parse_industry({}), "")


class NoLookaheadNewRules(unittest.TestCase):
    def test_truncated_history_gives_same_decisions(self):
        conf = on(**TIGHT)
        conf["screen"]["filters"] += [{"field": "rs_6m", "op": ">", "value": -0.2},
                                      {"field": "pe_percentile", "op": "<=", "value": 0.9},
                                      {"field": "volatility_3m", "op": "<", "value": 1.0},
                                      {"field": "momentum_12_1", "op": ">", "value": -0.5},
                                      {"field": "dist_52w_high", "op": ">", "value": -0.5}]
        stocks, bench = market()
        found = 0
        for day in bench.dates[500::31]:
            def cut(s):
                return Stock(s.symbol, [b for b in s.bars if b.date <= day],
                             [f for f in s.facts if f["filed"] <= day], industry=s.industry)
            account = engine.new_account(100000)
            full = engine.decide(account, stocks, bench, day, conf)
            short = engine.decide(account, {k: cut(v) for k, v in stocks.items()}, cut(bench), day,
                                  conf)
            self.assertEqual(full, short, day)
            found += len(full)
        self.assertGreater(found, 0)


class ExitReasons(unittest.TestCase):
    def test_breakdown_adds_up(self):
        result = backtest.run(*market(), demo_cfg())
        rows = result["stats"]["by_reason"]
        self.assertEqual(sum(r[1] for r in rows), result["stats"]["trades"])
        self.assertAlmostEqual(sum(r[3] for r in rows),
                               sum(t["pnl"] for t in result["account"]["trades"]))
        self.assertEqual(len(report.reason_table(result["stats"])), len(rows) + 1)


if __name__ == "__main__":
    unittest.main()
