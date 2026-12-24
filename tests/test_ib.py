import asyncio
import contextlib
import io
import unittest
from datetime import date, datetime
from types import SimpleNamespace as NS
from unittest import mock

from qos import cli, config, engine, live
from qos.broker.ib import IBBroker, LiveAccountBlocked
from qos.market import Stock
from qos.store import Bar, Store

CFG = {"host": "x", "port": 1, "client_id": 1, "allow_live": False}


class FakeIB:
    """只记录动作的假券商：撤单会从挂单里拿掉，撤父单会连带撤子单。"""

    def __init__(self, account, refuse=0, error=ConnectionRefusedError):
        self.account, self.refuse, self.error = account, refuse, error
        self.reject, self.stuck, self.drop_after = set(), False, None
        self.placed, self.cancelled, self.open, self.held, self.executions = [], [], [], {}, []
        self.client = NS(getReqId=lambda: 7)

    def connect(self, *a, **k):
        if self.refuse:
            self.refuse -= 1
            raise self.error("refused")

    def disconnect(self):
        pass

    def managedAccounts(self):
        return [self.account]

    def positions(self, account):
        return [NS(contract=NS(symbol=s), position=q, avgCost=100.0) for s, q in self.held.items()]

    def accountSummary(self, account):
        return [NS(tag="NetLiquidation", value="10000"), NS(tag="TotalCashValue", value="5000")]

    def reqAllOpenOrders(self):
        return list(self.open)

    def reqExecutions(self):
        return self.executions

    def qualifyContracts(self, c):
        return [c]

    def placeOrder(self, contract, order):
        if self.drop_after is not None and len(self.placed) >= self.drop_after:
            raise ConnectionError("Not connected")
        self.placed.append(order)
        return NS(orderStatus=NS(status="Inactive" if order.orderType in self.reject else "Submitted"))

    def cancelOrder(self, order):
        self.cancelled.append(order)
        if self.stuck:
            return
        self.open = [t for t in self.open if t.order is not order
                     and not (order.orderId and getattr(t.order, "parentId", 0) == order.orderId)]

    def sleep(self, _):
        pass


def fake_lib(account, refuse=0, error=ConnectionRefusedError):
    order = lambda kind: lambda action, qty, price=None, **k: NS(
        orderType=kind, action=action, totalQuantity=qty, auxPrice=price, lmtPrice=price,
        orderId=0, **k)
    return NS(IB=lambda: FakeIB(account, refuse, error), Stock=lambda s, *a: NS(symbol=s),
              LimitOrder=order("LMT"), StopOrder=order("STP"), MarketOrder=order("MKT"))


def trade(symbol, kind, action, qty, price=None, order_id=0, parent=0):
    return NS(contract=NS(symbol=symbol), order=NS(
        orderType=kind, action=action, totalQuantity=qty, auxPrice=price, lmtPrice=price,
        orderId=order_id, parentId=parent))


def broker(**held):
    out = IBBroker(CFG, fake_lib("DU123"))
    out.ib.held = held
    return out


class Guard(unittest.TestCase):
    def test_live_account_blocked_by_default(self):
        with self.assertRaises(LiveAccountBlocked):
            IBBroker(CFG, fake_lib("U123"))

    def test_buy_always_carries_broker_side_stop(self):
        b = broker()
        b.submit({"side": "BUY", "symbol": "X", "qty": 5, "limit": 103, "stop": 92})
        parent, stop = b.ib.placed
        self.assertFalse(parent.transmit)
        self.assertEqual((stop.orderType, stop.parentId, stop.transmit, stop.tif), ("STP", 7, True, "GTC"))

    def test_buy_skips_symbol_already_held(self):
        b = broker(X=3)
        b.submit({"side": "BUY", "symbol": "X", "qty": 5, "limit": 103, "stop": 92})
        self.assertEqual(b.ib.placed, [])


class NoShorting(unittest.TestCase):
    def test_sell_after_stop_already_filled_places_nothing(self):
        b = broker()
        out = b.submit({"side": "SELL", "symbol": "X", "qty": 5})
        self.assertEqual(b.ib.placed, [])
        self.assertIn("跳过", out)

    def test_sell_is_capped_at_position_and_cancels_stop_first(self):
        b = broker(X=2)
        b.ib.open = [trade("X", "STP", "SELL", 5, 90)]
        b.submit({"side": "SELL", "symbol": "X", "qty": 5})
        self.assertEqual(len(b.ib.cancelled), 1)
        self.assertEqual([(o.orderType, o.totalQuantity) for o in b.ib.placed], [("MKT", 2)])

    def test_stop_resized_to_position_and_never_lowered(self):
        b = broker(X=3)
        b.ib.open = [trade("X", "STP", "SELL", 10, 95), trade("X", "STP", "SELL", 4, 80)]
        b.submit({"side": "STOP", "symbol": "X", "qty": 3, "stop": 90})
        self.assertEqual([(o.auxPrice, o.totalQuantity) for o in b.ib.placed], [(95, 3)])
        self.assertEqual(len(b.ib.cancelled), 1)

    def test_partial_fill_cancels_rest_of_buy_and_places_stop(self):
        b = broker(X=3)
        b.ib.open = [trade("X", "LMT", "BUY", 10, order_id=7),
                     trade("X", "STP", "SELL", 10, 92, order_id=8, parent=7)]
        b.submit({"side": "STOP", "symbol": "X", "qty": 3, "stop": 92})
        self.assertEqual([(o.orderType, o.totalQuantity) for o in b.ib.placed], [("STP", 3)])

    def test_cancel_buys_keeps_stops(self):
        b = broker(Y=1)
        b.ib.open = [trade("X", "LMT", "BUY", 1, order_id=7), trade("Y", "STP", "SELL", 1, 90)]
        self.assertEqual(b.cancel_buys(), (["X"], []))
        self.assertEqual([t.contract.symbol for t in b.ib.open], ["Y"])


class Details(unittest.TestCase):
    def test_class_share_symbols_are_translated(self):
        b = broker(**{"BRK B": 2})
        self.assertIn("BRK-B", b.snapshot()[2])
        b.submit({"side": "SELL", "symbol": "BRK-B", "qty": 2})
        self.assertEqual(b.ib.placed[0].totalQuantity, 2)

    def test_stop_quantities_are_summed(self):
        b = broker(X=5)
        b.ib.open = [trade("X", "STP", "SELL", 2, 90), trade("X", "STP", "SELL", 3, 88)]
        self.assertEqual(b.snapshot()[3], {"X": (90, 5)})

    def test_connect_retries_then_gives_up(self):
        IBBroker(CFG, fake_lib("DU1", refuse=2))
        with self.assertRaises(RuntimeError):
            IBBroker(CFG, fake_lib("DU1", refuse=3))

    def test_fills_of_this_account_only(self):
        b = broker()
        fill = lambda acct: NS(contract=NS(symbol="X"), commissionReport=NS(commission=1.0),
                               execution=NS(execId=acct, time=datetime(2024, 1, 2), side="BOT",
                                            shares=2, price=10, acctNumber=acct))
        b.ib.executions = [fill("DU123"), fill("OTHER")]
        self.assertEqual([(f["id"], f["side"]) for f in b.fills()], [("DU123", "BUY")])


class Failures(unittest.TestCase):
    BUY = {"side": "BUY", "symbol": "X", "qty": 5, "limit": 103, "stop": 92}

    def test_connect_timeout_is_retried(self):
        IBBroker(CFG, fake_lib("DU1", refuse=2, error=asyncio.TimeoutError))
        with self.assertRaises(RuntimeError):
            IBBroker(CFG, fake_lib("DU1", refuse=3, error=asyncio.TimeoutError))

    def test_rejected_order_is_not_reported_as_submitted(self):
        b = broker()
        b.ib.reject = {"LMT"}
        with self.assertRaises(RuntimeError):
            b.submit(self.BUY)

    def test_rejected_stop_is_loud(self):
        b = broker(X=3)
        b.ib.reject = {"STP"}
        with self.assertRaisesRegex(RuntimeError, "没有止损"):
            b.submit({"side": "STOP", "symbol": "X", "qty": 3, "stop": 90})

    def test_no_market_sell_while_the_stop_refuses_to_cancel(self):
        b = broker(X=3)
        b.ib.open, b.ib.stuck = [trade("X", "STP", "SELL", 3, 90)], True
        with self.assertRaises(RuntimeError):
            b.submit({"side": "SELL", "symbol": "X", "qty": 3})
        self.assertEqual(b.ib.placed, [])

    def test_no_stop_on_top_of_a_working_sell(self):
        b = broker(X=3)
        b.ib.open = [trade("X", "MKT", "SELL", 3)]
        out = b.submit({"side": "STOP", "symbol": "X", "qty": 3, "stop": 90})
        self.assertEqual(b.ib.placed, [])
        self.assertIn("跳过", out)

    def test_buy_that_cannot_be_cancelled_is_reported(self):
        b = broker()
        b.ib.open, b.ib.stuck = [trade("X", "LMT", "BUY", 1, 10)], True
        self.assertEqual(b.cancel_buys(), ([], ["X"]))

    def test_pending_buys_report_what_is_left(self):
        b = broker()
        working = trade("BRK B", "LMT", "BUY", 10, 50.0)
        working.orderStatus = NS(remaining=4)
        b.ib.open = [working, trade("Y", "STP", "SELL", 1, 9)]
        self.assertEqual(b.pending_buys(), [{"symbol": "BRK-B", "qty": 4, "limit": 50.0}])

    def test_disconnect_between_parent_and_stop_leaves_parent_untransmitted(self):
        b = broker()
        b.ib.drop_after = 1
        with self.assertRaises(ConnectionError):
            b.submit(self.BUY)
        self.assertEqual([o.transmit for o in b.ib.placed], [False])


class Approve(unittest.TestCase):
    """确认下单时券商中途出错：保护性动作照做，买单停手，计划不能整单重发。"""

    def run_approve(self, actions, fail):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        plan_id = store.add_plan(date.today().isoformat(), [dict(a, broker="ib") for a in actions])
        sent = []

        class Broker:
            def submit(self, a):
                if (a["side"], a["symbol"]) in fail:
                    raise ConnectionError("Not connected")
                sent.append((a["side"], a["symbol"]))
                return "ok"

            def close(self):
                pass

        args = NS(plan_id=plan_id)
        with mock.patch.object(cli, "_connect_ib", return_value=Broker()), \
                mock.patch("builtins.input", return_value="yes"), \
                mock.patch.object(cli.live, "describe", str), \
                contextlib.redirect_stdout(io.StringIO()):
            try:
                cli.cmd_approve(args, {}, store)
                error = None
            except ValueError as exc:
                error = str(exc)
        return sent, store.plan(plan_id)["status"], error

    ACTIONS = [{"side": "STOP", "symbol": "A"}, {"side": "SELL", "symbol": "B"},
               {"side": "BUY", "symbol": "C"}, {"side": "BUY", "symbol": "D"}]

    def test_all_good(self):
        sent, status, error = self.run_approve(self.ACTIONS, set())
        self.assertEqual((len(sent), status, error), (4, "approved", None))

    def test_failed_protection_stops_new_buys_only(self):
        sent, status, error = self.run_approve(self.ACTIONS, {("STOP", "A")})
        self.assertEqual(sent, [("SELL", "B")])
        self.assertEqual(status, "submitting")
        self.assertIn("A", error)

    def test_one_failed_buy_does_not_block_the_next(self):
        sent, status, _ = self.run_approve(self.ACTIONS, {("BUY", "C")})
        self.assertEqual(sent, [("STOP", "A"), ("SELL", "B"), ("BUY", "D")])
        self.assertEqual(status, "submitting")


class Account(unittest.TestCase):
    """券商状态进计划：在途买单占名额和现金，止损触发过的进冷却。"""

    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.db.close)
        days = ["2024-01-02", "2024-01-03", "2024-01-04"]
        self.days = days

        def stock(symbol, lows):
            return Stock(symbol, [Bar(d, 100, 101, low, 100, 1e6, 100) for d, low in zip(days, lows)])

        self.stocks = {"X": stock("X", [99, 90, 99]), "Y": stock("Y", [99, 99, 99])}
        self.bench = stock("SPY", [99, 99, 99])
        local = engine.new_account(10000)
        local.update(asof=days[0], refs={"X": [days[0], 100]})
        local["positions"]["X"] = {"qty": 5, "entry": 100.0, "date": days[0], "stop": 92.0,
                                   "high": 100.0, "risk": 8.0, "fee": 0}
        self.store.put("ib", local)

    def account(self, pending=()):
        class Broker:
            def snapshot(self):
                return 10000, 10000, {}, {}

            def pending_buys(self):
                return list(pending)

        return live.ib_account(self.store, Broker(), self.stocks, self.bench, config.DEFAULT)[0]

    def test_stop_hit_then_recovered_still_cools_down(self):
        self.assertIn("X", self.account()["cooldown"])

    def test_pending_buys_take_slots_and_cash(self):
        cfg = config.merge(config.DEFAULT, {"regime": None, "screen": {"filters": [], "rank": []},
                                            "strategy": {"entry": [], "exit": []}})
        cfg["risk"].update(max_positions=2, max_position=1.0, risk_per_trade=0.05)
        account = engine.new_account(10000)
        buys = lambda: [a["symbol"] for a in engine.decide(account, self.stocks, self.bench,
                                                          self.days[-1], cfg)]
        self.assertEqual(buys(), ["X", "Y"])
        account["pending"] = [{"symbol": "X", "qty": 90, "limit": 100.0}]
        self.assertEqual(buys(), ["Y"])
        cfg["risk"]["max_positions"] = 1
        self.assertEqual(buys(), [])
        self.assertEqual(self.account([{"symbol": "Y", "qty": 1, "limit": 100.0}])["pending"],
                         [{"symbol": "Y", "qty": 1, "limit": 100.0}])

    def test_loss_streak_sees_ib_trades(self):
        """IB 账户的已平仓交易要能让连亏缩仓生效；一次离场分几笔成交只算一笔。"""
        def fill(i, side, qty, price, day):
            return {"id": "%s.01" % i, "symbol": "Y", "side": side, "qty": qty, "price": price,
                    "fee": 0, "time": day + "T15:00:00"}

        live.record_fills(self.store, [fill("a", "BUY", 10, 100, "2024-01-02"),
                                       fill("b", "SELL", 4, 90, "2024-01-03"),
                                       fill("c", "SELL", 6, 90, "2024-01-03")])
        account = self.account()
        self.assertEqual([t["pnl"] for t in account["trades"]], [-100])
        self.assertEqual(engine.size_factor(account, 10000, {"loss_streak": 1}), 0.5)
        self.assertEqual(engine.size_factor(account, 10000, {"loss_streak": 2}), 1.0)

    def test_corrected_execution_replaces_the_original(self):
        fill = lambda i, price: {"id": i, "price": price}
        live.record_fills(self.store, [fill("00a.01.01", 1), fill("00b.01.01", 2)])
        live.record_fills(self.store, [fill("00a.01.02", 3)])
        self.assertEqual(sorted(f["price"] for f in self.store.get("ib_fills").values()), [2, 3])
        live.record_fills(self.store, [fill("00a.01.01", 1)])
        self.assertEqual(sorted(f["price"] for f in self.store.get("ib_fills").values()), [2, 3])


if __name__ == "__main__":
    unittest.main()
