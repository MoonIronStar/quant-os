"""单只股票的视图：复权价、周/月线和指标缓存。所有查询都带 asof，看不到未来。"""
from bisect import bisect_right

from . import fundamentals, indicators
from .data import sp500


class Stock:
    def __init__(self, symbol, bars, facts=(), splits=(), spans=None):
        self.symbol = symbol
        self.bars = bars
        self.facts = list(facts)
        self.splits = list(splits)
        self.spans = spans  # 指数成分区间 [[起, 止)]；None 表示固定股票池，一直算
        self.dates = [b.date for b in bars]
        self.closes = [b.adj for b in bars]
        self._cache = {}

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

    def metrics(self, asof):
        """筛选器用的全部字段。"""
        i = self.index(asof)
        out = {}
        if i < 0:
            return out
        changes = self._once("changes", lambda: fundamentals.change_dates(self.facts))
        out.update(self._once(("snap", bisect_right(changes, asof)),
                              lambda: fundamentals.snapshot(self.facts, self.splits, asof)))
        eps, rev, ni = out.get("eps_ttm"), out.get("revenue_ttm"), out.get("net_income_ttm")
        price = self.bars[i].close  # 拆股调整后的价格，与 eps_ttm 同一股本口径
        out["price"] = price
        out["pe"] = price / eps if eps and eps > 0 else None
        cap = price * ni / eps if eps and ni and ni / eps > 0 else None
        out["market_cap"] = cap
        out["ps"] = cap / rev if cap and rev else None
        for name, n in (("momentum_6m", 126), ("momentum_12m", 252)):
            out[name] = self.closes[i] / self.closes[i - n] - 1 if i >= n else None
        out["dist_52w_high"] = self.closes[i] / max(self.closes[i - 251:i + 1]) - 1 if i >= 251 else None
        recent = self.bars[max(0, i - 19):i + 1]
        out["avg_dollar_volume"] = sum(b.close * b.volume for b in recent) / len(recent)
        return out
