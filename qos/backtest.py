"""回测与绩效。"""
import math
from bisect import bisect_right
from datetime import date

from . import engine


def run(stocks, benchmark, cfg, start=None, end=None):
    days = [d for d in benchmark.dates if (not start or d >= start) and (not end or d <= end)]
    if len(days) < 2:
        raise ValueError("区间内没有足够行情")
    account = engine.new_account(cfg["initial_cash"])
    invested, idle = 0.0, []
    for day in days:
        engine.step(account, stocks, day, cfg)
        value = account["equity"][-1][1]
        invested += 1 - account["cash"] / value
        idle.append(account["cash"] / value)
        account["orders"] = engine.decide(account, stocks, benchmark, day, cfg)
    base = benchmark.close(days[0])
    bench = [[d, cfg["initial_cash"] * benchmark.close(d) / base] for d in days]
    ours = stats(account["equity"], account["trades"])
    ours["exposure"] = invested / len(days)  # 每天收盘持仓市值占净值的比例，取平均
    theirs = stats(bench, [])
    theirs["exposure"] = 1.0
    unrealized = sum(p["qty"] * (stocks[s].close(days[-1]) - p["entry"]) - p["fee"]
                     for s, p in account["positions"].items())
    return {"account": account, "benchmark": bench, "stats": ours, "benchmark_stats": theirs,
            "idle": idle, "unrealized": unrealized}


def adjusted(result, rates=(), tax=0.0):
    """在回测结果上补现金利息和资本利得税，返回 (策略指标, 基准指标)。买卖本身不变。

    rates：[(日期, 年化百分数)]，空仓现金按前一天的利率计息，负利率按 0。
    tax：税率（0~1）。策略按自然年对已实现盈利和利息征税，亏损可结转；期末浮盈按清仓算。
    基准只在期末清仓时交一次税。股息税、洗售规则都没算。
    """
    curve, idle = result["account"]["equity"], result["idle"]
    keys = [d for d, _ in rates]
    gains = {}
    for t in result["account"]["trades"]:
        gains[t["exit_date"][:4]] = gains.get(t["exit_date"][:4], 0.0) + t["pnl"]
    factor, carry, out = 1.0, 0.0, []
    for i, (day, value) in enumerate(curve):
        if i and keys:
            prev_day, prev = curve[i - 1]
            k = bisect_right(keys, prev_day) - 1
            interest = idle[i - 1] * prev * max(0.0, rates[k][1] if k >= 0 else 0.0) / 100 / 252
            factor *= 1 + interest / value
            gains[day[:4]] = gains.get(day[:4], 0.0) + interest
        last = i == len(curve) - 1
        if tax and (last or curve[i + 1][0][:4] != day[:4]):
            taxable = gains.get(day[:4], 0.0) + (result["unrealized"] if last else 0.0) - carry
            carry = max(0.0, -taxable)
            factor *= 1 - tax * max(0.0, taxable) / value
        out.append([day, value * factor])
    bench = [list(p) for p in result["benchmark"]]
    if tax:
        bench[-1][1] -= tax * max(0.0, bench[-1][1] - bench[0][1])
    return stats(out, []), stats(bench, [])


def yearly(curve):
    """[[年份, 收益]]。首尾年份可能不满一整年。"""
    out, base, last = [], curve[0][1], curve[0][1]
    for day, value in curve:
        if out and out[-1][0] != day[:4]:
            base = last
        if not out or out[-1][0] != day[:4]:
            out.append([day[:4], 0.0])
        out[-1][1] = value / base - 1
        last = value
    return out


def by_reason(trades):
    """按卖出原因拆分：[[原因, 笔数, 胜率, 总盈亏, 平均 R, 平均持有天数]]。"""
    groups = {}
    for t in trades:
        groups.setdefault(t["reason"], []).append(t)
    out = []
    for reason, group in sorted(groups.items()):
        n = len(group)
        days = sum((date.fromisoformat(t["exit_date"][:10]) -
                    date.fromisoformat(t["entry_date"][:10])).days for t in group)
        out.append([reason, n, sum(1 for t in group if t["pnl"] > 0) / n,
                    sum(t["pnl"] for t in group), sum(t["r"] for t in group) / n, days / n])
    return out


def stats(curve, trades):
    out = {}
    if len(curve) > 1:
        values = [v for _, v in curve]
        returns = [b / a - 1 for a, b in zip(values, values[1:])]
        years = len(returns) / 252.0
        mean = sum(returns) / len(returns)
        sd = math.sqrt(sum((r - mean) ** 2 for r in returns) / len(returns))
        peak, worst = values[0], 0.0
        for v in values:
            peak = max(peak, v)
            worst = max(worst, 1 - v / peak)
        out.update(total_return=values[-1] / values[0] - 1,
                   max_drawdown=worst,
                   sharpe=mean / sd * math.sqrt(252) if sd else 0.0,
                   yearly=yearly(curve))
        if years >= 0.5:  # 太短的区间年化没有意义
            out["cagr"] = (values[-1] / values[0]) ** (1 / years) - 1
    if trades:
        wins = [t["pnl"] for t in trades if t["pnl"] > 0]
        losses = [-t["pnl"] for t in trades if t["pnl"] <= 0]
        out.update(trades=len(trades), win_rate=len(wins) / len(trades),
                   profit_factor=sum(wins) / sum(losses) if sum(losses) else None,
                   expectancy_r=sum(t["r"] for t in trades) / len(trades),
                   worst_r=min(t["r"] for t in trades),
                   by_reason=by_reason(trades))
    return out
