"""指数层面的防守规则长历史对比（研究脚本，不下单，不参与实盘计划）。

用法（在仓库根目录）：python3 docs/实验/防守规则.py 缓存目录
月末收盘出信号，下一个交易日收盘成交；换手按单边 5bp 计；空仓部分按 3 个月国库券计息。
"""
import math
import sys
from bisect import bisect_right
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from qos import core  # noqa: E402
from qos.core import BILL, BOND, INTL, US, hold, simulate, stats, thirds  # noqa: E402


class Market(core.Market):
    """研究用的指标；下面的判断只用第 i 天及以前的数据。"""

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


def beat_share(curve, base, years):
    """任意月初起持有 years 年，跑赢只持有的比例。"""
    step, span = 21, 252 * years
    wins = [curve[k + span][1] / curve[k][1] > base[k + span][1] / base[k][1]
            for k in range(0, len(curve) - span, step)]
    return sum(wins) / len(wins) if wins else float("nan")


def main(cache):
    cache.mkdir(parents=True, exist_ok=True)
    m = Market({s: core.load(cache, s) for s in (US, INTL, BOND, BILL)})
    runs = {name: simulate(m, rule, daily, "1997-06-30") for name, rule, daily in RULES}
    base = runs[RULES[0][0]][0]
    print("数据 %s ~ %s" % (base[0][0], base[-1][0]))
    for label, a, b in core.PERIODS:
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
