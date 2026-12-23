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


CONNECT_TRIES = 3


def _ib_symbol(symbol):
    return symbol.replace("-", " ")  # 行情写 BRK-B，IB 写 BRK B


def _our_symbol(contract):
    return contract.symbol.replace(" ", "-")


class IBBroker:
    def __init__(self, cfg, lib=None):
        self.lib = lib or _lib()
        self.ib = self.lib.IB()
        for attempt in range(CONNECT_TRIES):
            try:
                self.ib.connect(cfg["host"], cfg["port"], clientId=cfg["client_id"])
                break
            except OSError as exc:  # 包括超时和拒绝连接
                if attempt == CONNECT_TRIES - 1:
                    raise RuntimeError("连不上 IB Gateway %s:%s：%s" % (cfg["host"], cfg["port"], exc))
                self.ib.sleep(2 * (attempt + 1))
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

    def _open_orders(self, symbol, side=None, kind=None):
        return [t for t in self._all_open()
                if _our_symbol(t.contract) == symbol
                and (side is None or t.order.action == side)
                and (kind is None or t.order.orderType == kind)]

    def _position(self, symbol):
        return sum(p.position for p in self.ib.positions(self.account)
                   if _our_symbol(p.contract) == symbol)

    def snapshot(self):
        """(净值, 现金, {symbol: (股数, 均价)}, {symbol: (现有止损价, 止损单总股数)})。"""
        values = {v.tag: float(v.value) for v in self.ib.accountSummary(self.account)
                  if v.tag in ("NetLiquidation", "TotalCashValue")}
        positions = {_our_symbol(p.contract): (p.position, p.avgCost)
                     for p in self.ib.positions(self.account) if p.position}
        stops = {}
        for t in self._all_open():
            if t.order.orderType == "STP" and t.order.action == "SELL":
                symbol = _our_symbol(t.contract)
                price, qty = stops.get(symbol, (0, 0))
                stops[symbol] = (max(price, t.order.auxPrice), qty + t.order.totalQuantity)
        return values["NetLiquidation"], values["TotalCashValue"], positions, stops

    def fills(self):
        """券商端能查到的成交（通常只有最近几天），供复盘累积。"""
        out = []
        for f in self.ib.reqExecutions():
            e = f.execution
            if e.acctNumber != self.account:
                continue
            report = f.commissionReport
            out.append({"id": e.execId, "time": e.time.isoformat(), "symbol": _our_symbol(f.contract),
                        "side": "BUY" if e.side == "BOT" else "SELL", "qty": float(e.shares),
                        "price": float(e.price),
                        "fee": float(report.commission) if report and report.commission else 0.0})
        return out

    def cancel_buys(self):
        """急停用：撤掉所有买单，不动卖单和止损单。返回撤单的代码。"""
        done = []
        for trade in self._all_open():
            if trade.order.action == "BUY":
                self.ib.cancelOrder(trade.order)
                done.append(_our_symbol(trade.contract))
        self.ib.sleep(1)
        return sorted(done)

    def _contract(self, symbol):
        contract = self.lib.Stock(_ib_symbol(symbol), "SMART", "USD")
        if not self.ib.qualifyContracts(contract):
            raise RuntimeError("IB 认不出代码 %s" % symbol)
        return contract

    def _cancel(self, trades):
        for trade in trades:
            self.ib.cancelOrder(trade.order)
        if trades:
            self.ib.sleep(1)

    def submit(self, action):
        lib, side, symbol = self.lib, action["side"], action["symbol"]
        if side == "BUY":
            if self._open_orders(symbol):
                return "跳过：%s 已有挂单" % symbol
            if self._position(symbol):
                return "跳过：%s 已有持仓" % symbol
            qty = action["qty"]
            contract = self._contract(symbol)
            parent = lib.LimitOrder("BUY", qty, round(action["limit"], 2), tif="DAY", transmit=False)
            parent.orderId = self.ib.client.getReqId()
            # 止损单和买单绑在一起发到券商端：电脑关机也有效。
            stop = lib.StopOrder("SELL", qty, round(action["stop"], 2), tif="GTC",
                                 parentId=parent.orderId, transmit=True)
            self.ib.placeOrder(contract, parent)
            self.ib.placeOrder(contract, stop)
        elif side == "SELL":
            contract = self._contract(symbol)
            self._cancel(self._open_orders(symbol))
            # 出计划后止损可能已经成交：只卖现在还持有的，绝不卖成空头。
            qty = min(action["qty"], self._position(symbol))
            if qty <= 0:
                return "跳过：%s 已经没有持仓" % symbol
            self.ib.placeOrder(contract, lib.MarketOrder("SELL", qty, tif="DAY"))
        elif side == "STOP":
            # 先撤没成交完的买单（会连带撤掉它的子止损单），再按实际持仓挂止损。
            self._cancel(self._open_orders(symbol, "BUY"))
            stops = self._open_orders(symbol, "SELL", "STP")
            qty = self._position(symbol)
            if qty <= 0:
                self._cancel(stops)
                return "跳过：%s 已经没有持仓" % symbol
            price = round(max([action["stop"]] + [t.order.auxPrice for t in stops]), 2)
            if stops:
                self._cancel(stops[1:])
                stops[0].order.auxPrice, stops[0].order.totalQuantity = price, qty
                self.ib.placeOrder(stops[0].contract, stops[0].order)
            else:
                self.ib.placeOrder(self._contract(symbol),
                                   lib.StopOrder("SELL", qty, price, tif="GTC"))
        else:
            raise ValueError("不认识的动作 %s" % side)
        self.ib.sleep(1)
        return "已提交 %s %s %s" % (side, qty, symbol)
