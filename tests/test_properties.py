"""随机行情、随机配置下引擎必须守住的不变量。种子固定，失败时能复现。"""
import os
import random
import unittest
from datetime import date, timedelta

from qos import backtest, config, engine, live
from qos.market import Stock
from qos.store import Bar, Store

SEEDS = range(int(os.environ.get("QOS_FUZZ_SEEDS", "12")))


def walk(rng, days, gaps):
    price, out = rng.uniform(20, 200), []
    for day in days:
        open_ = price * (1 + rng.gauss(0, 0.01))
        if rng.random() < 0.01:
            open_ *= rng.uniform(0.7, 1.25)  # 跳空
        price = max(5.0, open_ * (1 + rng.gauss(0.001, 0.025)))
        open_ = max(5.0, open_)
        if rng.random() >= gaps:  # 停牌：这天没有 K 线
            high = max(open_, price) * (1 + rng.random() * 0.02)
            low = min(open_, price) * (1 - rng.random() * 0.02)
            out.append(Bar(day, open_, high, low, price, 1e6, price))
    return out


def world(seed, days=260, symbols=6):
    rng = random.Random(seed)
    d, calendar = date(2022, 1, 3), []
    while len(calendar) < days:
        if d.weekday() < 5:
            calendar.append(d.isoformat())
        d += timedelta(days=1)
    stocks = {}
    for i in range(symbols):
        name = "S%d" % i
        bars, spans = walk(rng, calendar, 0.02), None
        kind = rng.random()
        if kind < 0.15:  # 中途退市
            bars, spans = bars[:rng.randrange(20, days - 30)], [[calendar[0], ""]]
        elif kind < 0.3:  # 上市晚
            bars = bars[rng.randrange(20, days - 3):]
        elif kind < 0.35:  # 几乎没有数据
            bars = bars[-2:]
        stocks[name] = Stock(name, bars, spans=spans, industry=str(i % 3))
    return stocks, Stock("SPY", walk(rng, calendar, 0.0))


def random_cfg(seed):
    rng = random.Random(seed + 1000)
    day = {"type": "ema_cross", "fast": 3, "slow": rng.choice((5, 10)), "timeframe": "D"}
    cfg = config.merge(config.DEFAULT, {
        "universe": ["S0"],
        "screen": {"filters": [], "rank": [{"field": "momentum_6m", "weight": 1, "higher": True}],
                   "top_n": rng.choice((2, 6))},
        "strategy": {"entry": [day], "exit": [day]},
        "risk": {"max_positions": rng.choice((1, 3, 8)), "trailing_pct": rng.choice((None, 0.1, 0.2)),
                 "max_drawdown": rng.choice((0.05, 0.15)), "max_position": rng.choice((0.15, 0.5)),
                 "risk_per_trade": rng.choice((0.01, 0.05)),
                 "atr_multiple": rng.choice((None, 2.0)), "max_per_industry": rng.choice((None, 1)),
                 "regime_exit": rng.choice((None, True)),
                 "drawdown_scaling": rng.choice((None, True)),
                 "loss_streak": rng.choice((None, 2))},
        "initial_cash": rng.choice((3000, 100000)),
    })
    cfg["screen"]["filters"] = []
    cfg["regime"] = rng.choice((None, {"type": "price_above_sma", "period": 20, "timeframe": "D"}))
    if cfg["regime"] is None:
        cfg["risk"]["regime_exit"] = None
    return config.validate(cfg)


def cut(stock, day):
    return Stock(stock.symbol, [b for b in stock.bars if b.date <= day], spans=stock.spans,
                 industry=stock.industry)


class Invariants(unittest.TestCase):
    def test_every_day_of_random_backtests(self):
        traded = 0
        for seed in SEEDS:
            stocks, bench = world(seed)
            cfg = random_cfg(seed)
            risk = cfg["risk"]
            account = engine.new_account(cfg["initial_cash"])
            stops = {}
            for day in bench.dates:
                engine.step(account, stocks, day, cfg)
                where = "seed=%d %s" % (seed, day)
                self.assertGreaterEqual(account["cash"], -1e-6, where)
                self.assertLessEqual(len(account["positions"]), risk["max_positions"], where)
                for symbol, pos in account["positions"].items():
                    key = (symbol, pos["date"])
                    self.assertGreater(pos["qty"], 0, where)
                    self.assertGreaterEqual(pos["stop"], stops.get(key, pos["entry"] * (
                        1 - risk["stop_pct"])) - 1e-9, where)
                    stops[key] = pos["stop"]
                value = engine.equity(account, stocks, day)
                self.assertAlmostEqual(account["equity"][-1][1], value, places=6, msg=where)
                # 账要对得上：净值变化 = 已实现盈亏 + 持仓浮盈 - 买入手续费。
                book = sum(t["pnl"] for t in account["trades"]) + sum(
                    p["qty"] * (stocks[s].close(day) - p["entry"]) - p["fee"]
                    for s, p in account["positions"].items())
                self.assertAlmostEqual(value - cfg["initial_cash"], book, places=4, msg=where)
                account["orders"] = engine.decide(account, stocks, bench, day, cfg)
                selling = {o["symbol"] for o in account["orders"] if o["side"] == "SELL"}
                for order in account["orders"]:
                    if order["side"] == "BUY":
                        self.assertNotIn(order["symbol"], account["positions"], where)
                        self.assertNotIn(order["symbol"], selling, where)
                        self.assertLess(order["stop"], order["price"], where)
                        self.assertLessEqual(order["qty"] * order["limit"],
                                             value * risk["max_position"] + 1e-6, where)
                        self.assertLessEqual(order["qty"] * order["price"] * order["stop_dist"],
                                             value * risk["risk_per_trade"] + 1e-6, where)
            traded += len(account["trades"])
        self.assertGreater(traded, 10 * len(SEEDS))

    def test_decisions_do_not_depend_on_later_data(self):
        for seed in SEEDS:
            stocks, bench = world(seed)
            cfg = random_cfg(seed)
            account = engine.new_account(cfg["initial_cash"])
            for i, day in enumerate(bench.dates):
                engine.step(account, stocks, day, cfg)
                orders = engine.decide(account, stocks, bench, day, cfg)
                if i % 37 == 0:
                    short = engine.decide(account, {k: cut(v, day) for k, v in stocks.items()},
                                          cut(bench, day), day, cfg)
                    self.assertEqual(orders, short, "seed=%d %s" % (seed, day))
                account["orders"] = orders

    def test_paper_account_day_by_day_matches_the_backtest(self):
        """回测和模拟盘不得分叉：每天 update → plan → 确认，净值应当逐日一致。"""
        for seed in list(SEEDS)[:3]:
            stocks, bench = world(seed, days=200)
            cfg = random_cfg(seed)
            expected = backtest.run({k: v.fresh() for k, v in stocks.items()}, bench.fresh(), cfg)
            store = Store(":memory:")
            self.addCleanup(store.close)
            account = None
            for i, day in enumerate(bench.dates):
                now = {k: cut(v, day) for k, v in stocks.items()}
                spy = cut(bench, day)
                if i == 0:  # 模拟盘第一次运行只记起点；对齐回测的第一天
                    account = engine.new_account(cfg["initial_cash"])
                    engine.step(account, now, day, cfg)
                    store.put("paper", account)
                account = live.sync_paper(store, now, spy, cfg)
                plan_id, _, _ = live.make_plan(store, account, now, spy, cfg)
                live.approve_paper(store, cfg, store.plan(plan_id))
            got = store.get("paper")
            want = expected["account"]
            self.assertTrue(want["trades"], "seed=%d 没有成交，对比没有意义" % seed)
            self.assertEqual([d for d, _ in got["equity"]], [d for d, _ in want["equity"]])
            for (day, a), (_, b) in zip(got["equity"], want["equity"]):
                self.assertAlmostEqual(a, b, places=4, msg="seed=%d %s" % (seed, day))
            self.assertEqual([(t["symbol"], t["exit_date"], t["reason"]) for t in got["trades"]],
                             [(t["symbol"], t["exit_date"], t["reason"]) for t in want["trades"]])

    def test_dividend_rescaling_does_not_change_paper_value(self):
        for seed in SEEDS:
            stocks, bench = world(seed, days=90)
            cfg = random_cfg(seed)
            store = Store(":memory:")
            self.addCleanup(store.close)
            account = engine.new_account(cfg["initial_cash"])
            for day in bench.dates[:60]:
                engine.step(account, stocks, day, cfg)
                account["orders"] = engine.decide(account, stocks, bench, day, cfg)
            live._remember_prices(account, stocks)
            store.put("paper", account)
            before = engine.equity(account, stocks, account["asof"])
            scaled = {k: Stock(k, [b._replace(adj=b.adj * 0.97) for b in v.bars],
                               spans=v.spans, industry=v.industry) for k, v in stocks.items()}
            after = live.sync_paper(store, scaled, cut(bench, account["asof"]), cfg)
            self.assertAlmostEqual(engine.equity(after, scaled, after["asof"]), before, places=4,
                                   msg="seed=%d" % seed)


if __name__ == "__main__":
    unittest.main()
