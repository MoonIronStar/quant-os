"""日常操作：急停、周报、提醒、模拟盘换算、IB 成交复盘。"""
import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from qos import cli, config, engine, live, notify, report
from qos.data import demo, prices
from qos.market import Stock
from qos.store import Store
from tests.test_core import bars, cfg, demo_cfg, demo_market


def flat(days, price, symbol="X", splits=()):
    return Stock(symbol, bars([(d, price, price, price, price) for d in days]), splits=splits)


class PaperAdjustment(unittest.TestCase):
    def account(self):
        account = engine.new_account(0)
        account["asof"] = "2024-01-03"
        account["positions"]["X"] = {"qty": 10, "entry": 100, "date": "2024-01-02", "stop": 92,
                                     "high": 100, "risk": 8, "fee": 0}
        account["refs"] = {"X": ["2024-01-03", 100]}
        return account

    def test_dividend_or_split_keeps_value_and_stop_distance(self):
        for price in (99.0, 25.0):  # 分红小幅下调；1 拆 4
            store = Store(":memory:")
            store.put("paper", self.account())
            days = ["2024-01-02", "2024-01-03", "2024-01-04"]
            stocks = {"X": flat(days, price)}
            account = live.sync_paper(store, stocks, flat(days, 1, "SPY"), cfg())
            pos = account["positions"]["X"]
            self.assertAlmostEqual(pos["qty"] * price, 1000)
            self.assertAlmostEqual(pos["stop"] / price, 0.92)
            self.assertEqual(account["trades"], [])  # 换算本身不能触发止损

    def test_old_account_without_reference_still_handles_splits(self):
        account = self.account()
        del account["refs"]
        store = Store(":memory:")
        store.put("paper", account)
        days = ["2024-01-03", "2024-01-04"]
        stock = flat(days, 25, splits=[("2024-01-04", 4)])
        out = live.sync_paper(store, {"X": stock}, flat(days, 1, "SPY"), cfg())
        self.assertEqual(out["positions"]["X"]["qty"], 40)


    def test_data_rescaled_between_plan_and_approval(self):
        store = Store(":memory:")
        account = engine.new_account(1000)
        account["asof"] = "2024-01-03"
        store.put("paper", account)
        order = {"side": "BUY", "symbol": "X", "qty": 2, "limit": 103, "price": 100,
                 "ref": ["2024-01-03", 100]}
        store.add_plan("2024-01-03", [order])
        live.approve_paper(store, cfg(), store.plan(1))
        days = ["2024-01-03", "2024-01-04"]  # 确认之后 update 发现 1 拆 4
        out = live.sync_paper(store, {"X": flat(days, 25)}, flat(days, 1, "SPY"), cfg())
        self.assertEqual(out["positions"]["X"]["qty"], 8)

    def test_ib_split_does_not_fire_the_old_stop(self):
        store = Store(":memory:")
        local = self.account()
        store.put("ib", local)

        class Broker:
            def snapshot(self):
                return 1000, 0, {"X": (40, 25.0)}, {"X": (23.0, 40)}

            def pending_buys(self):
                return []

        days = ["2024-01-02", "2024-01-03", "2024-01-04"]
        out, raises = live.ib_account(store, Broker(), {"X": flat(days, 25)}, flat(days, 1, "SPY"),
                                      cfg())
        self.assertAlmostEqual(out["positions"]["X"]["stop"], 23.0)
        self.assertEqual(raises, [])


class Halt(unittest.TestCase):
    def test_halt_removes_buys_but_keeps_sells(self):
        stocks, bench = demo_market()
        conf = demo_cfg()
        store = Store(":memory:")
        account = engine.new_account(100000)
        store.put("halt", {"reason": "测试", "since": "2024-01-02"})
        extra = [{"side": "STOP", "symbol": "DEMO1", "qty": 1, "stop": 1.0}]
        for day in bench.dates[400::40]:
            cut = bench.fresh()
            cut.dates = [d for d in cut.dates if d <= day]
            _, _, actions = live.make_plan(store, account, stocks, cut, conf, extra=extra)
            self.assertNotIn("BUY", [a["side"] for a in actions])
            self.assertIn("STOP", [a["side"] for a in actions])

    def test_old_plan_with_buys_cannot_be_approved_while_halted(self):
        plan = {"id": 1, "status": "pending", "asof": "2024-01-02",
                "actions": [{"side": "BUY"}]}
        live.check_approvable(plan, today=date(2024, 1, 3))
        with self.assertRaises(ValueError):
            live.check_approvable(plan, today=date(2024, 1, 3), halted={"reason": "x"})


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = mock.patch.dict(os.environ, {"QOS_HOME": self.tmp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        home = Path(self.tmp.name)
        (home / "config.json").write_text(json.dumps({"universe": demo.SYMBOLS}))
        store = Store(home / "qos.db")
        demo.load(store)
        store.db.close()

    def run_cli(self, *argv, answer="yes"):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch("builtins.input", return_value=answer):
            code = cli.main(list(argv))
        return code, out.getvalue() + err.getvalue()

    def test_weekly_writes_page_and_never_orders(self):
        code, text = self.run_cli("weekly", "--no-update")
        self.assertEqual(code, 0, text)
        page = (Path(self.tmp.name) / "weekly.html").read_text(encoding="utf-8")
        self.assertIn("只读", page)
        self.assertNotIn("<form", page)
        store = Store(Path(self.tmp.name) / "qos.db")
        self.assertEqual(store.get("paper")["orders"], [])
        self.assertEqual([p["status"] for p in store.plans()], ["pending"])

    def test_halt_and_resume(self):
        self.assertEqual(self.run_cli("halt", "先停一下")[0], 0)
        self.assertIn("急停中", self.run_cli("plan")[1])
        self.assertIn("保持急停", self.run_cli("resume", answer="no")[1])
        self.assertIn("已恢复", self.run_cli("resume")[1])
        self.assertNotIn("急停中", self.run_cli("plan")[1])

    def test_review_and_backtest_run_on_both_accounts(self):
        for argv in (["backtest"], ["review"], ["review", "--broker", "ib"], ["screen"]):
            code, text = self.run_cli(*argv)
            self.assertEqual(code, 0, text)

    def test_backtest_extras_leave_the_default_numbers_alone(self):
        plain = self.run_cli("backtest")[1]
        code, text = self.run_cli("backtest", "--tax", "0.2", "--cost-bps", "5", "--cost-bps", "50")
        self.assertEqual(code, 0, text)
        self.assertTrue(text.startswith(plain.split("  分年收益")[0]))
        self.assertIn("资本利得税 20%", text)
        self.assertIn("单边滑点 50 bp", text)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.build_parser().parse_args(["backtest", "--tax", "20"])

    def test_weekly_failure_still_notifies(self):
        with mock.patch.object(cli, "_notify") as sent, \
                mock.patch.object(cli, "build_plan", side_effect=ValueError("坏了")):
            self.assertEqual(self.run_cli("weekly", "--no-update")[0], 1)
        self.assertIn("出错", sent.call_args[0][1])


class Notify(unittest.TestCase):
    ACTIONS = [{"side": "BUY", "symbol": "AAA"}, {"side": "SELL", "symbol": "BBB"}]

    def test_symbols_are_hidden_unless_asked(self):
        self.assertNotIn("AAA", notify.message(self.ACTIONS))
        self.assertIn("AAA", notify.message(self.ACTIONS, detail=True))
        self.assertNotIn("密", notify.message([], problem="密"))

    def test_command_gets_text_without_a_shell_and_errors_are_reported(self):
        with mock.patch("subprocess.run") as run:
            self.assertEqual(notify.send({"command": ["say"]}, "a; rm -rf /"), [])
        self.assertEqual(run.call_args[0][0], ["say", "a; rm -rf /"])
        self.assertEqual(len(notify.send({"command": ["/no/such/cmd"]}, "x")), 1)
        self.assertEqual(len(notify.send({"url": "not a url"}, "x")), 1)


class Fills(unittest.TestCase):
    def fill(self, ident, day, side, qty, price, symbol="X"):
        return {"id": ident, "time": day, "symbol": symbol, "side": side, "qty": qty,
                "price": price, "fee": 1.0}

    def test_fifo_pairs_partial_sells(self):
        fills = [self.fill("a", "2024-01-02", "BUY", 10, 100), self.fill("b", "2024-01-03", "BUY", 10, 110),
                 self.fill("c", "2024-01-09", "SELL", 15, 120), self.fill("d", "2024-01-10", "SELL", 9, 90)]
        trades, unmatched = live.fill_trades(fills, 0.08)
        self.assertEqual([t["qty"] for t in trades], [10, 5, 5])
        self.assertEqual(unmatched, {"X": 4})
        fees = 1 + 10 / 15 + 0.5 + 5 / 15 + 0.5 + 5 / 9
        self.assertAlmostEqual(sum(t["pnl"] for t in trades), 10 * 20 + 5 * 10 - 5 * 20 - fees)

    def test_records_are_deduplicated(self):
        store = Store(":memory:")
        one = self.fill("a", "2024-01-02", "BUY", 1, 1)
        live.record_fills(store, [one])
        live.record_fills(store, [one])
        self.assertEqual(len(store.get("ib_fills")), 1)


if __name__ == "__main__":
    unittest.main()
