import unittest
from types import SimpleNamespace as NS

from qos.broker.ib import IBBroker, LiveAccountBlocked

CFG = {"host": "x", "port": 1, "client_id": 1, "allow_live": False}


class FakeIB:
    def __init__(self, account):
        self.account, self.placed, self.open = account, [], []
        self.client = NS(getReqId=lambda: 7)

    def connect(self, *a, **k):
        pass

    def disconnect(self):
        pass

    def managedAccounts(self):
        return [self.account]

    def reqAllOpenOrders(self):
        return self.open

    def qualifyContracts(self, c):
        return [c]

    def placeOrder(self, contract, order):
        self.placed.append(order)

    def sleep(self, _):
        pass


def fake_lib(account):
    order = lambda kind: lambda action, qty, price=None, **k: NS(
        orderType=kind, action=action, totalQuantity=qty, price=price, orderId=0, **k)
    return NS(IB=lambda: FakeIB(account), Stock=lambda s, *a: NS(symbol=s),
              LimitOrder=order("LMT"), StopOrder=order("STP"), MarketOrder=order("MKT"))


class Guard(unittest.TestCase):
    def test_live_account_blocked_by_default(self):
        with self.assertRaises(LiveAccountBlocked):
            IBBroker(CFG, fake_lib("U123"))

    def test_buy_always_carries_broker_side_stop(self):
        broker = IBBroker(CFG, fake_lib("DU123"))
        broker.submit({"side": "BUY", "symbol": "X", "qty": 5, "limit": 103, "stop": 92})
        parent, stop = broker.ib.placed
        self.assertFalse(parent.transmit)
        self.assertEqual((stop.orderType, stop.parentId, stop.transmit, stop.tif), ("STP", 7, True, "GTC"))


if __name__ == "__main__":
    unittest.main()
