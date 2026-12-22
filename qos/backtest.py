"""回测与绩效。"""
import math

from . import engine


def run(stocks, benchmark, cfg, start=None, end=None):
    days = [d for d in benchmark.dates if (not start or d >= start) and (not end or d <= end)]
    if len(days) < 2:
        raise ValueError("区间内没有足够行情")
    account = engine.new_account(cfg["initial_cash"])
    for day in days:
        engine.step(account, stocks, day, cfg)
        account["orders"] = engine.decide(account, stocks, benchmark, day, cfg)
    base = benchmark.close(days[0])
    bench = [[d, cfg["initial_cash"] * benchmark.close(d) / base] for d in days]
    return {"account": account, "benchmark": bench,
            "stats": stats(account["equity"], account["trades"]),
            "benchmark_stats": stats(bench, [])}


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
                   sharpe=mean / sd * math.sqrt(252) if sd else 0.0)
        if years >= 0.5:  # 太短的区间年化没有意义
            out["cagr"] = (values[-1] / values[0]) ** (1 / years) - 1
    if trades:
        wins = [t["pnl"] for t in trades if t["pnl"] > 0]
        losses = [-t["pnl"] for t in trades if t["pnl"] <= 0]
        out.update(trades=len(trades), win_rate=len(wins) / len(trades),
                   profit_factor=sum(wins) / sum(losses) if sum(losses) else None,
                   expectancy_r=sum(t["r"] for t in trades) / len(trades),
                   worst_r=min(t["r"] for t in trades))
    return out
