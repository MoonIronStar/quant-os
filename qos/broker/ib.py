"""Interactive Brokers 适配器（需要 Python 3.10+ 和 `pip install ib_async`）。

状态：实验性，尚未对真实 IB Gateway 联调过。默认只允许模拟账户（DU 开头）。
"""


class LiveAccountBlocked(RuntimeError):
    pass


def _lib():
    try:
        import ib_async
    except ImportError:
        raise RuntimeError("需要 Python 3.10+，并执行 pip install ib_async")
    return ib_async


class IBBroker:
    def __init__(self, cfg, lib=None):
        self.lib = lib or _lib()
        self.ib = self.lib.IB()
        self.ib.connect(cfg["host"], cfg["port"], clientId=cfg["client_id"])
        accounts = self.ib.managedAccounts()
        if len(accounts) != 1:
            self.close()
            raise RuntimeError("只支持单一账户，当前看到 %d 个" % len(accounts))
        self.account = accounts[0]
        if not self.account.startswith("DU") and not cfg.get("allow_live"):
            self.close()
            raise LiveAccountBlocked("这是真实账户。确认模拟盘跑够了再把 ib.allow_live 设为 true。")

    def close(self):
        self.ib.disconnect()

    def _all_open(self):
        return list(self.ib.reqAllOpenOrders())

    def _open_orders(self, symbol):
        return [t for t in self._all_open() if t.contract.symbol == symbol]

    def snapshot(self):
        """(净值, 现金, {symbol: (股数, 均价)}, {symbol: 现有止损价})。"""
        values = {v.tag: float(v.value) for v in self.ib.accountSummary(self.account)
                  if v.tag in ("NetLiquidation", "TotalCashValue")}
        positions = {p.contract.symbol: (p.position, p.avgCost)
                     for p in self.ib.positions(self.account) if p.position}
        stops = {t.contract.symbol: t.order.auxPrice for t in self._all_open()
                 if t.order.orderType == "STP" and t.order.action == "SELL"}
        return values["NetLiquidation"], values["TotalCashValue"], positions, stops

    def _contract(self, symbol):
        contract = self.lib.Stock(symbol, "SMART", "USD")
        if not self.ib.qualifyContracts(contract):
            raise RuntimeError("IB 认不出代码 %s" % symbol)
        return contract

    def submit(self, action):
        lib, side, symbol = self.lib, action["side"], action["symbol"]
        if side == "BUY":
            if self._open_orders(symbol):
                return "跳过：%s 已有挂单" % symbol
            contract = self._contract(symbol)
            parent = lib.LimitOrder("BUY", action["qty"], round(action["limit"], 2),
                                    tif="DAY", transmit=False)
            parent.orderId = self.ib.client.getReqId()
            # 止损单和买单绑在一起发到券商端：电脑关机也有效。
            stop = lib.StopOrder("SELL", action["qty"], round(action["stop"], 2), tif="GTC",
                                 parentId=parent.orderId, transmit=True)
            self.ib.placeOrder(contract, parent)
            self.ib.placeOrder(contract, stop)
        elif side == "SELL":
            contract = self._contract(symbol)
            for trade in self._open_orders(symbol):
                self.ib.cancelOrder(trade.order)
            self.ib.placeOrder(contract, lib.MarketOrder("SELL", action["qty"], tif="DAY"))
        elif side == "STOP":
            for trade in self._open_orders(symbol):
                if trade.order.orderType == "STP":
                    trade.order.auxPrice = round(action["stop"], 2)
                    self.ib.placeOrder(trade.contract, trade.order)
                    break
            else:
                self.ib.placeOrder(self._contract(symbol), lib.StopOrder(
                    "SELL", action["qty"], round(action["stop"], 2), tif="GTC"))
        self.ib.sleep(1)
        return "已提交 %s %s %s" % (side, action["qty"], symbol)
