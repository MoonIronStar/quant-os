"""单只股票的视图：复权价、周/月线和指标缓存。所有查询都带 asof，看不到未来。"""
import math
from bisect import bisect_right
from datetime import date, timedelta

from . import fundamentals, indicators
from .data import sp500

PE_WEEKS = 260       # 估值分位回看约 5 年
PE_MIN_SAMPLES = 104  # 不到 2 年的样本不算


class Stock:
    def __init__(self, symbol, bars, facts=(), splits=(), spans=None, industry=""):
        self.symbol = symbol
        self.bars = bars
        self.facts = list(facts)
        self.splits = list(splits)
        self.spans = spans  # 指数成分区间 [[起, 止)]；None 表示固定股票池，一直算
        self.industry = industry  # 行业大类（SEC SIC 前两位）；空串表示不知道
        self.dates = [b.date for b in bars]
        self.closes = [b.adj for b in bars]
        self._cache = {}

    def fresh(self):
        """同样的数据、空缓存。"""
        return Stock(self.symbol, self.bars, self.facts, self.splits, self.spans, self.industry)

    def member(self, asof):
        return self.spans is None or sp500.is_member(self.spans, asof)

    def index(self, asof):
        return bisect_right(self.dates, asof) - 1

    def bar(self, day):
        """当天的复权 (open, high, low, close)，没有交易返回 None。"""
        i = self.index(day)
        if i < 0 or self.dates[i] != day:
            return None
        b = self.bars[i]
        k = b.adj / b.close
        return (b.open * k, b.high * k, b.low * k, b.adj)

    def close(self, asof):
        i = self.index(asof)
        return self.closes[i] if i >= 0 else None

    def _once(self, key, build):
        if key not in self._cache:
            self._cache[key] = build()
        return self._cache[key]

    def frame(self, timeframe):
        return self._once(timeframe, lambda: indicators.resample(self.dates, self.closes, timeframe))

    def last_closed(self, timeframe, asof):
        """asof 时最后一根已走完 K 线的下标，没有则 -1。"""
        ends = self.frame(timeframe)[0]
        key = indicators.period_key(asof, timeframe)
        i = bisect_right(ends, asof) - 1
        # 含 asof 的那根可能结束在 asof 之后（回看历史时），那根当时还没走完。
        if i >= 0 and indicators.period_key(ends[i], timeframe) == key \
                and not indicators.period_closed(asof, timeframe):
            i -= 1
        elif i + 1 < len(ends) and indicators.period_key(ends[i + 1], timeframe) == key \
                and indicators.period_closed(asof, timeframe):
            i += 1
        return i

    def value_at(self, timeframe, i, asof):
        """第 i 根在 asof 时的收盘价。"""
        ends, closes = self.frame(timeframe)
        return closes[i] if ends[i] <= asof else self.close(asof)

    def series(self, kind, period, timeframe):
        fn = indicators.ema if kind == "ema" else indicators.sma
        return self._once((kind, period, timeframe), lambda: fn(self.frame(timeframe)[1], period))

    def atr(self, asof, period):
        """最近 period 天的平均真实波幅（复权价）。数据不够返回 None。"""
        i = self.index(asof)
        if i < period:
            return None
        total = 0.0
        for j in range(i - period + 1, i + 1):
            b = self.bars[j]
            k, prev = b.adj / b.close, self.closes[j - 1]
            total += max(b.high * k, prev) - min(b.low * k, prev)
        return total / period

    def report_near(self, asof, days):
        """未来 days 天内是否大概率发财报。按去年同期的申报日推算，只用 asof 之前已知的；
        没有申报记录就当作说不准，返回 True（缺数据 = 不买）。
        """
        today = date.fromisoformat(asof)
        lo, hi = today - timedelta(days=3), today + timedelta(days=days)
        known = [f for f in self._once("filings", self._filing_days) if f < today]
        if not known or (today - known[-1]).days > 200:
            return True
        return any(lo <= f + timedelta(days=364) <= hi for f in known)

    def _filing_days(self):
        """定期报告的申报日。只带旧期间数字的更正申报不算。"""
        latest = {}
        for f in self.facts:
            latest[f["filed"]] = max(latest.get(f["filed"], ""), f["end"])
        return sorted(date.fromisoformat(filed) for filed, end in latest.items()
                      if (date.fromisoformat(filed) - date.fromisoformat(end)).days <= 100)

    def _snapshot(self, asof):
        changes = self._once("changes", lambda: fundamentals.change_dates(self.facts))
        return self._once(("snap", bisect_right(changes, asof)),
                          lambda: fundamentals.snapshot(self.facts, self.splits, asof))

    def _pe(self, i):
        """第 i 个交易日当时能算出的 PE。"""
        def build():
            eps = self._snapshot(self.dates[i]).get("eps_ttm")
            return self.bars[i].close / eps if eps and eps > 0 else None
        return self._once(("pe", i), build)

    def pe_percentile(self, asof):
        """当前 PE 在自己过去约 5 年（每周取一点）里的分位，0 = 最便宜。"""
        i = self.index(asof)
        now = self._pe(i) if i >= 0 else None
        if now is None:
            return None
        history = [self._pe(j) for j in range(i - 5, max(-1, i - 5 * PE_WEEKS - 1), -5)]
        history = [v for v in history if v is not None]
        if len(history) < PE_MIN_SAMPLES:
            return None
        return sum(1 for v in history if v < now) / len(history)

    def volatility(self, asof, days=63):
        i = self.index(asof)
        if i < days:
            return None
        r = [self.closes[j] / self.closes[j - 1] - 1 for j in range(i - days + 1, i + 1)]
        mean = sum(r) / days
        return math.sqrt(sum((x - mean) ** 2 for x in r) / days * 252)

    def metrics(self, asof):
        """筛选器用的全部字段。"""
        i = self.index(asof)
        out = {}
        if i < 0:
            return out
        out.update(self._snapshot(asof))
        eps, rev, ni = out.get("eps_ttm"), out.get("revenue_ttm"), out.get("net_income_ttm")
        price = self.bars[i].close  # 拆股调整后的价格，与 eps_ttm 同一股本口径
        out["price"] = price
        out["pe"] = price / eps if eps and eps > 0 else None
        cap = price * ni / eps if eps and ni and ni / eps > 0 else None
        out["market_cap"] = cap
        out["ps"] = cap / rev if cap and rev else None
        for name, n in (("momentum_6m", 126), ("momentum_12m", 252)):
            out[name] = self.closes[i] / self.closes[i - n] - 1 if i >= n else None
        # 12 个月动量去掉最近 1 个月（短期常反转）。
        out["momentum_12_1"] = self.closes[i - 21] / self.closes[i - 252] - 1 if i >= 252 else None
        out["dist_52w_high"] = self.closes[i] / max(self.closes[i - 251:i + 1]) - 1 if i >= 251 else None
        recent = self.bars[max(0, i - 19):i + 1]
        out["avg_dollar_volume"] = sum(b.close * b.volume for b in recent) / len(recent)
        return out
