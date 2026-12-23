"""联调清单本身：真实账户进不来；不输入 yes 就不下单；走一遍能通过。"""
import unittest
from types import SimpleNamespace as NS

from qos import config, ibcheck
from qos.broker.ib import LiveAccountBlocked
from tests.test_ib import FakeIB, fake_lib


class SimIB(FakeIB):
    """限价不低于 100 的买单和市价卖单立刻成交，附带的止损单挂着。"""

    def placeOrder(self, contract, order):
        result = super().placeOrder(contract, order)
        symbol = contract.symbol
        if order.orderType == "MKT":
            self.held[symbol] = self.held.get(symbol, 0) - order.totalQuantity
            self._fill(contract, "SLD", order)
        elif order.orderType == "LMT" and order.lmtPrice >= 100:
            self.held[symbol] = order.totalQuantity
            self._fill(contract, "BOT", order)
        elif not any(t.order is order for t in self.open):
            self.open.append(NS(contract=contract, order=order))
        return result

    def _fill(self, contract, side, order):
        from datetime import datetime
        self.executions.append(NS(contract=contract, commissionReport=None, execution=NS(
            execId="%s.01" % len(self.executions), time=datetime(2024, 1, 2), side=side,
            shares=order.totalQuantity, price=100, acctNumber=self.account)))


def sim(account="DU1"):
    lib, shared = fake_lib(account), SimIB(account)
    counter = iter(range(1, 99))
    shared.client = NS(getReqId=lambda: next(counter))
    lib.IB = lambda: shared
    return lib, shared


def answers(*values):
    it = iter(values)
    return lambda prompt: next(it)


QUIET = lambda line: None


class IbCheck(unittest.TestCase):
    def test_refuses_live_account_even_if_config_allows_it(self):
        cfg = config.merge(config.DEFAULT, {"ib": {"allow_live": True}})
        lib, fake = sim("U123")
        with self.assertRaises(LiveAccountBlocked):
            ibcheck.run(cfg, answers(), QUIET, lib)
        self.assertEqual(fake.placed, [])

    def test_no_order_without_yes(self):
        lib, fake = sim()
        results = ibcheck.run(config.DEFAULT, answers("x", "100", "no", ""), QUIET, lib)
        self.assertEqual(fake.placed, [])
        self.assertNotIn(False, [ok for _, ok, _ in results])

    def test_full_walkthrough_passes_and_ends_flat(self):
        lib, fake = sim()
        said = []
        results = ibcheck.run(config.DEFAULT, answers(
            "x", "100", "yes", "yes", "yes", "", "95", "yes", "yes"), said.append, lib)
        self.assertEqual([ok for _, ok, _ in results], [True] * len(results), said)
        self.assertEqual(len(results), 8)
        self.assertEqual((fake.held["X"], fake.open), (0, []))
        self.assertNotIn("DU1", "".join(said))

    def test_will_not_touch_an_existing_holding(self):
        lib, fake = sim()
        fake.held = {"X": 3}
        results = ibcheck.run(config.DEFAULT, answers("x"), QUIET, lib)
        self.assertEqual((results[-1][1], fake.placed), (False, []))


if __name__ == "__main__":
    unittest.main()
