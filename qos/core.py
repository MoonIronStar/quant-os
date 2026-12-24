"""核心仓：当月建议和长历史回测。规则只有 strategy.core_sleeves 一份；只出建议，不下单。"""
import csv
import math
from bisect import bisect_right
from datetime import date
from pathlib import Path

from . import indicators, strategy
from .data import prices
from .market import Stock
from .store import Bar

ASSETS = {"us": "SPY", "intl": "EFA", "bond": "IEF", "cash": "BIL"}
# 长历史用上市更早的共同基金净值代替 ETF；现金用 3 个月国库券利率滚出来。
US, INTL, BOND, BILL = "VFINX", "VGTSX", "VFITX", "^IRX"
SYMBOL = {"us": US, "intl": INTL, "bond": BOND, "cash": "CASH"}
COST = 0.0005  # 换手单边 5bp
MAX_AGE_DAYS = 4
STALE_DAYS = 35  # 长历史缓存超过这么久就重下
PERIODS = [("全部 1997-07 起", "1997-06-30", "9999"), ("1997-2009", "1997-06-30", "2009-12-31"),
           ("2010-2021", "2009-12-31", "2021-12-31"), ("2022 起", "2021-12-31", "9999")]
NOTE = "没有止损，靠每月换仓控制风险；历史最大回撤约 25%，2010 年以后落后于只持有 SPY。"


def fetch():
    return {k: Stock(s, prices.fetch_yahoo(s, 3)[0]) for k, s in ASSETS.items()}


def snapshot(assets, today, asof=None):
    """本月目标。asof 不给就用数据的最后一天。行情太旧、超出数据范围或算不出都报错。"""
    last = min(a.dates[-1] for a in assets.values())
    if asof is None:
        if (today - date.fromisoformat(last)).days > MAX_AGE_DAYS:
            raise ValueError("核心仓行情只到 %s，太旧了，稍后再试" % last)
        asof, decided = last, today.isoformat()
    else:
        if (date.fromisoformat(asof) - date.fromisoformat(last)).days > MAX_AGE_DAYS:
            raise ValueError("行情只到 %s，算不了 %s 的信号" % (last, asof))
        decided = asof
    sleeves = strategy.core_sleeves(assets, asof)
    if sleeves is None:
        raise ValueError("行情不够（或缺月）算不出 %s 的信号" % asof)
    us = assets["us"]
    month_end = us.frame("M")[0][us.last_closed("M", asof)]
    warnings = []
    d = date.fromisoformat(decided)
    expected = (d.year, d.month) if indicators.period_closed(decided, "M") else \
        ((d.year, d.month - 1) if d.month > 1 else (d.year - 1, 12))
    if indicators.period_key(month_end, "M") != expected:
        warnings.append("信号用的是 %s 月末，%d-%02d 的月末行情还没拿到。" % ((month_end,) + expected))
    return {"asof": asof, "month_end": month_end,
            "sleeves": [[name, ASSETS[key]] for name, key in sleeves],
            "weights": {ASSETS[k]: w for k, w in strategy.core_weights(assets, asof).items()},
            "warnings": warnings}


def lines(snap, value=None):
    out = ["按 %s 月末收盘（下个月末之后再看）" % snap["month_end"]]
    out += ["  %s → %s" % tuple(s) for s in snap["sleeves"]]
    out.append("目标比例：")
    for symbol, weight in sorted(snap["weights"].items(), key=lambda x: (-x[1], x[0])):
        money = "" if value is None else "  约 %s" % format(round(value * weight), ",")
        out.append("  %s %.0f%%%s" % (symbol, weight * 100, money))
    return out + ["注意：" + w for w in snap["warnings"]] + [NOTE]


# ---- 长历史 ----

def _read(path):
    with open(path, newline="") as fh:
        return [(d, float(v)) for d, v in csv.reader(fh)]


def _download(symbol):
    rows = prices.fetch_rate(symbol) if symbol == BILL else \
        [(b.date, b.adj) for b in prices.fetch_yahoo(symbol, 45)[0]]
    if not rows:
        raise ValueError("%s 没有行情" % symbol)
    return rows


def load(cache, symbol, today=None):
    """[(日期, 复权价或利率)]，缓存在 cache 目录里。

    给了 today 且缓存落后超过 STALE_DAYS 天就重新下载；下载失败继续用旧缓存。
    """
    path = Path(cache) / (symbol.strip("^") + ".csv")
    old = _read(path) if path.exists() else None
    if old and not (today and (today - date.fromisoformat(old[-1][0])).days > STALE_DAYS):
        return old
    try:
        rows = _download(symbol)
    except (OSError, ValueError):
        if old:
            return old
        raise
    with open(path, "w", newline="") as fh:
        csv.writer(fh).writerows(rows)
    return _read(path)


class Market:
    def __init__(self, series):
        """series: {VFINX/VGTSX/VFITX/^IRX: [(日期, 值)]}，按美股基金的交易日对齐。"""
        self.days = [d for d, _ in series[US]]
        self.px = {US: [v for _, v in series[US]]}
        for symbol in (INTL, BOND, BILL):
            keys = [d for d, _ in series[symbol]]
            self.px[symbol] = [series[symbol][i][1] if i >= 0 else None
                               for i in (bisect_right(keys, d) - 1 for d in self.days)]
        index = [1.0]  # 国库券利息滚成净值，当作现金的“价格”
        for i in range(1, len(self.days)):
            index.append(index[-1] * (1 + self.ret("CASH", i)))
        self.stocks = {}
        for key, symbol in SYMBOL.items():
            values = index if symbol == "CASH" else self.px[symbol]
            self.stocks[key] = Stock(symbol, [Bar(d, v, v, v, v, 0, v) for d, v in
                                              zip(self.days, values) if v is not None])
        self.month_ends = [i for i in range(len(self.days) - 1)
                           if self.days[i][:7] != self.days[i + 1][:7]]

    def ret(self, symbol, i):
        if symbol == "CASH":
            return (self.px[BILL][i - 1] or 0.0) / 100 / 252
        return self.px[symbol][i] / self.px[symbol][i - 1] - 1


def hold(m, i, state):
    return {US: 1.0}


def thirds(m, i, state):
    """持有、趋势、双动量各三分之一：直接调用日常用的规则。"""
    weights = strategy.core_weights(m.stocks, m.days[i])
    return {SYMBOL[k]: w for k, w in weights.items()} if weights else {}


def simulate(m, rule, daily, start):
    """月末（daily 时每天）收盘出信号，下一个交易日收盘成交。返回 (曲线, 换手)。"""
    value, peak, weights = 1.0, 1.0, {}
    curve, turnover = [], 0.0
    ends = set(m.month_ends)
    first = bisect_right(m.days, start)
    if not 0 < first < len(m.days):
        raise ValueError("行情覆盖不到 %s" % start)
    state = {"drawdown": 0.0}
    # 起点前一个交易日的信号（起点传月末，这就是上一次月末信号）。
    pending = rule(m, first - 1, state)
    for i in range(first, len(m.days)):
        grown = {s: w * (1 + m.ret(s, i)) for s, w in weights.items()}
        cash = 1 - sum(weights.values())
        total = sum(grown.values()) + cash * (1 + m.ret("CASH", i))
        value *= total
        weights = {s: w / total for s, w in grown.items()}
        if pending is not None:  # 昨天的信号今天收盘成交
            traded = sum(abs(pending.get(s, 0) - weights.get(s, 0))
                         for s in set(pending) | set(weights))
            value *= 1 - traded * COST
            turnover += traded
            weights, pending = dict(pending), None
        peak = max(peak, value)
        state["drawdown"] = 1 - value / peak
        curve.append((m.days[i], value, m.ret("CASH", i)))
        if daily or i in ends:
            pending = rule(m, i, state)
    return curve, turnover


def stats(curve):
    """(年化, 最大回撤, 夏普（超过现金的部分）, 最长套牢年数)。"""
    values = [v for _, v, _ in curve]
    r = [values[k] / values[k - 1] - 1 - curve[k][2] for k in range(1, len(values))]
    mean = sum(r) / len(r)
    sd = math.sqrt(sum((x - mean) ** 2 for x in r) / len(r))
    peak, worst, under, longest = values[0], 0.0, 0, 0
    for v in values:
        if v >= peak:
            peak, under = v, 0
        else:
            under += 1
        worst = max(worst, 1 - v / peak)
        longest = max(longest, under)
    years = len(r) / 252
    return ((values[-1] / values[0]) ** (1 / years) - 1, worst,
            mean / sd * math.sqrt(252) if sd else 0.0, longest / 252)


def history(cache, today=None):
    """(数据最后一天, [(区间名, [(规则名, stats)])])：核心仓对只持有标普 500。"""
    Path(cache).mkdir(parents=True, exist_ok=True)
    m = Market({s: load(cache, s, today) for s in (US, INTL, BOND, BILL)})
    runs = [(name, simulate(m, rule, False, PERIODS[0][1])[0])
            for name, rule in (("核心仓", thirds), ("只持有标普500", hold))]
    out = []
    for label, a, b in PERIODS:
        rows = [(name, stats([x for x in curve if a <= x[0] <= b])) for name, curve in runs
                if len([x for x in curve if a <= x[0] <= b]) > 1]
        if rows:
            out.append((label, rows))
    return m.days[-1], out
