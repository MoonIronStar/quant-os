"""多套规则对比与样本外验证。这里只组织回测和挑选，买卖逻辑仍在 engine / strategy。"""
from datetime import date, timedelta

from . import backtest, config

# 规则之间只许换这些；风控和成本保持一致，对比才公平。
ALLOWED = ("strategy", "regime", "screen", "risk")
# risk 里只能开关这几个“打开后只会比默认更严”的选项，挑参数碰不到止损、仓位和熔断。
RISK_SWITCHES = ("atr_multiple", "max_per_industry", "earnings_blackout_days",
                 "regime_exit", "drawdown_scaling", "loss_streak")
PICKS = {"sharpe": "夏普", "cagr": "年化"}
CURRENT = "当前配置"


def _above_sma(period, timeframe):
    return {"type": "price_above_sma", "period": period, "timeframe": timeframe}


def _ema(fast, slow, timeframe="W"):
    rule = {"type": "ema_cross", "fast": fast, "slow": slow, "timeframe": timeframe}
    entry = [rule] + ([_above_sma(10, "M")] if timeframe == "W" else [])
    return {"strategy": {"entry": entry, "exit": [rule]}}


PRESETS = {
    "周线EMA3/5": _ema(3, 5),
    "周线EMA5/10": _ema(5, 10),
    "周线EMA10/20": _ema(10, 20),
    "月线EMA3/5": _ema(3, 5, "M"),
    "10月均线": {"strategy": {"entry": [_above_sma(10, "M")], "exit": [_above_sma(10, "M")]}},
    "20周突破": {"strategy": {"entry": [{"type": "breakout", "period": 20, "timeframe": "W"}],
                             "exit": [_above_sma(10, "W")]}},
    "周线EMA3/5不看大盘": dict(_ema(3, 5), regime=None),
}


def variants(cfg, overrides=None):
    """[(名字, 完整配置)]。第一项永远是当前配置；和它一模一样的预设不重复列。"""
    out = [(CURRENT, cfg)]
    for name, override in (PRESETS if overrides is None else overrides).items():
        bad = set(override) - set(ALLOWED)
        if bad:
            raise ValueError("规则 %s 只能改 %s，不能改 %s" % (
                name, "/".join(ALLOWED), "、".join(sorted(bad))))
        risk = override.get("risk", {})
        if not isinstance(risk, dict) or set(risk) - set(RISK_SWITCHES):
            raise ValueError("规则 %s 的 risk 只能设 %s" % (name, "/".join(RISK_SWITCHES)))
        merged = config.merge(cfg, override)
        if "regime" in override:
            merged["regime"] = override["regime"]  # 整个替换，不和原来的参数混在一起
        if merged != cfg:
            out.append((name, config.validate(merged)))
    return out


def segments(dates, start=None, end=None, splits=()):
    """[(训练起, 训练止, 检验起, 检验止)]。训练段从头累积，检验段首尾相接且互不重叠。"""
    days = [d for d in dates if (not start or d >= start) and (not end or d <= end)]
    if not days:
        raise ValueError("区间内没有行情")
    marks = sorted({date.fromisoformat(s).isoformat() for s in splits})
    if any(not days[0] < m <= days[-1] for m in marks):
        raise ValueError("分段日期要落在 %s 和 %s 之间" % (days[0], days[-1]))

    def before(mark):
        return (date.fromisoformat(mark) - timedelta(days=1)).isoformat()

    ends = [before(m) for m in marks[1:]] + [days[-1]]
    return [(days[0], before(m), m, e) for m, e in zip(marks, ends)]


def _run_all(stocks, benchmark, rules, start, end):
    """每套规则用全新的 Stock（缓存不串），结果和单独跑 backtest 一致。"""
    rows, bench = [], None
    for name, cfg in rules:
        result = backtest.run({k: v.fresh() for k, v in stocks.items()}, benchmark.fresh(), cfg,
                              start, end)
        rows.append((name, result["stats"]))
        bench = result["benchmark_stats"]
    return {"start": start, "end": end, "rows": rows, "benchmark": bench}


def full(stocks, benchmark, rules, start=None, end=None):
    days = [d for d in benchmark.dates if (not start or d >= start) and (not end or d <= end)]
    if not days:
        raise ValueError("区间内没有行情")
    return _run_all(stocks, benchmark, rules, days[0], days[-1])


def walk_forward(stocks, benchmark, rules, splits, start=None, end=None, pick="sharpe"):
    """每一段只看训练段的指标挑规则，再看它在后面没见过的数据上表现如何。"""
    folds = []
    for train_start, train_end, test_start, test_end in segments(benchmark.dates, start, end, splits):
        train = _run_all(stocks, benchmark, rules, train_start, train_end)
        if any(pick not in s for _, s in train["rows"]):
            raise ValueError("训练段 %s~%s 太短，算不出%s" % (train_start, train_end, PICKS[pick]))
        chosen = max(train["rows"], key=lambda r: r[1][pick])[0]
        test = _run_all(stocks, benchmark, rules, test_start, test_end)
        folds.append({"train": train, "test": test, "chosen": chosen})
    return folds


def stitched(folds):
    """各检验段里“被挑中的规则”连乘起来的总收益，以及基准同期总收益。"""
    ours = bench = 1.0
    for fold in folds:
        ours *= 1 + dict(fold["test"]["rows"])[fold["chosen"]]["total_return"]
        bench *= 1 + fold["test"]["benchmark"]["total_return"]
    return ours - 1, bench - 1
