"""日常操作：更新账户 → 出计划 → 人工确认 → 执行。"""
from datetime import date

from . import engine

MAX_PLAN_AGE_DAYS = 4


def paper_account(store, cfg):
    return store.get("paper") or engine.new_account(cfg["initial_cash"])


def sync_paper(store, stocks, benchmark, cfg):
    """把模拟账户推进到最新行情：成交已确认的挂单，执行止损。"""
    account = paper_account(store, cfg)
    if not account["asof"]:
        account["asof"] = benchmark.dates[-1]
    missing = set(account["positions"]) - set(stocks)
    if missing:
        raise ValueError("持仓 %s 不在股票池里：先加回 universe" % " ".join(sorted(missing)))
    for day in [d for d in benchmark.dates if d > account["asof"]]:
        _apply_splits(account, stocks, day)
        engine.step(account, stocks, day, cfg)
        account["asof"] = day
    store.put("paper", account)
    return account


def _apply_splits(account, stocks, day):
    """价格序列在拆股后整体缩放，持仓记录要跟着换算。"""
    for symbol, pos in account["positions"].items():
        for split_day, ratio in stocks[symbol].splits:
            if account["asof"] < split_day <= day:
                pos["qty"] = pos["qty"] * ratio
                for key in ("entry", "stop", "high", "risk"):
                    pos[key] /= ratio


def ib_account(store, broker, stocks, benchmark, cfg):
    """以券商持仓为准，叠加本地记录的最高价、熔断状态。返回 (账户, 需要补挂/上移的止损)。"""
    value, cash, positions, stops = broker.snapshot()
    local = store.get("ib") or engine.new_account(value)
    asof = benchmark.dates[-1]
    held = {}
    for symbol, (qty, cost) in positions.items():
        if symbol not in stocks:
            raise ValueError("券商里有股票池外的持仓 %s：先把它加进 universe" % symbol)
        if qty < 0:
            raise ValueError("%s 是空头持仓，系统只做多，请手动处理" % symbol)
        old = local["positions"].get(symbol, {})
        high = max(old.get("high", cost), stocks[symbol].close(asof))
        stop = max(stops.get(symbol, 0), old.get("stop", 0), cost * (1 - cfg["risk"]["stop_pct"]))
        if cfg["risk"].get("trailing_pct"):
            stop = max(stop, high * (1 - cfg["risk"]["trailing_pct"]))
        held[symbol] = {"qty": qty, "entry": cost, "date": old.get("date", asof), "high": high,
                        "stop": stop, "risk": cost * cfg["risk"]["stop_pct"], "fee": 0}
    # 上次持有、现在没了、券商端也没有挂单的，按止损离场处理，进入冷却期（宁可保守）。
    for symbol in set(local["positions"]) - set(held):
        old = local["positions"][symbol]
        if symbol in stocks and stocks[symbol].close(asof) <= old["stop"] * 1.02:
            local["cooldown"][symbol] = engine.later(asof, cfg["risk"]["reentry_days"])
    local.update(cash=cash, positions=held, asof=asof)
    engine.check_drawdown(local, value, asof, cfg)
    store.put("ib", local)
    raises = [{"side": "STOP", "symbol": s, "qty": p["qty"], "stop": p["stop"], "reason": "trail"}
              for s, p in sorted(held.items()) if p["stop"] > stops.get(s, 0) + 0.01]
    return local, raises


def make_plan(store, account, stocks, benchmark, cfg, broker="paper", extra=()):
    asof = benchmark.dates[-1]
    actions = list(extra) + engine.decide(account, stocks, benchmark, asof, cfg)
    selling = {a["symbol"] for a in actions if a["side"] == "SELL"}
    actions = [dict(a, broker=broker) for a in actions
               if not (a["side"] == "STOP" and a["symbol"] in selling)]
    return store.add_plan(asof, actions), asof, actions


def check_approvable(plan, today=None):
    if not plan:
        raise ValueError("没有这个计划")
    if plan["status"] != "pending":
        raise ValueError("计划 %d 状态是 %s，不能再执行" % (plan["id"], plan["status"]))
    age = ((today or date.today()) - date.fromisoformat(plan["asof"])).days
    if age > MAX_PLAN_AGE_DAYS:
        raise ValueError("计划基于 %s 的行情，已过期。先 update 再 plan。" % plan["asof"])


def approve_paper(store, cfg, plan):
    account = paper_account(store, cfg)
    if account["asof"] != plan["asof"]:
        raise ValueError("模拟账户已经不在计划那一天，重新 plan")
    account["orders"] = [a for a in plan["actions"] if a["side"] != "STOP"]
    store.put("paper", account)
    store.set_plan_status(plan["id"], "approved")


def describe(action):
    if action["side"] == "BUY":
        return "买入 %-5s %d 股，限价 %.2f，止损 %.2f（评分 %.1f）" % (
            action["symbol"], action["qty"], action["limit"], action["stop"], action["score"])
    if action["side"] == "STOP":
        return "上移止损 %-5s → %.2f" % (action["symbol"], action["stop"])
    why = "触及止损" if action["reason"] == "stop" else "卖出信号"
    return "卖出 %-5s %g 股（%s）" % (action["symbol"], action["qty"], why)
