import unittest
from datetime import datetime
from types import SimpleNamespace as NS

from qos.broker.ib import IBBroker, LiveAccountBlocked

CFG = {"host": "x", "port": 1, "client_id": 1, "allow_live": False}


class FakeIB:
    """只记录动作的假券商：撤单会从挂单里拿掉，撤父单会连带撤子单。"""

    def __init__(self, account, refuse=0):
        self.account, self.refuse = account, refuse
        self.placed, self.cancelled, self.open, self.held, self.executions = [], [], [], {}, []
        self.client = NS(getReqId=lambda: 7)

    def connect(self, *a, **k):
        if self.refuse:
            self.refuse -= 1
            raise ConnectionRefusedError("refused")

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
        self.placed.append(order)

    def cancelOrder(self, order):
        self.cancelled.append(order)
        self.open = [t for t in self.open if t.order is not order
                     and not (order.orderId and getattr(t.order, "parentId", 0) == order.orderId)]

    def sleep(self, _):
        pass


def fake_lib(account, refuse=0):
    order = lambda kind: lambda action, qty, price=None, **k: NS(
        orderType=kind, action=action, totalQuantity=qty, auxPrice=price, orderId=0, **k)
    return NS(IB=lambda: FakeIB(account, refuse), Stock=lambda s, *a: NS(symbol=s),
              LimitOrder=order("LMT"), StopOrder=order("STP"), MarketOrder=order("MKT"))


def trade(symbol, kind, action, qty, price=None, order_id=0, parent=0):
    return NS(contract=NS(symbol=symbol), order=NS(
        orderType=kind, action=action, totalQuantity=qty, auxPrice=price,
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
        self.assertEqual(b.cancel_buys(), ["X"])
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


if __name__ == "__main__":
    unittest.main()
