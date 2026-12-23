"""在你自己的电脑上对 IB 模拟账户做联调。只认 DU 账户；每一步下单都要手动输入 yes。

用 1 股走一遍：挂单带止损 → 急停撤单 → 成交与止损单 → 重启 Gateway 后重连 → 改止损 → 卖出清仓。
"""
from .broker.ib import IBBroker

MANUAL = [
    "部分成交造不出来：找一只成交稀的股票挂大一点的限价单，部分成交后跑 plan --broker ib，"
    "应看到重挂止损、股数等于实际持仓。",
    "止损真的触发：改止损那一步把止损价设在略低于现价，看到卖出成交后，下次 plan 应把它放进冷却期。",
    "下单途中断网或杀掉 Gateway：计划应停在 submitting，不能再 approve；到 IB 里核对后重新 plan。",
]


class Checklist:
    def __init__(self, connect, ask, say):
        self.connect, self.ask, self.say = connect, ask, say
        self.results, self.broker = [], None

    def record(self, name, ok, note=""):
        mark = {True: "通过", False: "失败", None: "跳过"}[ok]
        line = "[%s] %s%s" % (mark, name, "：" + note if note else "")
        self.results.append((name, ok, line))
        self.say(line)

    def confirm(self, what):
        return self.ask("%s。输入 yes 执行：" % what).strip() == "yes"

    def send(self, name, action, check):
        """确认 → 提交 → 核对。返回是否通过。"""
        if not self.confirm("%s（%s 1 股）" % (name, action["symbol"])):
            self.record(name, None)
            return False
        try:
            self.say("  " + self.broker.submit(action))
            self.broker.ib.sleep(3)
            ok, note = check()
        except Exception as exc:  # 联调就是要看到出了什么错
            ok, note = False, str(exc)
        self.record(name, ok, note)
        return ok

    def orders(self, symbol):
        return sorted("%s %s %g" % (t.order.action, t.order.orderType, t.order.totalQuantity)
                      for t in self.broker._open_orders(symbol))

    def price(self, label):
        value = float(self.ask(label))
        if not value > 0:
            raise ValueError("价格要大于 0")
        return value

    def run(self):
        self.broker = self.connect()
        try:
            self._steps()
        finally:
            self.broker.close()
        return self.results

    def _steps(self):
        value, cash, positions, _ = self.broker.snapshot()
        self.record("连接模拟账户", True, "净值 %.0f，现金 %.0f，持仓 %d 只" % (value, cash, len(positions)))
        symbol = self.ask("拿哪只股票测试（选一只你没持有的、便宜且成交活跃的）：").strip().upper()
        if not symbol or self.broker._position(symbol) or self.broker._open_orders(symbol):
            self.record("检查测试股票", False, "代码为空，或这只已有持仓/挂单；清仓步骤会误卖，停止")
            return
        if self.broker._buys():
            self.record("检查在途买单", False, "账户里还有别的买单，急停步骤会一起撤掉，停止")
            return
        price = self.price("%s 现价是多少（看 IB）：" % symbol)

        def resting():
            found = self.orders(symbol)
            return found == ["BUY LMT 1", "SELL STP 1"], "挂单 %s" % found

        buy = {"side": "BUY", "symbol": symbol, "qty": 1,
               "limit": price * 0.8, "stop": price * 0.7}
        if self.send("挂一个不会成交的买单和附带止损", buy, resting):
            if self.confirm("急停撤单（撤掉账户里所有买单）"):
                done, stuck = self.broker.cancel_buys()
                left = self.orders(symbol)
                self.record("急停撤单连带撤子止损", not stuck and not left,
                            "撤了 %s，剩下 %s" % (done, stuck or left))
            else:
                self.record("急停撤单连带撤子止损", None)
        if self.orders(symbol):
            self.record("继续后面的步骤", False, "还有没撤掉的挂单，到 IB 里撤掉后重跑")
            return

        def filled():
            qty, stops = self.broker._position(symbol), self.orders(symbol)
            return qty == 1 and stops == ["SELL STP 1"], \
                "持仓 %g，挂单 %s（美股休市时不会成交，开盘时间再跑）" % (qty, stops)

        buy.update(limit=price * 1.01, stop=price * 0.9)
        if not self.send("买入成交，止损单留在券商端", buy, filled):
            return

        self.ask("现在重启 IB Gateway，重新登录好后按回车：")
        self.broker.close()
        try:
            self.broker = self.connect()
            stops = self.orders(symbol)
            self.record("重连后止损单还在", stops == ["SELL STP 1"], "挂单 %s" % stops)
        except Exception as exc:
            self.record("重连后止损单还在", False, str(exc))
            return

        level = self.price("新止损价（高于 %.2f 才会上移；略低于现价可以顺便看触发）：" % (price * 0.9))

        def raised():
            orders = self.broker._open_orders(symbol, "SELL", "STP")
            prices = [t.order.auxPrice for t in orders]
            if not self.broker._position(symbol):
                return True, "止损已经触发，持仓清零"
            return len(prices) == 1 and prices[0] >= round(level, 2) - 0.01, "止损价 %s" % prices

        self.send("上移止损", {"side": "STOP", "symbol": symbol, "qty": 1, "stop": level}, raised)

        def flat():
            qty, left = self.broker._position(symbol), self.orders(symbol)
            return not qty and not left, "持仓 %g，挂单 %s" % (qty, left)

        self.send("卖出清仓并撤止损", {"side": "SELL", "symbol": symbol, "qty": 1}, flat)
        sides = {f["side"] for f in self.broker.fills() if f["symbol"] == symbol}
        self.record("成交记录能取到买和卖", sides == {"BUY", "SELL"}, "取到 %s" % sorted(sides))


def run(cfg, ask=input, say=print, lib=None):
    # 不管配置写了什么，联调永远不许碰真实账户。
    settings = dict(cfg["ib"], allow_live=False)
    results = Checklist(lambda: IBBroker(settings, lib), ask, say).run()
    say("还要人工看的：")
    for line in MANUAL:
        say("  - " + line)
    return results
