"""指数层面的防守规则长历史对比（研究脚本，不下单，不参与实盘计划）。

用法（在仓库根目录）：python3 docs/实验/防守规则.py 缓存目录
月末收盘出信号，下一个交易日收盘成交；换手按单边 5bp 计；空仓部分按 3 个月国库券计息。
"""
import csv
import json
import math
import sys
import urllib.request
from bisect import bisect_right
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from qos import strategy  # noqa: E402
from qos.data import http, prices  # noqa: E402
from qos.market import Stock  # noqa: E402
from qos.store import Bar  # noqa: E402

US, INTL, BOND, BILL = "VFINX", "VGTSX", "VFITX", "^IRX"
SYMBOL = {"us": US, "intl": INTL, "bond": BOND, "cash": "CASH"}
COST = 0.0005


def load(cache, symbol):
    path = cache / (symbol.strip("^") + ".csv")
    if not path.exists():
        if symbol == BILL:  # 利率指数有 0 和负值，不能走价格解析
            url = ("https://query1.finance.yahoo.com/v8/finance/chart/%5EIRX"
                   "?period1=473385600&period2=4102444800&interval=1d")
            req = urllib.request.Request(url, headers={"User-Agent": "quant-os"})
            data = json.loads(http.fetch(req, gap=0.5)[0])["chart"]["result"][0]
            rows = [(datetime.fromtimestamp(t, timezone.utc).date().isoformat(), c) for t, c in
                    zip(data["timestamp"], data["indicators"]["quote"][0]["close"]) if c is not None]
        else:
            rows = [(b.date, b.adj) for b in prices.fetch_yahoo(symbol, 45)[0]]
        with open(path, "w", newline="") as fh:
            csv.writer(fh).writerows(rows)
    with open(path, newline="") as fh:
        return [(d, float(v)) for d, v in csv.reader(fh)]


class Market:
    def __init__(self, cache):
        base = load(cache, US)
        self.days = [d for d, _ in base]
        self.px = {US: [v for _, v in base]}
        for symbol in (INTL, BOND, BILL):
            rows = load(cache, symbol)
            keys = [d for d, _ in rows]
            self.px[symbol] = [rows[i][1] if i >= 0 else None
                               for i in (bisect_right(keys, d) - 1 for d in self.days)]
        index = [1.0]  # 国库券利息滚成净值，当作现金的“价格”
        for i in range(1, len(self.days)):
            index.append(index[-1] * (1 + self.ret("CASH", i)))
        self.stocks = {}
        for key, symbol in SYMBOL.items():
            series = index if symbol == "CASH" else self.px[symbol]
            self.stocks[key] = Stock(symbol, [Bar(d, v, v, v, v, 0, v) for d, v in
                                              zip(self.days, series) if v is not None])
        self.month_ends = [i for i in range(len(self.days) - 1)
                           if self.days[i][:7] != self.days[i + 1][:7]]

    def ret(self, symbol, i):
        if symbol == "CASH":
            return (self.px[BILL][i - 1] or 0.0) / 100 / 252
        return self.px[symbol][i] / self.px[symbol][i - 1] - 1

    # 下面的判断只用第 i 天及以前的数据
    def months(self, i, n):
        k = bisect_right(self.month_ends, i)
        return self.month_ends[max(0, k - n):k]

    def above_10m(self, i, symbol=US):
        ends = self.months(i, 10)
        return self.px[symbol][ends[-1]] > sum(self.px[symbol][j] for j in ends) / len(ends)

    def above_200d(self, i):
        window = self.px[US][i - 199:i + 1]
        return window[-1] > sum(window) / len(window)

    def momentum(self, i, symbol):
        then = self.months(i, 13)[0]
        if symbol == "CASH":
            return math.prod(1 + self.ret("CASH", j) for j in range(then + 1, i + 1)) - 1
        return self.px[symbol][i] / self.px[symbol][then] - 1

    def vol(self, i, days=21):
        r = [self.ret(US, j) for j in range(i - days + 1, i + 1)]
        mean = sum(r) / days
        return math.sqrt(sum((x - mean) ** 2 for x in r) / days * 252)


def hold(m, i, state):
    return {US: 1.0}


def sixty_forty(m, i, state):
    return {US: 0.6, BOND: 0.4}


def faber_cash(m, i, state):
    return {US: 1.0} if m.above_10m(i) else {}


def faber_bond(m, i, state):
    return {US: 1.0} if m.above_10m(i) else {BOND: 1.0}


def faber_half(m, i, state):
    return {US: 1.0} if m.above_10m(i) else {US: 0.5, BOND: 0.5}


def sma200(m, i, state):
    return {US: 1.0} if m.above_200d(i) else {}


def dual_momentum(m, i, state):
    """Antonacci GEM：12 个月绝对动量决定进不进股市，相对动量决定美股还是国际。"""
    us = m.momentum(i, US)
    if us <= m.momentum(i, "CASH"):
        return {BOND: 1.0}
    return {US: 1.0} if us >= m.momentum(i, INTL) else {INTL: 1.0}


def vol_target(m, i, state):
    return {US: min(1.0, 0.15 / max(m.vol(i), 0.01))}


def trend_vol(m, i, state):
    return {US: min(1.0, 0.15 / max(m.vol(i), 0.01))} if m.above_10m(i) else {BOND: 1.0}


def turtle_cut(m, i, state):
    """海龟式减仓：净值每从高点回撤 10%，股票仓位砍 20%。"""
    steps = int(state["drawdown"] / 0.10)
    return {US: 0.8 ** steps}


def thirds(m, i, state):
    """持有、趋势、双动量各三分之一。直接用 `qos core` 的规则，研究和日常不分叉。"""
    day = m.days[i]
    weights = strategy.core_weights(m.stocks, day)
    return {SYMBOL[k]: w for k, w in weights.items()} if weights else {}


# (名字, 规则, 是否每天看)
RULES = [
    ("只持有标普500", hold, False),
    ("股债六四", sixty_forty, False),
    ("10月均线/现金", faber_cash, False),
    ("10月均线/国债", faber_bond, False),
    ("跌破均线只减半", faber_half, False),
    ("200日均线(每天看)", sma200, True),
    ("双动量GEM", dual_momentum, False),
    ("波动率目标15%", vol_target, False),
    ("趋势+波动率目标", trend_vol, False),
    ("海龟式回撤减仓", turtle_cut, False),
    ("持有/趋势/双动量各1/3", thirds, False),
]


def simulate(m, rule, daily, start):
    value, peak, weights, pending = 1.0, 1.0, {}, None
    curve, turnover = [], 0.0
    ends = set(m.month_ends)
    first = bisect_right(m.days, start)
    state = {"drawdown": 0.0}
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


def beat_share(curve, base, years):
    """任意月初起持有 years 年，跑赢只持有的比例。"""
    step, span = 21, 252 * years
    wins = [curve[k + span][1] / curve[k][1] > base[k + span][1] / base[k][1]
            for k in range(0, len(curve) - span, step)]
    return sum(wins) / len(wins) if wins else float("nan")


def main(cache):
    cache.mkdir(parents=True, exist_ok=True)
    m = Market(cache)
    periods = [("全部 1997-07 起", "1997-06-30", "9999"), ("1997-2009", "1997-06-30", "2009-12-31"),
               ("2010-2021", "2009-12-31", "2021-12-31"), ("2022 起", "2021-12-31", "9999")]
    runs = {name: simulate(m, rule, daily, "1997-06-30") for name, rule, daily in RULES}
    base = runs[RULES[0][0]][0]
    print("数据 %s ~ %s" % (base[0][0], base[-1][0]))
    for label, a, b in periods:
        print("\n### %s\n\n| 规则 | 年化 | 最大回撤 | 夏普 | 最长套牢(年) |\n|---|---|---|---|---|" % label)
        for name, _, _ in RULES:
            cagr, dd, sharpe, under = stats([x for x in runs[name][0] if a <= x[0] <= b])
            print("| %s | %.1f%% | %.1f%% | %.2f | %.1f |" % (name, cagr * 100, dd * 100, sharpe, under))
    print("\n### 任意时点开始，跑赢只持有的比例\n\n| 规则 | 持有1年 | 5年 | 10年 | 年均换手 |\n|---|---|---|---|---|")
    for name, _, _ in RULES[1:]:
        curve, turnover = runs[name]
        print("| %s | %.0f%% | %.0f%% | %.0f%% | %.1f |" % (
            name, *(beat_share(curve, base, y) * 100 for y in (1, 5, 10)),
            turnover / (len(curve) / 252)))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
