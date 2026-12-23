"""唯一的决策与记账逻辑。回测、模拟盘、实盘计划都走这里，避免“回测一套、实盘另一套”。

账户状态是一个可以直接存成 JSON 的 dict。
"""
import math
from collections import Counter
from datetime import date, timedelta

from . import strategy
from .screener import screen


# 指数股票池里，这么多天没有行情就当退市（停牌很少超过这个长度）。
STALE_DAYS = 10


def new_account(cash):
    return {"cash": float(cash), "positions": {}, "orders": [], "trades": [], "peak": float(cash),
            "halt_until": "", "cooldown": {}, "equity": [], "asof": ""}


def later(day, days):
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def commission(qty, costs):
    return max(costs["min_commission"], qty * costs["per_share"])


def equity(account, stocks, asof):
    return account["cash"] + sum(
        p["qty"] * (stocks[s].close(asof) or p["entry"]) for s, p in account["positions"].items())


def check_drawdown(account, value, day, cfg):
    account["peak"] = max(account["peak"], value)
    if value < account["peak"] * (1 - cfg["risk"]["max_drawdown"]) and day >= account["halt_until"]:
        account["halt_until"] = later(day, cfg["risk"]["halt_days"])
        account["peak"] = value  # 熔断结束后从新基准计算


def size_factor(account, value, risk):
    """防守开关给新买单打的折扣（≤1）：连亏减半；回撤每满 10% 再打八折。"""
    factor = 1.0
    streak = risk.get("loss_streak")
    if streak:
        recent = account["trades"][-streak:]
        if len(recent) == streak and all(t["pnl"] <= 0 for t in recent):
            factor *= 0.5  # 出现一笔盈利就恢复
    if risk.get("drawdown_scaling"):
        peak = max(account["peak"], value)
        factor *= 0.8 ** int((1 - value / peak) / 0.10 + 1e-9)
    return factor


def decide(account, stocks, benchmark, asof, cfg):
    """按 asof 收盘后的信息给出下一个交易日的订单。只读账户，不改账户。"""
    risk, rules = cfg["risk"], cfg["strategy"]
    actions, leaving = [], set()
    # 数据不够（None）不算转弱：不开新仓，但也不因此卖出。
    market = strategy.evaluate(cfg["regime"], benchmark, asof) if cfg.get("regime") else True
    bail = bool(risk.get("regime_exit")) and market is False
    for symbol, pos in sorted(account["positions"].items()):
        if symbol not in stocks:
            raise ValueError("持仓 %s 不在股票池里，没法管理它：先加回 universe" % symbol)
        stock = stocks[symbol]
        price = stock.close(asof)
        reason = None
        if price <= pos["stop"]:
            reason = "stop"
        elif bail:
            reason = "regime"
        elif strategy.should_exit(rules, stock, asof):
            reason = "signal"
        if reason:
            leaving.add(symbol)
            actions.append({"side": "SELL", "symbol": symbol, "qty": pos["qty"], "reason": reason,
                            "price": price})

    if asof < account["halt_until"]:
        return actions
    if market is not True:
        return actions

    # 券商端没成交完的买单同样占名额、行业和现金（回测和模拟盘没有这一项）。
    pending = account.get("pending", [])
    held = set(account["positions"]) | {o["symbol"] for o in pending}
    slots = risk["max_positions"] - len(held - leaving)
    if slots <= 0:
        return actions
    value = equity(account, stocks, asof)
    factor = size_factor(account, value, risk)
    cash = account["cash"] + sum(a["qty"] * a["price"] for a in actions)
    cash -= sum(o["qty"] * (o["limit"] or stocks[o["symbol"]].close(asof))
                for o in pending if o["limit"] or o["symbol"] in stocks)
    candidates = {s: st for s, st in stocks.items()
                  if s not in held and account["cooldown"].get(s, "") <= asof and st.bar(asof)}
    per_industry = Counter(stocks[s].industry for s in held - leaving if s in stocks)
    ranked = screen(candidates, asof, cfg["screen"], benchmark)
    for symbol, score, _ in ranked[:cfg["screen"]["top_n"]]:
        if slots <= 0:
            break
        stock = stocks[symbol]
        cap = risk.get("max_per_industry")
        if cap and per_industry[stock.industry] >= cap:
            continue
        blackout = risk.get("earnings_blackout_days")
        if blackout and stock.report_near(asof, blackout):
            continue
        if not strategy.should_enter(rules, stock, asof) or strategy.should_exit(rules, stock, asof):
            continue
        price = stock.close(asof)
        limit = price * (1 + risk["max_chase"])
        stop_dist = size_dist = risk["stop_pct"]
        if risk.get("atr_multiple"):
            atr = stock.atr(asof, risk["atr_period"])
            if atr is None:
                continue
            distance = risk["atr_multiple"] * atr / price
            # 只收紧：止损不会比默认更宽，仓位不会比默认更大。
            stop_dist, size_dist = min(stop_dist, distance), max(size_dist, distance)
        by_risk = value * factor * risk["risk_per_trade"] / (price * size_dist)
        by_cap = value * factor * risk["max_position"] / limit
        by_cash = (cash - cfg["costs"]["min_commission"]) / (limit * 1.005)
        qty = math.floor(min(by_risk, by_cap, by_cash))
        if qty < 1:
            continue
        cash -= qty * limit
        slots -= 1
        per_industry[stock.industry] += 1
        actions.append({"side": "BUY", "symbol": symbol, "qty": qty, "reason": "entry",
                        "price": price, "limit": limit, "score": score,
                        "stop": price * (1 - stop_dist), "stop_dist": stop_dist})
    return actions


def _close_position(account, symbol, price, day, reason, cfg):
    pos = account["positions"].pop(symbol)
    fee = commission(pos["qty"], cfg["costs"])
    account["cash"] += pos["qty"] * price - fee
    pnl = (price - pos["entry"]) * pos["qty"] - fee - pos["fee"]
    account["trades"].append({
        "symbol": symbol, "qty": pos["qty"], "entry_date": pos["date"], "entry": pos["entry"],
        "exit_date": day, "exit": price, "reason": reason, "pnl": pnl,
        "r": pnl / (pos["qty"] * pos["risk"]), "note": ""})
    if reason == "stop":
        account["cooldown"][symbol] = later(day, cfg["risk"]["reentry_days"])


def step(account, stocks, day, cfg):
    """推进一个交易日：成交挂单 → 执行止损 → 上移止损 → 记净值与熔断。"""
    slip = cfg["costs"]["slippage_bps"] / 10000.0
    orders, account["orders"] = account["orders"], []
    for order in sorted(orders, key=lambda o: o["side"] != "SELL"):
        symbol = order["symbol"]
        bar = stocks[symbol].bar(day)
        if bar is None:
            if order["side"] == "SELL":
                account["orders"].append(order)  # 停牌：卖单保留
            continue
        if order["side"] == "SELL":
            if symbol in account["positions"]:
                _close_position(account, symbol, bar[0] * (1 - slip), day, order["reason"], cfg)
            continue
        fill = bar[0] * (1 + slip)
        cost = order["qty"] * fill + commission(order["qty"], cfg["costs"])
        if fill > order["limit"] or cost > account["cash"] or symbol in account["positions"]:
            continue  # 高开超过追价上限就放弃
        if len(account["positions"]) >= cfg["risk"]["max_positions"]:
            continue  # 原计划要卖的停牌没卖成，不能因此超过持仓上限
        stop_pct = cfg["risk"]["stop_pct"]
        stop = fill * (1 - min(stop_pct, order.get("stop_dist", stop_pct)))
        account["cash"] -= cost
        account["positions"][symbol] = {
            "qty": order["qty"], "entry": fill, "date": day, "stop": stop, "high": fill,
            "risk": fill - stop, "fee": commission(order["qty"], cfg["costs"])}

    for symbol, pos in list(account["positions"].items()):
        stock = stocks[symbol]
        bar = stock.bar(day)
        if bar is None:
            if stock.spans is not None and stock.dates and later(stock.dates[-1], STALE_DAYS) < day:
                _close_position(account, symbol, stock.closes[-1] * (1 - slip), day, "delisted", cfg)
            continue
        open_, _, low, close = bar
        if low <= pos["stop"]:
            # 跳空低开时只能按开盘价成交，不假设能在止损价卖出。
            _close_position(account, symbol, min(open_, pos["stop"]) * (1 - slip), day, "stop", cfg)
            continue
        pos["high"] = max(pos["high"], close)
        trailing = cfg["risk"].get("trailing_pct")
        if trailing:
            pos["stop"] = max(pos["stop"], pos["high"] * (1 - trailing))

    value = equity(account, stocks, day)
    check_drawdown(account, value, day, cfg)
    account["equity"].append([day, value])
    account["asof"] = day
