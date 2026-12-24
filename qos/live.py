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
    missing = _held_or_ordered(account) - set(stocks)
    if missing:
        raise ValueError("持仓或挂单 %s 不在股票池里：先加回 universe" % " ".join(sorted(missing)))
    _rescale(account, stocks, benchmark.dates[-1])
    for day in [d for d in benchmark.dates if d > account["asof"]]:
        engine.step(account, stocks, day, cfg)
        account["asof"] = day
    _remember_prices(account, stocks)
    store.put("paper", account)
    return account


def _held_or_ordered(account):
    return set(account["positions"]) | {o["symbol"] for o in account["orders"]}


def _ref(stock, asof):
    i = stock.index(asof)
    return [stock.dates[i], stock.closes[i]] if i >= 0 else None


def _remember_prices(account, stocks):
    """记下持仓和挂单当时用的复权价，下次行情整段重算后据此换算。"""
    refs = {}
    for symbol in _held_or_ordered(account):
        ref = _ref(stocks[symbol], account["asof"])
        if ref:
            refs[symbol] = ref
    account["refs"] = refs


def _factor(account, stock, upto):
    """旧价格口径 → 新口径的倍数。分红、拆股都会让整段复权价缩放。"""
    ref = account.get("refs", {}).get(stock.symbol)
    if ref:
        now = stock.close(ref[0])
        return now / ref[1] if now and ref[1] else 1.0
    factor = 1.0  # 旧版账户没记参考价：只能按拆股换算
    for split_day, ratio in stock.splits:
        if account["asof"] < split_day <= upto:
            factor /= ratio
    return factor


def _rescale(account, stocks, upto):
    """价格乘 k、股数除以 k：市值不变，相当于分红再投资，和回测用复权价是同一口径。"""
    for symbol in _held_or_ordered(account):
        k = _factor(account, stocks[symbol], upto)
        if abs(k - 1) < 1e-9:
            continue
        records = [o for o in account["orders"] if o["symbol"] == symbol]
        if symbol in account["positions"]:
            records.append(account["positions"][symbol])
        for record in records:
            record["qty"] = record["qty"] / k
            for key in ("entry", "stop", "high", "risk", "limit", "price"):
                if key in record:
                    record[key] *= k


def _looks_stopped(store, stock, pos, since, asof):
    """现价在止损附近、这期间最低价碰过止损、或有止损价附近的卖出成交，任一成立。"""
    line = pos["stop"]
    if stock.close(asof) <= line * 1.02:
        return True
    lows = (stock.bar(d) for d in stock.dates if since and since < d <= asof)
    if any(bar and bar[2] <= line for bar in lows):
        return True
    return any(f["symbol"] == stock.symbol and f["side"] == "SELL" and f["time"][:10] >= since
               and f["price"] <= line * 1.02 for f in store.get("ib_fills", {}).values())


def ib_account(store, broker, stocks, benchmark, cfg):
    """以券商持仓为准，叠加本地记录的最高价、熔断状态。返回 (账户, 需要补挂/上移的止损)。"""
    value, cash, positions, stops = broker.snapshot()
    local = store.get("ib") or engine.new_account(value)
    asof, last = benchmark.dates[-1], local["asof"]
    # 拆股后本地记的最高价、止损价要先换到新口径，否则会以为跌破了止损。
    gone = set(local["positions"]) - set(stocks)
    if not gone:
        _rescale(local, stocks, asof)
    held = {}
    for symbol, (qty, cost) in positions.items():
        if symbol not in stocks:
            raise ValueError("券商里有股票池外的持仓 %s：先把它加进 universe" % symbol)
        if qty < 0:
            raise ValueError("%s 是空头持仓，系统只做多，请手动处理" % symbol)
        old = local["positions"].get(symbol, {})
        high = max(old.get("high", cost), stocks[symbol].close(asof))
        stop = max(stops.get(symbol, (0, 0))[0], old.get("stop", 0), cost * (1 - cfg["risk"]["stop_pct"]))
        if cfg["risk"].get("trailing_pct"):
            stop = max(stop, high * (1 - cfg["risk"]["trailing_pct"]))
        held[symbol] = {"qty": qty, "entry": cost, "date": old.get("date", asof), "high": high,
                        "stop": stop, "risk": cost * cfg["risk"]["stop_pct"], "fee": 0}
    # 上次持有、现在没了的，只要像是止损离场就进入冷却期（宁可保守）。
    for symbol in set(local["positions"]) - set(held):
        if symbol in stocks and _looks_stopped(store, stocks[symbol], local["positions"][symbol],
                                               last, asof):
            local["cooldown"][symbol] = engine.later(asof, cfg["risk"]["reentry_days"])
    # 连亏缩仓要看已平仓交易；IB 账户的交易只能从攒下的成交里配对出来。
    fills = store.get("ib_fills", {}).values()
    local["trades"] = by_exit(fill_trades(fills, cfg["risk"]["stop_pct"])[0])
    curve = [p for p in local["equity"] if p[0] < asof]
    local.update(cash=cash, positions=held, asof=asof, equity=curve + [[asof, value]],
                 pending=broker.pending_buys())
    _remember_prices(local, stocks)
    engine.check_drawdown(local, value, asof, cfg)
    store.put("ib", local)
    # 止损价要上移，或止损单股数和持仓对不上（部分成交、手动交易），都要重挂。
    raises = [{"side": "STOP", "symbol": s, "qty": p["qty"], "stop": p["stop"], "reason": "trail"}
              for s, p in sorted(held.items())
              if p["stop"] > stops.get(s, (0, 0))[0] + 0.01 or stops.get(s, (0, 0))[1] != p["qty"]]
    return local, raises


def record_fills(store, fills):
    """券商只保留最近几天的成交，每次连上都攒下来。按成交编号去重。

    IB 更正一笔成交时发一个只有末段版本号不同的新编号：只留版本最高的。
    """
    known = store.get("ib_fills", {})
    for f in fills:
        base = f["id"].rsplit(".", 1)[0]
        older = [k for k in known if k.rsplit(".", 1)[0] == base]
        if any(k > f["id"] for k in older):
            continue
        for k in older:
            del known[k]
        known[f["id"]] = f
    store.put("ib_fills", known)


def fill_trades(fills, stop_pct):
    """先进先出配对成交 → (已平仓交易, 对不上买入记录的卖出股数)。"""
    lots, trades, unmatched = {}, [], {}
    for f in sorted(fills, key=lambda f: (f["time"], f["id"])):
        queue = lots.setdefault(f["symbol"], [])
        if f["side"] == "BUY":
            queue.append(dict(f, left=f["qty"]))
            continue
        left = f["qty"]
        while left > 1e-9 and queue:
            lot = queue[0]
            qty = min(left, lot["left"])
            fee = lot["fee"] * qty / lot["qty"] + f["fee"] * qty / f["qty"]
            pnl = (f["price"] - lot["price"]) * qty - fee
            trades.append({"symbol": f["symbol"], "qty": qty, "entry_date": lot["time"][:10],
                           "entry": lot["price"], "exit_date": f["time"][:10], "exit": f["price"],
                           "reason": "ib", "pnl": pnl, "r": pnl / (qty * lot["price"] * stop_pct),
                           "note": ""})
            lot["left"] -= qty
            left -= qty
            if lot["left"] <= 1e-9:
                queue.pop(0)
        if left > 1e-9:
            unmatched[f["symbol"]] = unmatched.get(f["symbol"], 0) + left
    return trades, unmatched


def by_exit(trades):
    """同一只股票同一天分几笔卖出算一笔交易，和回测“一次离场记一笔”同一口径。"""
    out = {}
    for t in trades:
        key = (t["symbol"], t["exit_date"])
        if key in out:
            out[key]["pnl"] += t["pnl"]
        else:
            out[key] = dict(t)
    return list(out.values())


def halt(store, cfg, reason, day):
    """急停：记下状态并撤掉模拟盘没成交的买单。返回撤掉的笔数。卖单和止损一律保留。"""
    store.put("halt", {"reason": reason, "since": day})
    account = paper_account(store, cfg)
    pending = [o for o in account["orders"] if o["side"] == "BUY"]
    if pending:
        account["orders"] = [o for o in account["orders"] if o["side"] != "BUY"]
        store.put("paper", account)
    return len(pending)


def skip(store, plan_id, reason):
    plan = store.plan(plan_id)
    if not plan or plan["status"] != "pending":
        raise ValueError("只能跳过待确认的计划")
    if not reason.strip():
        raise ValueError("跳过要写原因")
    store.set_plan_status(plan["id"], "skipped")
    notes = store.get("skips", {})
    notes[str(plan["id"])] = reason
    store.put("skips", notes)


def make_plan(store, account, stocks, benchmark, cfg, broker="paper", extra=()):
    asof = benchmark.dates[-1]
    actions = list(extra) + engine.decide(account, stocks, benchmark, asof, cfg)
    selling = {a["symbol"] for a in actions if a["side"] == "SELL"}
    halted = store.get("halt")
    actions = [dict(a, broker=broker, ref=_ref(stocks[a["symbol"]], asof)) for a in actions
               if not (a["side"] == "STOP" and a["symbol"] in selling)
               and not (a["side"] == "BUY" and halted)]
    return store.add_plan(asof, actions), asof, actions


def check_approvable(plan, today=None, halted=None):
    if not plan:
        raise ValueError("没有这个计划")
    if plan["status"] != "pending":
        raise ValueError("计划 %d 状态是 %s，不能再执行" % (plan["id"], plan["status"]))
    age = ((today or date.today()) - date.fromisoformat(plan["asof"])).days
    if age > MAX_PLAN_AGE_DAYS:
        raise ValueError("计划基于 %s 的行情，已过期。先 update 再 plan。" % plan["asof"])
    if halted and any(a["side"] == "BUY" for a in plan["actions"]):
        raise ValueError("急停中（%s）：这个计划含买单。重新 plan 只出卖出和止损，或先 resume。" % halted["reason"])


def approve_paper(store, cfg, plan):
    account = paper_account(store, cfg)
    if account["asof"] != plan["asof"]:
        raise ValueError("模拟账户已经不在计划那一天，重新 plan")
    account["orders"] = [a for a in plan["actions"] if a["side"] != "STOP"]
    refs = account.setdefault("refs", {})
    for order in account["orders"]:
        if "ref" in order:
            refs.setdefault(order["symbol"], order["ref"])  # 出计划时的价格口径
    store.put("paper", account)
    store.set_plan_status(plan["id"], "approved")


def data_warnings(account, stocks, benchmark, today=None):
    """行情过期会让计划和止损判断失真，出计划时要说清楚。"""
    asof = benchmark.dates[-1]
    out = []
    if ((today or date.today()) - date.fromisoformat(asof)).days > MAX_PLAN_AGE_DAYS:
        out.append("行情只到 %s，先 update。" % asof)
    stale = sorted(s for s in account["positions"] if stocks[s].bar(asof) is None)
    if stale:
        out.append("持仓 %s 没有 %s 的行情，卖出和止损判断用的是旧价格。" % (" ".join(stale), asof))
    return out


def describe(action):
    if action["side"] == "BUY":
        return "买入 %-5s %d 股，限价 %.2f，止损 %.2f（评分 %.1f）" % (
            action["symbol"], action["qty"], action["limit"], action["stop"], action["score"])
    if action["side"] == "STOP":
        return "上移止损 %-5s → %.2f" % (action["symbol"], action["stop"])
    why = "触及止损" if action["reason"] == "stop" else "卖出信号"
    return "卖出 %-5s %g 股（%s）" % (action["symbol"], action["qty"], why)
