import copy
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from qos import backtest, config, engine, fundamentals, indicators, live, strategy
from qos.data import demo, prices, sec
from qos.market import Stock
from qos.screener import screen
from qos.store import Bar, Store


def bars(rows):
    """rows: [(date, open, high, low, close)]"""
    return [Bar(d, o, h, l, c, 1e6, c) for d, o, h, l, c in rows]


def cfg(**risk):
    out = copy.deepcopy(config.DEFAULT)
    out["costs"] = {"per_share": 0, "min_commission": 0, "slippage_bps": 0}
    out["risk"].update(risk)
    return out


def holding(stop, qty=10, entry=100.0):
    account = engine.new_account(10000)
    account["positions"]["X"] = {"qty": qty, "entry": entry, "date": "2024-01-02", "stop": stop,
                                 "high": entry, "risk": 8.0, "fee": 0}
    return account


def demo_market():
    store = Store(":memory:")
    demo.load(store)
    make = lambda s: Stock(s, store.bars(s), store.facts(s))
    out = {s: make(s) for s in demo.SYMBOLS}, make("SPY")
    store.close()  # 数据已经读进内存；不关的话会在别的线程里被回收
    return out


def demo_cfg():
    return config.merge(config.DEFAULT, {"universe": demo.SYMBOLS})


class Discipline(unittest.TestCase):
    def test_stop_fills_at_stop(self):
        stock = Stock("X", bars([("2024-01-03", 100, 101, 90, 95)]))
        account = holding(stop=92)
        engine.step(account, {"X": stock}, "2024-01-03", cfg())
        self.assertEqual(account["trades"][0]["exit"], 92)
        self.assertEqual(account["trades"][0]["reason"], "stop")
        self.assertIn("X", account["cooldown"])

    def test_gap_down_fills_at_open_not_stop(self):
        stock = Stock("X", bars([("2024-01-03", 80, 85, 78, 82)]))
        account = holding(stop=92)
        engine.step(account, {"X": stock}, "2024-01-03", cfg())
        self.assertEqual(account["trades"][0]["exit"], 80)

    def test_trailing_stop_only_moves_up(self):
        stock = Stock("X", bars([("2024-01-03", 130, 151, 129, 150), ("2024-01-04", 140, 141, 125, 126)]))
        account = holding(stop=92)
        engine.step(account, {"X": stock}, "2024-01-03", cfg())
        self.assertAlmostEqual(account["positions"]["X"]["stop"], 120)
        engine.step(account, {"X": stock}, "2024-01-04", cfg())
        self.assertAlmostEqual(account["positions"]["X"]["stop"], 120)

    def test_no_chasing(self):
        stock = Stock("X", bars([("2024-01-03", 110, 112, 108, 111)]))
        account = engine.new_account(10000)
        account["orders"] = [{"side": "BUY", "symbol": "X", "qty": 10, "limit": 103}]
        engine.step(account, {"X": stock}, "2024-01-03", cfg())
        self.assertEqual(account["positions"], {})

    def test_drawdown_halts_new_buys(self):
        account = engine.new_account(100000)
        engine.check_drawdown(account, 80000, "2024-01-03", cfg())
        self.assertEqual(account["halt_until"], "2024-02-02")
        stocks, bench = demo_market()
        account["halt_until"] = "9999-01-01"
        actions = engine.decide(account, stocks, bench, bench.dates[-1], demo_cfg())
        self.assertEqual([a for a in actions if a["side"] == "BUY"], [])

    def test_position_size_respects_risk_and_cap(self):
        result = backtest.run(*demo_market(), demo_cfg())
        stocks, bench = demo_market()
        seen = 0
        for day in bench.dates[400::5]:
            for a in engine.decide(engine.new_account(100000), stocks, bench, day, demo_cfg()):
                seen += 1
                self.assertLessEqual(a["qty"] * a["price"] * 0.08, 1000 + 1e-6)
                self.assertLessEqual(a["qty"] * a["limit"], 15000 + 1e-6)
        self.assertGreater(seen, 0)
        self.assertTrue(result["account"]["trades"])

    def test_config_refuses_no_stop(self):
        with self.assertRaises(ValueError):
            config.validate(config.merge(config.DEFAULT, {"risk": {"stop_pct": 0}}))
        with self.assertRaises(ValueError):
            config.validate(config.merge(config.DEFAULT, {"risk": {"stop_pc": 0.1}}))


class NoLookahead(unittest.TestCase):
    def test_truncated_history_gives_same_decisions(self):
        """把某天之后的数据全删掉，那天的决策必须一模一样。"""
        stocks, bench = demo_market()
        for day in bench.dates[500::97]:
            cut = lambda s: Stock(s.symbol, [b for b in s.bars if b.date <= day],
                                  [f for f in s.facts if f["filed"] <= day])
            account = engine.new_account(100000)
            full = engine.decide(account, stocks, bench, day, demo_cfg())
            short = engine.decide(account, {k: cut(v) for k, v in stocks.items()}, cut(bench), day,
                                  demo_cfg())
            self.assertEqual(full, short, day)

    def test_unfinished_week_is_ignored(self):
        days = ["2024-01-02", "2024-01-05", "2024-01-08", "2024-01-09", "2024-01-12"]
        stock = Stock("X", bars([(d, 1, 1, 1, i + 1) for i, d in enumerate(days)]))
        self.assertEqual(stock.last_closed("W", "2024-01-09"), 0)
        self.assertEqual(stock.last_closed("W", "2024-01-12"), 1)

    def test_facts_only_after_filing(self):
        facts = demo.facts(3)
        before = fundamentals.ttm(facts, "revenue", "2020-02-14")
        after = fundamentals.ttm(facts, "revenue", "2020-02-16")
        self.assertNotEqual(before, after)


class Fundamentals(unittest.TestCase):
    def fact(self, start, end, filed, val, metric="revenue"):
        return dict(metric=metric, start=start, end=end, filed=filed, val=val)

    def test_ttm_from_annual_and_ytd(self):
        facts = [self.fact("2022-01-01", "2022-06-30", "2022-08-01", 40),
                 self.fact("2022-01-01", "2022-12-31", "2023-02-01", 100),
                 self.fact("2023-01-01", "2023-06-30", "2023-08-01", 60)]
        self.assertEqual(fundamentals.ttm(facts, "revenue", "2023-09-01"), 120)

    def test_stale_tag_is_missing_data_even_with_old_quarters(self):
        facts = [self.fact("2013-01-01", "2013-06-30", "2013-08-01", 40),
                 self.fact("2013-01-01", "2013-12-31", "2014-02-01", 100),
                 self.fact("2014-01-01", "2014-06-30", "2014-08-01", 60)]
        self.assertIsNone(fundamentals.ttm(facts, "revenue", "2024-09-01"))

    def test_eps_adjusts_for_later_split(self):
        facts = [self.fact("2022-01-01", "2022-12-31", "2023-02-01", 8, "eps")]
        value = fundamentals.ttm(facts, "eps", "2023-09-01", splits=[("2023-06-01", 4)],
                                 per_share=True)
        self.assertEqual(value, 2)

    def stock(self, facts, start, end):
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        days = [(first + timedelta(n)).isoformat() for n in range((last - first).days + 1)]
        return Stock("X", bars([(d, 10, 10, 10, 10) for d in days]), facts)

    def test_cached_growth_does_not_depend_on_first_call(self):
        # 2023-12-31 那天起，上年年报才进入"一年前"的窗口；同月更早的调用不能把结果带过来。
        facts = [self.fact("2022-01-01", "2022-12-31", "2023-02-01", 100),
                 self.fact("2023-01-01", "2023-12-31", "2023-12-01", 150)]
        stock = self.stock(facts, "2023-12-01", "2023-12-31")
        self.assertIsNone(stock.metrics("2023-12-30")["revenue_growth"])
        self.assertAlmostEqual(stock.metrics("2023-12-31")["revenue_growth"], 0.5)

    def test_cached_values_expire_on_the_right_day(self):
        facts = [self.fact("2022-01-01", "2022-12-31", "2023-02-01", 100)]
        stock = self.stock(facts, "2024-04-01", "2024-04-30")
        self.assertEqual(stock.metrics("2024-04-04")["revenue_ttm"], 100)
        self.assertIsNone(stock.metrics("2024-04-05")["revenue_ttm"])

    def test_cache_matches_direct_snapshot_every_day(self):
        facts = demo.facts(3)
        stock = self.stock(facts, "2018-01-01", "2023-12-31")
        wrong = [d for d in stock.dates
                 if any(stock.metrics(d)[k] != v
                        for k, v in fundamentals.snapshot(facts, (), d).items())]
        self.assertEqual(wrong, [])

    def test_sec_parse(self):
        item = {"start": "2022-01-01", "end": "2022-12-31", "filed": "2023-02-01", "val": 5,
                "form": "10-K"}
        payload = {"facts": {"us-gaap": {"Revenues": {"units": {"USD": [item]}}}}}
        self.assertEqual(sec.parse_facts(payload)[0]["metric"], "revenue")


class Data(unittest.TestCase):
    def test_partial_day_is_dropped(self):
        ts = int(datetime(2024, 1, 3, 14, 30, tzinfo=timezone.utc).timestamp())
        payload = {"chart": {"result": [{
            "meta": {"gmtoffset": -18000}, "timestamp": [ts],
            "indicators": {"quote": [{k: [1] for k in ("open", "high", "low", "close", "volume")}],
                           "adjclose": [{"adjclose": [1]}]}}]}}
        during = datetime(2024, 1, 3, 17, 0, tzinfo=timezone.utc)
        after = datetime(2024, 1, 3, 22, 0, tzinfo=timezone.utc)
        self.assertEqual(prices.parse_yahoo(payload, during)[0], [])
        self.assertEqual(len(prices.parse_yahoo(payload, after)[0]), 1)

    def test_empty_download_keeps_old_data(self):
        store = Store(":memory:")
        store.save_prices("X", bars([("2024-01-02", 1, 1, 1, 1)]))
        with self.assertRaises(ValueError):
            store.save_prices("X", [])
        self.assertEqual(len(store.bars("X")), 1)


class Strategy(unittest.TestCase):
    def test_ema_cross_follows_trend(self):
        rows = [("2024-%02d-%02d" % (m, d), 1, 1, 1, m * 40 + d)
                for m in range(1, 4) for d in range(1, 29) if date(2024, m, d).weekday() < 5]
        stock = Stock("X", bars(rows))
        self.assertIs(strategy.evaluate(config.DEFAULT["strategy"]["entry"][0], stock, rows[-1][0]), True)

    def test_ema_and_resample(self):
        self.assertEqual(indicators.ema([1, 2], 3), [1, 1.5])
        self.assertEqual(indicators.resample(["2024-01-31", "2024-02-01"], [1, 2], "M")[1], [1, 2])

    def test_screener_drops_missing_data(self):
        stock = Stock("X", bars([("2024-01-02", 1, 1, 1, 1)]))
        self.assertEqual(screen({"X": stock}, "2024-01-02", config.DEFAULT["screen"]), [])


class Workflow(unittest.TestCase):
    def test_plan_approve_fill_and_expiry(self):
        stocks, bench = demo_market()
        conf = demo_cfg()
        for cutoff in range(400, 1400, 5):
            day = bench.dates[cutoff]
            if engine.decide(engine.new_account(conf["initial_cash"]), stocks, bench, day, conf):
                break
        cut = lambda s, d: Stock(s.symbol, [b for b in s.bars if b.date <= d], s.facts)
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "q.db")
            at = lambda d: ({k: cut(v, d) for k, v in stocks.items()}, cut(bench, d))
            account = live.sync_paper(store, *at(day), conf)
            plan_id, asof, actions = live.make_plan(store, account, *at(day), conf)
            self.assertTrue(actions)
            self.assertEqual(account["positions"], {})
            with self.assertRaises(ValueError):
                live.check_approvable(store.plan(plan_id), today=date(2035, 1, 1))
            live.approve_paper(store, conf, store.plan(plan_id))
            with self.assertRaises(ValueError):  # 不能重复下单
                live.check_approvable(store.plan(plan_id), today=date.fromisoformat(asof))
            account = live.sync_paper(store, *at(bench.dates[cutoff + 1]), conf)
            self.assertTrue(account["positions"] or account["trades"])


if __name__ == "__main__":
    unittest.main()
